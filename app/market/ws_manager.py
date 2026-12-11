import asyncio
import time
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, WebSocket
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.security import get_current_user
from app.config import get_settings
from app.db.database import AsyncSessionLocal, get_db
from app.db.models import User
from app.market.fyers_client import NIFTY_SPOT_SYMBOL, fyers_service
from app.market.greeks import (
    calculate_greeks,
    calculate_pcr,
    get_atm_strike,
    is_valid_price,
    round_to_tick,
)
from app.market.replay_feed import ReplayMarketFeed
from app.market.symbol_master import symbol_master

settings = get_settings()

TickListener = Callable[[dict[str, dict[str, Any]]], Awaitable[None]]


class MarketFeedManager:
    """Real-time Fyers API v3 Market Data Manager (Option Chain + FyersDataSocket).
    Zero mock or simulated data.
    """

    def __init__(self) -> None:
        self.mode: str = "fyers"
        self.access_token: Optional[str] = None
        self.active_underlying: str = NIFTY_SPOT_SYMBOL
        self.replay_feed = ReplayMarketFeed()
        self._replay_task: Optional[asyncio.Task] = None
        self.latest_ticks: dict[str, dict[str, Any]] = {}
        self.latest_snapshot: dict[str, Any] = self._disconnected_snapshot()
        self.last_tick_ts: float = 0.0
        self.ws_clients: set[WebSocket] = set()
        self.tick_listeners: list[TickListener] = []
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
            "configured": fyers_service.is_configured(),
            "connected": False,
            "stale": True,
            "error": error or ("FYERS_APP_ID / FYERS_SECRET_ID not set in .env" if not fyers_service.is_configured() else "Fyers API not authenticated for today"),
            "lot_size": settings.NIFTY_LOT_SIZE,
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
        self.tick_listeners.append(listener)

    def get_ltp(self, symbol: str) -> Optional[float]:
        tick = self.latest_ticks.get(symbol)
        if not tick:
            return None
        ltp = tick.get("ltp")
        return float(ltp) if is_valid_price(ltp) else None

    def is_stale(self) -> bool:
        if not self.access_token or self.last_tick_ts <= 0:
            return True
        return (time.time() - self.last_tick_ts) > settings.STALE_TICK_THRESHOLD_SEC

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._loop = asyncio.get_running_loop()
        await symbol_master.ensure_loaded()

        # Check if any user already has a valid Fyers token for today
        async with AsyncSessionLocal() as db:
            token = await fyers_service.get_any_active_token(db)
            if token:
                await self.activate_fyers(token)
            else:
                self.latest_snapshot = self._disconnected_snapshot()

        self._chain_task = asyncio.create_task(self._option_chain_loop())

    async def stop(self) -> None:
        self._running = False
        if self._chain_task:
            self._chain_task.cancel()
            try:
                await self._chain_task
            except asyncio.CancelledError:
                pass
            self._chain_task = None
        self._close_fyers_socket()

    async def activate_fyers(self, access_token: str) -> None:
        self.access_token = access_token
        self._last_error = None
        await self._refresh_option_chain()
        self._start_fyers_socket()

    def _close_fyers_socket(self) -> None:
        if self._fyers_socket is not None:
            try:
                self._fyers_socket.close_connection()
            except Exception:
                pass
            self._fyers_socket = None
        self._subscribed_symbols.clear()

    def _start_fyers_socket(self) -> None:
        if not self.access_token or not fyers_service.is_configured():
            return
        self._close_fyers_socket()
        try:
            from fyers_apiv3.FyersWebsocket import data_ws

            full_token = f"{fyers_service.get_app_id()}:{self.access_token}"
            symbols = list(self._subscribed_symbols) or [NIFTY_SPOT_SYMBOL]

            def on_message(message: dict[str, Any]) -> None:
                if self._loop and self._running:
                    asyncio.run_coroutine_threadsafe(self._handle_ws_tick(message), self._loop)

            def on_error(message: Any) -> None:
                self._last_error = str(message)

            def on_close(message: Any) -> None:
                pass

            def on_open() -> None:
                if self._fyers_socket and symbols:
                    self._fyers_socket.subscribe(symbols=symbols, data_type="SymbolUpdate")
                    self._fyers_socket.keep_running()

            self._fyers_socket = data_ws.FyersDataSocket(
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
            self._fyers_socket.connect()
        except Exception as exc:
            self._last_error = f"Fyers WebSocket error: {exc}"

    async def _option_chain_loop(self) -> None:
        while self._running:
            try:
                if self.mode == "fyers" and self.access_token:
                    await self._refresh_option_chain()
                await asyncio.sleep(settings.OPTION_CHAIN_POLL_SEC)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                self._last_error = str(exc)
                await asyncio.sleep(settings.OPTION_CHAIN_POLL_SEC)

    async def _refresh_option_chain(self) -> None:
        if not self.access_token:
            return
        query_sym = symbol_master.resolve_optionchain_symbol(self.active_underlying)
        resp = await asyncio.to_thread(
            fyers_service.fetch_option_chain_sync,
            self.access_token,
            query_sym,
            15,
            self.selected_expiry_ts,
        )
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

        strikes_map: dict[int, dict[str, Any]] = {}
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

            strike = int(item.get("strike_price") or 0)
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
                "ltp": round_to_tick(ltp) if ltp > 0 else 0.0,
                "bid": round_to_tick(bid) if bid > 0 else 0.0,
                "ask": round_to_tick(ask) if ask > 0 else 0.0,
                "oi": oi,
                "oi_change": oich,
                "volume": vol,
            }

        if spot_ltp <= 0 and self.latest_ticks.get(query_sym):
            spot_ltp = float(self.latest_ticks[query_sym].get("ltp") or 0.0)

        strike_vals = sorted(strikes_map.keys())
        step = (strike_vals[1] - strike_vals[0]) if len(strike_vals) >= 2 else settings.NIFTY_STRIKE_STEP
        atm = get_atm_strike(spot_ltp, step=step) if spot_ltp > 0 else 0
        t_years = self._estimate_t_years(active_expiry_date)
        lot_size = symbol_master.get_lot_size(self.active_underlying)

        total_ce_oi = 0
        total_pe_oi = 0
        chain_rows: list[dict[str, Any]] = []
        valid_ticks: dict[str, dict[str, Any]] = {}

        if is_valid_price(spot_ltp):
            spot_tick = {
                "symbol": query_sym,
                "ltp": round_to_tick(spot_ltp),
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

        self.last_tick_ts = time.time()
        self.latest_snapshot = {
            "timestamp": self.last_tick_ts,
            "mode": "fyers",
            "configured": True,
            "connected": True,
            "stale": False,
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

        if new_symbols - self._subscribed_symbols:
            added = list(new_symbols - self._subscribed_symbols)
            self._subscribed_symbols.update(added)
            if self._fyers_socket:
                try:
                    self._fyers_socket.subscribe(symbols=added, data_type="SymbolUpdate")
                except Exception:
                    pass

        for listener in self.tick_listeners:
            try:
                await listener(valid_ticks)
            except Exception:
                pass

        await self._broadcast(self.latest_snapshot)

    async def _handle_ws_tick(self, msg: dict[str, Any]) -> None:
        sym = msg.get("symbol")
        ltp = msg.get("ltp")
        if not sym or not is_valid_price(ltp):
            return
        ltp_val = round_to_tick(float(ltp))
        existing = self.latest_ticks.get(sym, {"symbol": sym})
        existing["ltp"] = ltp_val
        if is_valid_price(msg.get("bid_price")):
            existing["bid"] = round_to_tick(float(msg["bid_price"]))
        if is_valid_price(msg.get("ask_price")):
            existing["ask"] = round_to_tick(float(msg["ask_price"]))
        if msg.get("vol_traded_today") is not None:
            existing["volume"] = int(msg["vol_traded_today"])
        if msg.get("ch") is not None:
            existing["change"] = round(float(msg["ch"]), 2)
        if msg.get("chp") is not None:
            existing["change_pct"] = round(float(msg["chp"]), 2)

        self.latest_ticks[sym] = existing
        self.last_tick_ts = time.time()

        # Update snapshot in-place for instant UI streaming
        if sym in (NIFTY_SPOT_SYMBOL, self.active_underlying, symbol_master.resolve_optionchain_symbol(self.active_underlying)) and self.latest_snapshot.get("spot"):
            self.latest_snapshot["spot"]["ltp"] = ltp_val
            if "change" in existing:
                self.latest_snapshot["spot"]["change"] = existing["change"]
            if "change_pct" in existing:
                self.latest_snapshot["spot"]["change_pct"] = existing["change_pct"]
        else:
            for row in self.latest_snapshot.get("chain", []):
                if row["CE"]["symbol"] == sym:
                    row["CE"]["ltp"] = ltp_val
                    break
                if row["PE"]["symbol"] == sym:
                    row["PE"]["ltp"] = ltp_val
                    break

        self.latest_snapshot["timestamp"] = self.last_tick_ts
        self.latest_snapshot["stale"] = False

        for listener in self.tick_listeners:
            try:
                await listener({sym: existing})
            except Exception:
                pass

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
        await ws.accept()
        self.ws_clients.add(ws)
        if self.latest_snapshot:
            try:
                await ws.send_json({"type": "market_snapshot", "data": self.latest_snapshot})
            except Exception:
                self.ws_clients.discard(ws)

    def remove_client(self, ws: WebSocket) -> None:
        self.ws_clients.discard(ws)

    async def set_expiry(self, expiry_ts: str) -> str:
        self.selected_expiry_ts = expiry_ts
        if self.access_token:
            await self._refresh_option_chain()
        return self.selected_expiry_ts

    async def set_underlying(self, underlying: str) -> dict[str, Any]:
        self.active_underlying = underlying
        self.selected_expiry_ts = ""
        self.expiries = []
        if self.mode == "fyers" and self.access_token:
            await self._refresh_option_chain()
            self._start_fyers_socket()
        return {
            "underlying": self.active_underlying,
            "query_symbol": symbol_master.resolve_optionchain_symbol(self.active_underlying),
            "lot_size": symbol_master.get_lot_size(self.active_underlying),
        }

    async def start_replay(self, speed: int = 1) -> dict[str, Any]:
        self.mode = "replay"
        self.replay_feed.speed = max(1, min(10, speed))
        if self._replay_task and not self._replay_task.done():
            return {"mode": "replay", "speed": self.replay_feed.speed}

        async def _replay_loop() -> None:
            while self._running and self.mode == "replay":
                snap = self.replay_feed.next_snapshot()
                ticks = snap.pop("ticks", {})
                valid_ticks = {}
                for s, t in ticks.items():
                    if is_valid_price(t.get("ltp")):
                        self.latest_ticks[s] = t
                        valid_ticks[s] = t
                self.last_tick_ts = time.time()
                self.latest_snapshot = snap
                for listener in self.tick_listeners:
                    try:
                        await listener(valid_ticks)
                    except Exception:
                        pass
                await self._broadcast(snap)
                await asyncio.sleep(max(0.1, 1.0 / self.replay_feed.speed))

        self._replay_task = asyncio.create_task(_replay_loop())
        return {"mode": "replay", "speed": self.replay_feed.speed}

    async def stop_replay(self) -> dict[str, Any]:
        self.mode = "fyers"
        if self._replay_task:
            self._replay_task.cancel()
            try:
                await self._replay_task
            except asyncio.CancelledError:
                pass
            self._replay_task = None
        if self.access_token:
            await self._refresh_option_chain()
        else:
            self.latest_snapshot = self._disconnected_snapshot()
            await self._broadcast(self.latest_snapshot)
        return {"mode": "fyers"}


market_manager = MarketFeedManager()

router = APIRouter(prefix="/api/market", tags=["market"])


class ExpiryRequest(BaseModel):
    expiry: str


class UnderlyingRequest(BaseModel):
    underlying: str


@router.get("/instruments")
async def list_instruments(
    q: str = Query(default=""),
    segment: str = Query(default="ALL"),
    current_user: User = Depends(get_current_user),
):
    await symbol_master.ensure_loaded()
    return {"items": symbol_master.search(q, segment=segment, limit=60)}


class ReplayStartRequest(BaseModel):
    speed: int = 1


@router.post("/replay/start")
async def api_start_replay(
    body: ReplayStartRequest = ReplayStartRequest(),
    current_user: User = Depends(get_current_user),
):
    return await market_manager.start_replay(body.speed)


@router.post("/replay/stop")
async def api_stop_replay(current_user: User = Depends(get_current_user)):
    return await market_manager.stop_replay()


@router.post("/underlying")
async def change_underlying(
    body: UnderlyingRequest,
    current_user: User = Depends(get_current_user),
):
    return await market_manager.set_underlying(body.underlying.strip())


class FyersConfigRequest(BaseModel):
    app_id: str
    secret_id: str
    redirect_uri: str


@router.post("/fyers/config")
async def save_fyers_config(
    body: FyersConfigRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if not body.app_id.strip() or not body.secret_id.strip():
        raise HTTPException(status_code=400, detail="App ID and Secret ID are required")
    await fyers_service.save_app_config(
        db, current_user.id, body.app_id, body.secret_id, body.redirect_uri
    )
    market_manager.latest_snapshot["configured"] = True
    market_manager.latest_snapshot["error"] = "Fyers API ready. Authorize with Fyers OAuth."
    await market_manager._broadcast(market_manager.latest_snapshot)
    url = fyers_service.generate_auth_url(state=str(current_user.id))
    return {"configured": True, "url": url}


@router.get("/snapshot")
async def get_snapshot(current_user: User = Depends(get_current_user)):
    snap = dict(market_manager.latest_snapshot)
    snap["stale"] = market_manager.is_stale()
    return snap


@router.get("/candles")
async def get_candles(
    symbol: str = Query(default=NIFTY_SPOT_SYMBOL),
    resolution: str = Query(default="1"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    token = await fyers_service.get_active_access_token(db, current_user.id) or market_manager.access_token
    if not token:
        return {"symbol": symbol, "resolution": resolution, "candles": [], "connected": False}
    candles = await asyncio.to_thread(
        fyers_service.fetch_history_sync, token, symbol, resolution, 3
    )
    return {"symbol": symbol, "resolution": resolution, "candles": candles, "connected": True}


@router.post("/expiry")
async def change_expiry(
    body: ExpiryRequest,
    current_user: User = Depends(get_current_user),
):
    active = await market_manager.set_expiry(body.expiry)
    return {"expiry": active}


@router.get("/fyers/status")
async def fyers_status(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return await fyers_service.get_token_status(db, current_user.id)


@router.get("/fyers/login-url")
async def fyers_login_url(current_user: User = Depends(get_current_user)):
    url = fyers_service.generate_auth_url(state=str(current_user.id))
    if not url:
        raise HTTPException(
            status_code=400,
            detail="FYERS_APP_ID / FYERS_SECRET_ID not configured in .env",
        )
    return {"url": url}


@router.get("/fyers/callback")
async def fyers_callback(
    auth_code: Optional[str] = Query(default=None),
    code: Optional[str] = Query(default=None),
    state: Optional[str] = Query(default=None),
    db: AsyncSession = Depends(get_db),
):
    token_code = auth_code or code
    if not token_code or not state:
        return HTMLResponse("<h3>Fyers OAuth failed: missing auth_code or state.</h3>", status_code=400)
    try:
        user_id = int(state)
    except ValueError:
        return HTMLResponse("<h3>Invalid OAuth state.</h3>", status_code=400)

    res = await fyers_service.exchange_auth_code(db, user_id, token_code)
    if not res.get("ok"):
        return HTMLResponse(f"<h3>Fyers Token Exchange Failed: {res.get('error')}</h3>", status_code=400)

    await market_manager.activate_fyers(res["access_token"])
    return HTMLResponse(
        "<script>window.opener && window.opener.postMessage({type:'fyers_connected'}, '*'); window.close();</script>"
        "<h3>Fyers Connected! Live NIFTY feed activated. You can close this window.</h3>"
    )
