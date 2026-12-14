import secrets
import asyncio
import time
import logging
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, WebSocket
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.security import get_current_user
from app.config import get_settings
from app.db.database import AsyncSessionLocal, get_db
from app.db.models import User, FyersAppConfig, FyersToken
from app.market.fyers_client import NIFTY_SPOT_SYMBOL, FyersClientService
from app.market.greeks import (
    calculate_greeks,
    calculate_pcr,
    is_valid_price,
)
from app.market.replay_feed import ReplayMarketFeed
from app.market.symbol_master import IST, Contract, symbol_master
from app.market.history import HistoryRequest, Playback, fetch_day
from app.trading.books import AlertMonitor
from app.market.sessions import active_market
from app.trading.order_engine import OrderEngine

logger = logging.getLogger(__name__)
settings = get_settings()

TickListener = Callable[[dict[str, dict[str, Any]]], Awaitable[None]]


class MarketFeedManager:
    """Fyers option chain and socket feeds, or an explicitly selected simulated replay."""

    def __init__(self, owner_id=None) -> None:
        self.owner_id = owner_id
        self.broker = FyersClientService()
        self.monitor = AlertMonitor(owner_id)
        self.engine = OrderEngine()
        self.engine.owner_id = owner_id
        self.feed_changes = asyncio.Lock()
        self.oauth_state = None
        self.mode: str = "fyers"
        self.access_token: Optional[str] = None
        self.active_underlying: str = NIFTY_SPOT_SYMBOL
        self.direct: Contract | None = None
        self.history: Playback | None = None
        self._history_task = None
        self._history_lock = asyncio.Lock()
        self._push_task = None
        self._subscription_lock = asyncio.Lock()
        self.replay_feed = ReplayMarketFeed()
        self._replay_task: Optional[asyncio.Task] = None
        self.latest_ticks: dict[str, dict[str, Any]] = {}
        self.latest_snapshot: dict[str, Any] = self._disconnected_snapshot()
        self.last_tick_ts: float = 0.0
        self.ws_clients: set[WebSocket] = set()
        self.tick_listeners: list[TickListener] = [self.monitor.on_ticks, self.engine.on_ticks]
        self.selected_expiry_ts: str = ""
        self.expiries: list[dict[str, str]] = []  # [{"date": "YYYY-MM-DD", "expiry": "..."}]
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._chain_task: Optional[asyncio.Task] = None
        self._fyers_socket: Any = None
        self._subscribed_symbols: set[str] = set()
        self._running: bool = False
        self._last_error: Optional[str] = None

    def _disconnected_snapshot(self, error: Optional[str] = None) -> dict[str, Any]:
        return {
            "timestamp": time.time(),
            "mode": "fyers",
            "configured": self.broker.is_configured(),
            "connected": False,
            "stale": True,
            "error": error or ("Configure your own FYERS account in Settings" if not self.broker.is_configured() else "Fyers API not authenticated for today"),
            "underlying": self.active_underlying,
            "query_symbol": self.active_underlying,
            "lot_size": None,
            "expiry": "",
            "expiries": [],
            "atm_strike": None,
            "pcr": None,
            "total_ce_oi": 0,
            "total_pe_oi": 0,
            "spot": None,
            "chain": [],
        }

    def register_tick_listener(self, listener: TickListener) -> None:
        if listener not in self.tick_listeners:
            self.tick_listeners.append(listener)

    def get_ltp(self, symbol: str) -> Optional[float]:
        tick = self.latest_ticks.get(symbol)
        if not tick:
            return None
        ltp = tick.get("ltp")
        return float(ltp) if is_valid_price(ltp) else None

    def entry_price(self, symbol: str) -> Optional[float]:
        """Only accept recent contract quotes for new orders."""
        tick = self.latest_ticks.get(symbol) or {}
        received = tick.get("received_at")
        if self.mode == "history":
            return self.get_ltp(symbol)
        if (
            received is None or not self.latest_snapshot.get("connected")
            or time.time() - received > settings.STALE_TICK_THRESHOLD_SEC
        ):
            return None
        return self.get_ltp(symbol)

    def is_stale(self) -> bool:
        if self.mode == "history":
            return False
        if (self.mode == "fyers" and not self.access_token) or self.last_tick_ts <= 0:
            return True
        return (time.time() - self.last_tick_ts) > settings.STALE_TICK_THRESHOLD_SEC

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._subscribed_symbols.update(await self.monitor.reload(False))
        self._loop = asyncio.get_running_loop()

        # Never fall back to another account or server-wide credentials.
        async with AsyncSessionLocal() as db:
            token = await self.broker.get_active_access_token(db, self.owner_id) if settings.ENABLE_FYERS else None
            if token:
                await self.activate_fyers(token)
            else:
                self.latest_snapshot = self._disconnected_snapshot()

        self._chain_task = asyncio.create_task(self._option_chain_loop())

    async def stop(self) -> None:
        self._running = False
        if self._push_task:
            self._push_task.cancel()
            await asyncio.gather(self._push_task, return_exceptions=True)
        if self._replay_task or self.history:
            await self.stop_replay()
        if self._chain_task:
            self._chain_task.cancel()
            try:
                await self._chain_task
            except asyncio.CancelledError:
                pass
            self._chain_task = None
        self._close_fyers_socket()

    async def activate_fyers(self, access_token: str) -> None:
        await symbol_master.ensure_loaded()
        self.access_token = access_token
        self._last_error = None
        try:
            await self._refresh_option_chain()
        except Exception:
            self.latest_snapshot = self._disconnected_snapshot("Fyers quotes unavailable. Retrying.")
            await self._broadcast(self.latest_snapshot)
        await asyncio.to_thread(self._start_fyers_socket)

    def _close_fyers_socket(self) -> None:
        if self._fyers_socket is not None:
            try:
                self._fyers_socket.close_connection()
            except Exception:
                pass
            self._fyers_socket = None
        self._subscribed_symbols.clear()

    def _start_fyers_socket(self) -> None:
        if not self.access_token or not self.broker.is_configured():
            return
        symbols = set(self._subscribed_symbols)
        self._close_fyers_socket()
        self._subscribed_symbols.update(symbols)
        try:
            from fyers_apiv3.FyersWebsocket import data_ws

            full_token = f"{self.broker.get_app_id()}:{self.access_token}"

            def on_message(message: dict[str, Any]) -> None:
                if self._loop and self._running and self.access_token and self._fyers_socket is socket:
                    asyncio.run_coroutine_threadsafe(self._handle_ws_tick(message), self._loop)

            def on_error(message: Any) -> None:
                self._last_error = str(message)

            def on_close(message: Any) -> None:
                pass

            def on_open() -> None:
                symbols = list(self._subscribed_symbols) or [self.active_underlying]
                if self._fyers_socket and symbols:
                    self._fyers_socket.subscribe(symbols=symbols, data_type="SymbolUpdate")
                    self._fyers_socket.keep_running()

            # The SDK caches a singleton per class. Keep its cache private to this account.
            class AccountSocket(data_ws.FyersDataSocket):
                _instance = None

            socket = AccountSocket(
                access_token=full_token,
                log_path="",
                litemode=False,
                write_to_file=False,
                reconnect=True,
                on_connect=on_open,
                on_close=on_close,
                on_error=on_error,
                on_message=on_message,
            )
            self._fyers_socket = socket
            socket.connect()
        except Exception as exc:
            self._last_error = f"Fyers WebSocket error: {exc}"

    async def _option_chain_loop(self) -> None:
        while self._running:
            try:
                await asyncio.sleep(settings.OPTION_CHAIN_POLL_SEC)
                if self.mode == "fyers" and self.access_token:
                    await self._refresh_option_chain()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                self._last_error = str(exc)

    async def _refresh_option_chain(self) -> None:
        if not self.access_token or self.mode != "fyers":
            return
        await symbol_master.ensure_loaded()
        if self.mode != "fyers":
            return
        if self.direct:
            await self._refresh_direct()
            return
        selection = (self.active_underlying, self.selected_expiry_ts, self.access_token)
        query_sym = symbol_master.resolve_optionchain_symbol(self.active_underlying)
        resp = await asyncio.to_thread(
            self.broker.fetch_option_chain_sync,
            self.access_token,
            query_sym,
            15,
            self.selected_expiry_ts,
        )
        if self.direct or self.mode != "fyers" or selection != (self.active_underlying, self.selected_expiry_ts, self.access_token):
            return
        if not isinstance(resp, dict) or resp.get("s") != "ok":
            msg = resp.get("message", "Failed to fetch Fyers option chain") if isinstance(resp, dict) else "Invalid Fyers response"
            self._last_error = msg
            self.latest_snapshot = self._disconnected_snapshot(error=msg)
            await self._broadcast(self.latest_snapshot)
            return

        data = resp.get("data") or {}
        expiry_list = data.get("expiryData") or []
        self.expiries = [
            {"date": e.get("date", ""), "expiry": str(e.get("expiry", ""))}
            for e in expiry_list
            if e.get("date")
        ]
        if not self.selected_expiry_ts and self.expiries:
            self.selected_expiry_ts = self.expiries[0]["expiry"]

        active_expiry_date = next(
            (e["date"] for e in self.expiries if e["expiry"] == self.selected_expiry_ts),
            self.expiries[0]["date"] if self.expiries else "",
        )

        raw_chain = data.get("optionsChain") or []
        spot_ltp = 0.0
        spot_prev_close = 0.0
        spot_chg = 0.0
        spot_chg_pct = 0.0

        strikes_map: dict[float, dict[str, Any]] = {}
        new_symbols: set[str] = {query_sym}

        for item in raw_chain:
            sym = item.get("symbol", "")
            opt_type = item.get("option_type", "")
            if sym == query_sym or sym == self.active_underlying or opt_type == "":
                ltp_val = item.get("ltp")
                if is_valid_price(ltp_val):
                    spot_ltp = float(ltp_val)
                    spot_prev_close = float(item.get("prev_close_price") or spot_ltp)
                    spot_chg = float(item.get("ltpch") or (spot_ltp - spot_prev_close))
                    spot_chg_pct = float(item.get("ltpchp") or 0.0)
                continue

            strike = float(item.get("strike_price") or 0)
            if strike <= 0 or opt_type not in ("CE", "PE"):
                continue

            ltp = float(item.get("ltp") or 0.0)
            bid = float(item.get("bid") or ltp)
            ask = float(item.get("ask") or ltp)
            oi = int(item.get("oi") or 0)
            oich = int(item.get("oich") or 0)
            vol = int(item.get("volume") or 0)
            new_symbols.add(sym)

            if strike not in strikes_map:
                strikes_map[strike] = {"strike": strike}
            strikes_map[strike][opt_type] = {
                "symbol": sym,
                "strike": strike,
                "option_type": opt_type,
                "expiry": active_expiry_date,
                "units": symbol_master.get_lot_size(sym),
                "tick_size": symbol_master.get_tick_size(sym),
                "ltp": symbol_master.price(sym, ltp) if ltp > 0 else 0.0,
                "bid": symbol_master.price(sym, bid) if bid > 0 else 0.0,
                "ask": symbol_master.price(sym, ask) if ask > 0 else 0.0,
                "oi": oi,
                "oi_change": oich,
                "volume": vol,
            }

        if spot_ltp <= 0 and self.latest_ticks.get(query_sym):
            spot_ltp = float(self.latest_ticks[query_sym].get("ltp") or 0.0)

        strike_vals = sorted(strikes_map.keys())
        atm = min(strike_vals, key=lambda strike: abs(strike - spot_ltp)) if strike_vals and spot_ltp else 0
        t_years = self._estimate_t_years(active_expiry_date)
        lot_size = next((v["CE"]["units"] for v in strikes_map.values() if "CE" in v), settings.NIFTY_LOT_SIZE)

        total_ce_oi = 0
        total_pe_oi = 0
        chain_rows: list[dict[str, Any]] = []
        live_quotes = self.latest_ticks.copy()
        valid_ticks: dict[str, dict[str, Any]] = {}

        if is_valid_price(spot_ltp):
            spot_tick = {
                "symbol": query_sym,
                "ltp": symbol_master.price(query_sym, spot_ltp),
                "prev_close": spot_prev_close,
                "change": round(spot_chg, 2),
                "change_pct": round(spot_chg_pct, 2),
            }
            self.latest_ticks[query_sym] = spot_tick
            self.latest_ticks[self.active_underlying] = spot_tick
            valid_ticks[query_sym] = spot_tick
        else:
            spot_tick = None

        for strike in sorted(strikes_map.keys()):
            entry = strikes_map[strike]
            ce = entry.get("CE")
            pe = entry.get("PE")
            if not ce or not pe:
                continue

            total_ce_oi += ce["oi"]
            total_pe_oi += pe["oi"]

            if is_valid_price(spot_ltp) and is_valid_price(ce["ltp"]):
                g_ce = calculate_greeks(spot_ltp, strike, t_years, "CE", market_price=ce["ltp"])
                ce.update({"iv": g_ce.iv, "delta": g_ce.delta, "gamma": g_ce.gamma, "theta": g_ce.theta, "vega": g_ce.vega})
                self.latest_ticks[ce["symbol"]] = ce
                valid_ticks[ce["symbol"]] = ce
            else:
                ce.update({"iv": 0.0, "delta": 0.0, "gamma": 0.0, "theta": 0.0, "vega": 0.0})

            if is_valid_price(spot_ltp) and is_valid_price(pe["ltp"]):
                g_pe = calculate_greeks(spot_ltp, strike, t_years, "PE", market_price=pe["ltp"])
                pe.update({"iv": g_pe.iv, "delta": g_pe.delta, "gamma": g_pe.gamma, "theta": g_pe.theta, "vega": g_pe.vega})
                self.latest_ticks[pe["symbol"]] = pe
                valid_ticks[pe["symbol"]] = pe
            else:
                pe.update({"iv": 0.0, "delta": 0.0, "gamma": 0.0, "theta": 0.0, "vega": 0.0})

            chain_rows.append({"strike": strike, "is_atm": strike == atm, "CE": ce, "PE": pe})

        vix_data = data.get("indiavixData") or {}
        india_vix = round(float(vix_data.get("ltp") or 0.0), 2) if vix_data.get("ltp") else None
        atm_row_found = next((r for r in chain_rows if r["is_atm"]), None)
        atm_straddle = (
            round(float(atm_row_found["CE"]["ltp"]) + float(atm_row_found["PE"]["ltp"]), 2)
            if atm_row_found
            else None
        )

        # REST chains supply OI and discovery. Only exchange-timed quotes may trigger fills.
        for symbol, tick in valid_ticks.items():
            previous = live_quotes.get(symbol)
            if previous and previous.get("received_at"):
                for field in ("ltp", "bid", "ask", "received_at"):
                    if field in previous:
                        tick[field] = previous[field]
        self.latest_snapshot = {
            "timestamp": self.last_tick_ts,
            "mode": "fyers",
            "configured": True,
            "connected": True,
            "stale": self.is_stale(),
            "stale_after": settings.STALE_TICK_THRESHOLD_SEC,
            "error": None,
            "underlying": self.active_underlying,
            "query_symbol": query_sym,
            "lot_size": lot_size,
            "expiry": active_expiry_date,
            "expiry_ts": self.selected_expiry_ts,
            "expiries": self.expiries,
            "atm_strike": atm,
            "atm_straddle": atm_straddle,
            "india_vix": india_vix,
            "pcr": calculate_pcr(total_pe_oi, total_ce_oi),
            "total_ce_oi": total_ce_oi,
            "total_pe_oi": total_pe_oi,
            "spot": spot_tick,
            "chain": chain_rows,
        }

        await self._broadcast(self.latest_snapshot)
        await self.subscribe(new_symbols)

    async def subscribe(self, symbols):
        async with self._subscription_lock:
            await self._subscribe(symbols)

    async def _subscribe(self, symbols):
        added = set(symbols) - self._subscribed_symbols
        if added and self._fyers_socket:
            try:
                await asyncio.to_thread(self._fyers_socket.subscribe, symbols=list(added), data_type="SymbolUpdate")
            except Exception:
                logger.warning("Subscription failed, will retry")
                return
        self._subscribed_symbols.update(added)

    def direct_snapshot(self, item, tick):
        return dict(self._disconnected_snapshot(), error=None, connected=bool(tick),
                    underlying=item.symbol, query_symbol=item.symbol, mode=self.mode,
                    direct=item.public(), lot_size=item.units, expiry=item.expiry, spot=tick,
                    timestamp=time.time(), stale=self.is_stale(), stale_after=settings.STALE_TICK_THRESHOLD_SEC)

    async def _refresh_direct(self):
        item = self.direct
        await self.subscribe({item.symbol})
        if not self.access_token or self.direct is not item or self.mode != "fyers":
            return
        cached = self.latest_ticks.get(item.symbol)
        if cached and time.time() - cached.get("received_at", 0) <= settings.STALE_TICK_THRESHOLD_SEC:
            self.last_tick_ts = cached["received_at"]
            self.latest_snapshot = self.direct_snapshot(item, cached)
            await self._broadcast(self.latest_snapshot)
            return
        model = self.broker.get_model(self.access_token)
        response = await asyncio.to_thread(model.quotes, data={"symbols": item.symbol})
        if not self.access_token or self.direct is not item or self.mode != "fyers":
            return
        values = next((d.get("v", {}) for d in response.get("d", []) if d.get("s") == "ok"), {})
        if not is_valid_price(values.get("lp")):
            return
        message = dict(symbol=item.symbol, ltp=values["lp"], bid_price=values.get("bid"),
                       ask_price=values.get("ask"), ch=values.get("ch"), chp=values.get("chp"),
                       exch_feed_time=values.get("tt", 0))
        if not self.latest_snapshot.get("spot"):
            self.latest_snapshot = self.direct_snapshot(item, {"symbol": item.symbol, "ltp": values["lp"]})
            self.latest_snapshot["stale"] = True
            await self._broadcast(self.latest_snapshot)
        await self._handle_ws_tick(message)

    async def _handle_ws_tick(self, msg: dict[str, Any]) -> None:
        if self.mode != "fyers":
            return
        sym = msg.get("symbol")
        ltp = msg.get("ltp")
        if not sym or not is_valid_price(ltp):
            return
        timestamp = msg.get("exch_feed_time") or msg.get("last_traded_time")
        try:
            stamp = float(timestamp)
            if stamp > 1e12:
                stamp /= 1000
        except (ValueError, TypeError):
            return
        if not -2 <= time.time() - stamp <= settings.STALE_TICK_THRESHOLD_SEC:
            return
        ltp_val = symbol_master.price(sym, float(ltp))
        existing = self.latest_ticks.get(sym, {"symbol": sym}).copy()
        if stamp < existing.get("received_at", 0):
            return
        existing["ltp"] = ltp_val
        existing["received_at"] = stamp
        for field in ("bid", "ask"):
            if field + "_price" in msg and not is_valid_price(msg[field + "_price"]):
                existing.pop(field, None)
        if is_valid_price(msg.get("bid_price")):
            existing["bid"] = symbol_master.price(sym, float(msg["bid_price"]))
        if is_valid_price(msg.get("ask_price")):
            existing["ask"] = symbol_master.price(sym, float(msg["ask_price"]))
        if msg.get("vol_traded_today") is not None:
            existing["volume"] = int(msg["vol_traded_today"])
        if msg.get("ch") is not None:
            existing["change"] = round(float(msg["ch"]), 2)
        if msg.get("chp") is not None:
            existing["change_pct"] = round(float(msg["chp"]), 2)

        self.latest_ticks[sym] = existing
        if self.direct and sym == self.direct.symbol:
            self.latest_snapshot = self.direct_snapshot(self.direct, existing)
        active = sym == self.latest_snapshot.get("query_symbol") or any(
            sym in (r["CE"]["symbol"], r["PE"]["symbol"]) for r in self.latest_snapshot.get("chain", []))
        if active:
            self.last_tick_ts = max(self.last_tick_ts, stamp)

        # Update snapshot in-place for instant UI streaming
        if sym in (self.active_underlying, symbol_master.resolve_optionchain_symbol(self.active_underlying)) and self.latest_snapshot.get("spot"):
            self.latest_snapshot["spot"]["ltp"] = ltp_val
            if "change" in existing:
                self.latest_snapshot["spot"]["change"] = existing["change"]
            if "change_pct" in existing:
                self.latest_snapshot["spot"]["change_pct"] = existing["change_pct"]
        else:
            for row in self.latest_snapshot.get("chain", []):
                leg = next((row[k] for k in ("CE", "PE") if row[k]["symbol"] == sym), None)
                if leg is not None:
                    for field in ("ltp", "bid", "ask", "volume", "received_at"):
                        leg[field] = existing.get(field)
                    break

        atm = next((row for row in self.latest_snapshot.get("chain", []) if row["is_atm"]), None)
        if atm:
            self.latest_snapshot["atm_straddle"] = round(atm["CE"]["ltp"] + atm["PE"]["ltp"], 2)
        self.latest_snapshot["timestamp"] = self.last_tick_ts
        self.latest_snapshot["stale"] = self.is_stale()

        for listener in self.tick_listeners:
            try:
                await listener({sym: existing})
            except Exception:
                logger.exception("Market tick processing failed")

        if active and self.mode == "fyers" and self.ws_clients:
            if not self._push_task or self._push_task.done():
                self._push_task = asyncio.create_task(self._push_live())

    async def _push_live(self):
        # Coalesce UI snapshots only. Alerts and execution still receive individual quotes.
        await asyncio.sleep(0.08)
        if self.mode == "fyers":
            await self._broadcast(self.latest_snapshot)

    def _estimate_t_years(self, expiry_date_str: str) -> float:
        for fmt in ("%d-%m-%Y", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(expiry_date_str, fmt).date()
                days = max(1, (dt - datetime.now(timezone.utc).date()).days)
                return days / 365.0
            except Exception:
                continue
        return 4.0 / 365.0

    async def _broadcast(self, snapshot: dict[str, Any]) -> None:
        if not self.ws_clients:
            return
        dead: list[WebSocket] = []
        payload = {"type": "market_snapshot", "data": snapshot}
        for ws in list(self.ws_clients):
            try:
                await ws.send_json(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.ws_clients.discard(ws)

    async def add_client(self, ws: WebSocket) -> None:
        self.ws_clients.add(ws)
        if self.latest_snapshot:
            try:
                await ws.send_json({"type": "market_snapshot", "data": self.latest_snapshot})
            except Exception:
                self.ws_clients.discard(ws)

    def remove_client(self, ws: WebSocket) -> None:
        self.ws_clients.discard(ws)

    async def set_expiry(self, expiry_ts: str) -> str:
        if self.mode != "fyers" or self.direct:
            raise HTTPException(400, "Select a live chain to change expiry")
        self.selected_expiry_ts = expiry_ts
        if self.access_token:
            await self._refresh_option_chain()
        return self.selected_expiry_ts

    async def set_underlying(self, underlying: str, direct=False):
        await symbol_master.ensure_loaded()
        if self.mode != "fyers":
            raise HTTPException(409, "Stop playback to switch instruments.")
        item = symbol_master.contracts.get(underlying)
        if not item or (direct and item.option_type == "IDX"):
            raise HTTPException(400, "Select a listed instrument")
        self.direct = item if direct else None
        self.active_underlying = underlying
        self.selected_expiry_ts = ""
        self.expiries = []
        self.last_tick_ts = 0
        self.latest_snapshot = self.direct_snapshot(item, None) if direct else dict(
            self._disconnected_snapshot(), underlying=underlying, query_symbol=underlying)
        await self._broadcast(self.latest_snapshot)
        if self.access_token:
            await self._refresh_option_chain()
        return {"underlying": underlying, "query_symbol": underlying, "lot_size": item.units}

    async def require_flat(self):
        from sqlalchemy import select
        from app.db.models import Order, Position

        async with AsyncSessionLocal() as db:
            account = User.id == self.owner_id if self.mode == "fyers" else User.replay_owner_id == self.owner_id
            if (await db.scalar(select(Position.id).join(User).where(account, Position.is_open.is_(True)).limit(1))
                    or await db.scalar(select(Order.id).join(User).where(account, Order.status == "OPEN").limit(1))):
                raise HTTPException(409, "Exit open positions and cancel pending orders before changing feeds.")

    async def _set_mode(self, mode):
        self.mode = mode
        self.latest_ticks.clear()
        self.last_tick_ts = 0
        self.engine.practice = mode != "fyers"
        self.engine.simulated = mode == "replay"
        self.engine._pending_prices.clear()
        watch = await self.monitor.reload(self.engine.practice)
        if not self.engine.practice:
            await self.subscribe(watch)

    async def start_history(self, playback):
        if self.mode != "fyers":
            raise HTTPException(409, "Stop the previous replay first")
        await self._set_mode("history")
        self.history = playback
        await self._show_bar()

        async def play():
            while self.history is playback:
                if playback.paused:
                    await asyncio.sleep(0.1)
                    continue
                await asyncio.sleep(1 / playback.speed)
                async with self._history_lock:
                    if not playback.paused and playback.advance():
                        await self._show_bar()

        self._history_task = asyncio.create_task(play())
        return self.latest_snapshot

    async def _show_bar(self):
        playback = self.history
        state = playback.state()
        item = playback.contract
        bar = state["bar"]
        start = playback.bars[0]["open"]
        tick = dict(symbol=item.symbol, ltp=bar["close"], received_at=time.time(), volume=bar["volume"],
                    change=bar["close"] - start, change_pct=100 * (bar["close"] - start) / start)
        self.latest_ticks = {item.symbol: tick}
        self.latest_snapshot = dict(self.direct_snapshot(item, tick), timestamp=bar["time"], history=state)
        for listener in self.tick_listeners:
            await listener(self.latest_ticks)
        await self._broadcast(self.latest_snapshot)

    async def control_history(self, action, speed):
        async with self._history_lock:
            history = self.history
            if not history:
                raise HTTPException(409, "No historical replay running")
            history.speed = speed
            history.paused = action != "play" or history.index + 1 >= len(history.bars)
            if action == "step" and history.advance():
                await self._show_bar()
            else:
                self.latest_snapshot["history"] = history.state()
                await self._broadcast(self.latest_snapshot)
            return self.latest_snapshot

    async def start_replay(self, speed: int = 1) -> dict[str, Any]:
        if self.history:
            raise HTTPException(409, "Stop historical playback first")
        if self.mode != "replay":
            await self._set_mode("replay")
            self.replay_feed.start_session()
            self.latest_ticks.clear()
            self.last_tick_ts = 0
            self.latest_snapshot = dict(self._disconnected_snapshot(), mode="replay", underlying=NIFTY_SPOT_SYMBOL, query_symbol=NIFTY_SPOT_SYMBOL)
        self.replay_feed.speed = max(1, min(10, speed))
        self.latest_snapshot["speed"] = self.replay_feed.speed
        if self._replay_task and not self._replay_task.done():
            return {"mode": "replay", "speed": self.replay_feed.speed}

        async def _replay_loop() -> None:
            while self._running and self.mode == "replay":
                snap = self.replay_feed.next_snapshot()
                snap["speed"] = self.replay_feed.speed
                ticks = snap.pop("ticks", {})
                self.latest_ticks.clear()
                valid_ticks = {}
                for s, t in ticks.items():
                    if is_valid_price(t.get("ltp")):
                        t["received_at"] = snap["timestamp"]
                        self.latest_ticks[s] = t
                        valid_ticks[s] = t
                self.last_tick_ts = time.time()
                self.latest_snapshot = snap
                for listener in self.tick_listeners:
                    try:
                        await listener(valid_ticks)
                    except Exception:
                        logger.exception("Market tick processing failed")
                await self._broadcast(snap)
                await asyncio.sleep(max(0.1, 1.0 / self.replay_feed.speed))

        self._replay_task = asyncio.create_task(_replay_loop())
        return {"mode": "replay", "speed": self.replay_feed.speed}

    async def stop_replay(self) -> dict[str, Any]:
        if self._history_task:
            self._history_task.cancel()
            await asyncio.gather(self._history_task, return_exceptions=True)
            self.history = self._history_task = None
        if self._replay_task:
            self._replay_task.cancel()
            try:
                await self._replay_task
            except asyncio.CancelledError:
                pass
            self._replay_task = None
        await self._set_mode("fyers")
        self.latest_snapshot = self.direct_snapshot(self.direct, None) if self.direct else dict(
            self._disconnected_snapshot(), underlying=self.active_underlying, query_symbol=self.active_underlying)
        await self._broadcast(self.latest_snapshot)
        if self.access_token and self._running:
            await self._refresh_option_chain()
        return {"mode": "fyers"}




router = APIRouter(prefix="/api/market", tags=["market"])


class ExpiryRequest(BaseModel):
    expiry: str


class UnderlyingRequest(BaseModel):
    underlying: str
    direct: bool = False


@router.get("/instruments")
async def list_instruments(
    q: str = Query(default=""),
    segment: str = Query(default="ALL"),
    kind: str = Query(default="ALL"),
    current_user: User = Depends(get_current_user), market_manager=Depends(active_market),
):
    await symbol_master.ensure_loaded()
    items = await asyncio.to_thread(symbol_master.search, q, segment, 80, kind)
    return {"items": items, "segments": symbol_master.status, "count": len(symbol_master.contracts)}


@router.post("/history/start")
async def start_history(body: HistoryRequest, current_user: User = Depends(get_current_user), market_manager=Depends(active_market)):
    await symbol_master.ensure_loaded()
    item = symbol_master.contracts.get(body.symbol)
    if not item or item.option_type == "IDX":
        raise HTTPException(400, "Choose a listed share or derivative contract")
    if body.day > datetime.now(IST).date() or (item.expiry and item.expiry < body.day.isoformat()):
        raise HTTPException(400, "Choose a date when the contract traded")
    candles = body.candles
    if candles is None:
        if not market_manager.access_token:
            raise HTTPException(400, "Connect FYERS for historical data or select a CSV file.")
        model = market_manager.broker.get_model(market_manager.access_token)
        try:
            candles = await asyncio.to_thread(fetch_day, model, item.symbol, body.day)
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(502, "FYERS history request failed. Retry or import a CSV.") from exc
    playback = Playback(item, body.day, candles, "CSV" if body.candles else "FYERS")
    async with market_manager.feed_changes:
        await market_manager.require_flat()
        return await market_manager.start_history(playback)


class PlaybackControl(BaseModel):
    action: str = Field(pattern="^(play|pause|step)$")
    speed: int = Field(default=1, ge=1, le=10)


@router.post("/history/control")
async def control_history(body: PlaybackControl, current_user: User = Depends(get_current_user), market_manager=Depends(active_market)):
    return await market_manager.control_history(body.action, body.speed)


class ReplayStartRequest(BaseModel):
    speed: int = 1


@router.post("/replay/start")
async def api_start_replay(
    body: ReplayStartRequest = ReplayStartRequest(),
    current_user: User = Depends(get_current_user), market_manager=Depends(active_market),
):
    async with market_manager.feed_changes:
        if market_manager.mode == "fyers":
            await market_manager.require_flat()
        return await market_manager.start_replay(body.speed)


@router.post("/replay/stop")
async def api_stop_replay(current_user: User = Depends(get_current_user), market_manager=Depends(active_market)):
    async with market_manager.feed_changes:
        await market_manager.require_flat()
        return await market_manager.stop_replay()


@router.post("/underlying")
async def change_underlying(
    body: UnderlyingRequest,
    current_user: User = Depends(get_current_user), market_manager=Depends(active_market),
):
    return await market_manager.set_underlying(body.underlying.strip(), body.direct)


def oauth_url(market):
    if not settings.ENABLE_FYERS:
        raise HTTPException(403, "FYERS connections are disabled on this deployment")
    state = secrets.token_urlsafe(32)
    market.oauth_state = (state.encode(), time.monotonic() + 600)
    return market.broker.generate_auth_url(state=state)


class FyersConfigRequest(BaseModel):
    app_id: str = Field(max_length=128)
    secret_id: str = Field(max_length=128)
    redirect_uri: str


@router.post("/fyers/config")
async def save_fyers_config(
    body: FyersConfigRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user), market_manager=Depends(active_market),
):
    if not settings.ENABLE_FYERS:
        raise HTTPException(403, "FYERS connections disabled")
    if body.redirect_uri != settings.PUBLIC_ORIGIN + "/api/market/fyers/callback":
        raise HTTPException(400, "Use the registered website callback")
    if market_manager.access_token:
        status = await market_manager.broker.get_token_status(db, current_user.id)
        if status["connected"]:
            raise HTTPException(409, "Disconnect the current FYERS account first")
    if not body.app_id.strip() or not body.secret_id.strip():
        raise HTTPException(status_code=400, detail="App ID and Secret ID are required")
    await market_manager.broker.save_app_config(
        db, current_user.id, body.app_id, body.secret_id, body.redirect_uri
    )
    market_manager.latest_snapshot["configured"] = True
    market_manager.latest_snapshot["error"] = "Fyers API ready. Authorize with Fyers OAuth."
    await market_manager._broadcast(market_manager.latest_snapshot)
    url = oauth_url(market_manager)
    if not url:
        raise HTTPException(502, "FYERS could not generate a login URL")
    return {"configured": True, "url": url}


@router.get("/snapshot")
async def get_snapshot(current_user: User = Depends(get_current_user), market_manager=Depends(active_market)):
    snap = dict(market_manager.latest_snapshot)
    snap["stale"] = market_manager.is_stale()
    return snap


@router.get("/candles")
async def get_candles(
    symbol: str = Query(default=NIFTY_SPOT_SYMBOL),
    resolution: str = Query(default="1"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user), market_manager=Depends(active_market),
):
    if market_manager.history:
        return {"candles": market_manager.history.candles(symbol, resolution), "connected": True,
                "history_time": market_manager.history.state()["bar"]["time"]}
    if market_manager.mode == "replay":
        candles = market_manager.replay_feed.candles(symbol, resolution, market_manager.latest_ticks.get(symbol))
        return {"symbol": symbol, "resolution": resolution, "candles": candles, "connected": True}
    token = market_manager.access_token
    if not token:
        return {"symbol": symbol, "resolution": resolution, "candles": [], "connected": False}
    candles = await asyncio.to_thread(
        market_manager.broker.fetch_history_sync, token, symbol, resolution, 3
    )
    return {"symbol": symbol, "resolution": resolution, "candles": candles, "connected": True}


@router.post("/expiry")
async def change_expiry(
    body: ExpiryRequest,
    current_user: User = Depends(get_current_user), market_manager=Depends(active_market),
):
    active = await market_manager.set_expiry(body.expiry)
    return {"expiry": active}


@router.get("/fyers/status")
async def fyers_status(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user), market_manager=Depends(active_market),
):
    status = await market_manager.broker.get_token_status(db, current_user.id)
    return dict(status, enabled=settings.ENABLE_FYERS)


@router.delete("/fyers/config")
async def disconnect_fyers(db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
                           market_manager=Depends(active_market)):
    async with market_manager.feed_changes:
        if market_manager.mode != "fyers":
            raise HTTPException(409, "Stop replay before disconnecting FYERS")
        await market_manager.require_flat()
        market_manager.oauth_state = None
        market_manager.access_token = None
        market_manager._close_fyers_socket()
        market_manager.broker = FyersClientService()
        market_manager.latest_ticks.clear()
        market_manager.last_tick_ts = 0
        for model in (FyersAppConfig, FyersToken):
            await db.execute(delete(model).where(model.user_id == current_user.id))
        await db.commit()
        market_manager.latest_snapshot = market_manager._disconnected_snapshot()
        await market_manager._broadcast(market_manager.latest_snapshot)
    return {"disconnected": True}


@router.get("/fyers/login-url")
async def fyers_login_url(current_user: User = Depends(get_current_user), market_manager=Depends(active_market)):
    url = oauth_url(market_manager)
    if not url:
        raise HTTPException(
            status_code=400,
            detail="Configure your own FYERS account in Settings",
        )
    return {"url": url}


@router.get("/fyers/callback")
async def fyers_callback(
    auth_code: Optional[str] = Query(default=None),
    code: Optional[str] = Query(default=None),
    state: Optional[str] = Query(default=None),
    current_user: User = Depends(get_current_user), market_manager=Depends(active_market),
    db: AsyncSession = Depends(get_db),
):
    token_code = auth_code or code
    if not token_code or not state:
        return HTMLResponse("<h3>Fyers OAuth failed: missing auth_code or state.</h3>", status_code=400)
    expected = market_manager.oauth_state
    if not expected or expected[1] < time.monotonic() or not secrets.compare_digest(expected[0], state.encode()):
        raise HTTPException(400, "Invalid or expired sign-in request")
    market_manager.oauth_state = None
    user_id = current_user.id
    async with market_manager.feed_changes:
        if not market_manager.broker.is_configured():
            raise HTTPException(409, "Connect FYERS first")
        res = await market_manager.broker.exchange_auth_code(db, user_id, token_code)
        if res.get("ok"):
            await market_manager.activate_fyers(res["access_token"])
    if not res.get("ok"):
        return HTMLResponse("<h3>FYERS authorization failed. Please retry.</h3>", status_code=400)

    return HTMLResponse(
        "<script>if(window.opener){window.opener.postMessage({type:'fyers_connected'},location.origin);"
        "window.close();}else{location.replace('/');}</script>"
        "<h3>FYERS connected. <a href='/'>Return to PaperTrade</a></h3>"
    )
