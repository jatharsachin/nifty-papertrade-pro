import asyncio
from collections import deque
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.database import AsyncSessionLocal
from app.db.models import MasterSettings, Order, Position, RiskSettings, TradeHistory, User
from app.market.greeks import (
    format_nifty_option_symbol,
    is_valid_price,
    round_currency,
)
from app.market.symbol_master import symbol_master
from app.trading.margin_engine import calculate_charges, calculate_required_margin
from app.trading.risk_manager import day_realized, day_start, evaluate_auto_square_off, evaluate_daily_max_loss

settings = get_settings()


class OrderEngine:
    def __init__(self) -> None:
        self._user_locks: dict[int, asyncio.Lock] = {}
        self._tick_busy: bool = False
        self._pending_prices: deque[dict[str, float]] = deque()
        self._last_mtm_persist_ts: float = 0.0
        self.owner_id = None
        self.practice = False
        self.simulated = False

    def get_user_lock(self, user_id: int) -> asyncio.Lock:
        if user_id not in self._user_locks:
            self._user_locks[user_id] = asyncio.Lock()
        return self._user_locks[user_id]

    async def place_order(self, db: AsyncSession, user: User, **params: Any) -> Order:
        async with self.get_user_lock(user.id):
            await db.refresh(user)
            order = await self.place_locked(db, user, **params)
            await db.commit()
            return order

    async def place_group(self, db: AsyncSession, user: User, legs: list[dict], expected: str) -> list[Order]:
        """Keep basket fills or both resting OCO legs in one transaction."""
        async with self.get_user_lock(user.id):
            await db.refresh(user)
            orders = []
            try:
                for leg in legs:
                    order = await self.place_locked(db, user, **leg)
                    if order.status != expected:
                        raise ValueError(order.rejection_reason or "Check OCO prices against the current quote")
                    orders.append(order)
                await db.commit()
            except Exception:
                await db.rollback()
                raise
            return orders

    async def _check_risk(
        self, db: AsyncSession, user: User, sym: str, side: str, qty: int, lots: int
    ) -> RiskSettings | None:
        risk_res = await db.execute(
            select(RiskSettings).where(RiskSettings.user_id == user.id)
        )
        risk = risk_res.scalar_one_or_none()
        if risk:
            # Check if this order is closing an existing opposite-side position (exits are always allowed)
            opp_res = await db.execute(
                select(Position).where(
                    Position.user_id == user.id,
                    Position.symbol == sym,
                    Position.is_open.is_(True),
                    Position.side != side,
                )
            )
            opposite = opp_res.scalar_one_or_none()
            is_closing = opposite is not None and qty <= opposite.qty

            if not is_closing:
                if risk.kill_switch_triggered:
                    raise ValueError("Daily Max Loss kill-switch is active. Reset risk or account to trade.")
                if risk.daily_profit_lock > 0 and await day_realized(db, user, risk) >= risk.daily_profit_lock:
                    raise ValueError(f"Daily Profit Lock (₹{risk.daily_profit_lock:.0f}) reached. New entries locked.")
                if risk.cooldown_minutes > 0 and risk.last_loss_at is not None:
                    last_loss = risk.last_loss_at
                    if last_loss.tzinfo is None:
                        last_loss = last_loss.replace(tzinfo=timezone.utc)
                    elapsed_min = (datetime.now(timezone.utc) - last_loss).total_seconds() / 60.0
                    if elapsed_min < risk.cooldown_minutes:
                        rem_min = int(risk.cooldown_minutes - elapsed_min) + 1
                        raise ValueError(f"Post-loss cooldown active ({rem_min}m remaining).")
                if risk.max_trades_per_day > 0:
                    today_start = day_start(risk)
                    filled_count = await db.scalar(
                        select(func.count(Order.id)).where(
                            Order.user_id == user.id,
                            Order.status == "FILLED",
                            Order.filled_at >= today_start,
                        )
                    )
                    if filled_count >= risk.max_trades_per_day:
                        raise ValueError(f"Max trades/day limit ({risk.max_trades_per_day}) reached.")

            open_pos_res = await db.execute(
                select(Position).where(Position.user_id == user.id, Position.is_open.is_(True))
            )
            current_open_lots = sum(p.lots for p in open_pos_res.scalars().all() if p.option_type != "EQ")
            item = symbol_master.contracts.get(sym)
            if item and item.option_type == "EQ":
                return risk
            if not is_closing and current_open_lots + lots - (2 * opposite.lots if opposite else 0) > risk.max_open_lots:
                raise ValueError(f"Max open lots limit ({risk.max_open_lots}) exceeded.")

        return risk

    async def place_locked(
        self,
        db: AsyncSession,
        user: User,
        *,
        strike: float,
        option_type: str,
        expiry: str,
        side: str,
        order_type: str,
        lots: int,
        ltp: Optional[float],
        price: Optional[float] = None,
        trigger_price: Optional[float] = None,
        trail_offset: Optional[float] = None,
        sl_price: Optional[float] = None,
        target_price: Optional[float] = None,
        tsl_offset: Optional[float] = None,
        symbol: Optional[str] = None,
        exit_units: Optional[int] = None,
        bid: Optional[float] = None,
        ask: Optional[float] = None,
        oco_group_id: Optional[str] = None,
        scale_out_enabled: Optional[bool] = None,
    ) -> Order:
        side = side.upper()
        order_type = order_type.upper()
        option_type = option_type.upper()

        if side not in ("BUY", "SELL"):
            raise ValueError("side must be BUY or SELL")
        if option_type not in ("CE", "PE", "FUT", "EQ"):
            raise ValueError("Unsupported instrument type")
        if option_type in ("EQ", "FUT") and not symbol:
            raise ValueError("Choose an exact market symbol")
        if order_type not in ("MARKET", "LIMIT", "SL", "SL-LIMIT", "TSL"):
            raise ValueError("Unsupported order type")
        if lots <= 0:
            raise ValueError("lots must be >= 1")
        if not is_valid_price(ltp):
            raise ValueError("Live market price unavailable or invalid for this contract")

        sym = symbol or format_nifty_option_symbol(expiry, strike, option_type)
        lot_size = exit_units or symbol_master.get_lot_size(sym)
        if self.simulated and not exit_units:
            lot_size = settings.NIFTY_LOT_SIZE
        qty = lots * lot_size
        current_ltp = symbol_master.price(sym, float(ltp))
        if current_ltp <= 0:
            raise ValueError("Invalid contract price")

        risk = await self._check_risk(db, user, sym, side, qty, lots)

        limit_px = symbol_master.price(sym, price) if is_valid_price(price) else current_ltp
        trig_px = symbol_master.price(sym, trigger_price) if is_valid_price(trigger_price) else None
        t_offset = symbol_master.price(sym, trail_offset) if is_valid_price(trail_offset) else None

        if order_type in ("LIMIT", "SL-LIMIT") and (not is_valid_price(price) or limit_px <= 0):
            raise ValueError("LIMIT order requires a valid limit price")
        if order_type in ("SL", "SL-LIMIT") and not is_valid_price(trig_px):
            raise ValueError("SL order requires a valid trigger price")
        if order_type == "SL-LIMIT":
            if side == "BUY" and not current_ltp < trig_px <= limit_px:
                raise ValueError("Buy SL-Limit requires LTP < trigger ≤ limit")
            if side == "SELL" and not current_ltp > trig_px >= limit_px:
                raise ValueError("Sell SL-Limit requires LTP > trigger ≥ limit")
        if order_type == "TSL":
            if not is_valid_price(trig_px) or not is_valid_price(t_offset):
                raise ValueError("TSL order requires valid trigger_price and trail_offset")

        order = Order(
            user_id=user.id,
            symbol=sym,
            strike=strike,
            option_type=option_type,
            expiry=expiry,
            side=side,
            order_type=order_type,
            qty=qty,
            lots=lots,
            price=limit_px,
            trigger_price=trig_px,
            trail_offset=t_offset,
            trail_peak_price=current_ltp if order_type == "TSL" else None,
            oco_group_id=oco_group_id,
            sl_price=symbol_master.price(sym, sl_price) if is_valid_price(sl_price) else None,
            target_price=symbol_master.price(sym, target_price) if is_valid_price(target_price) else None,
            tsl_offset=symbol_master.price(sym, tsl_offset) if is_valid_price(tsl_offset) else None,
            scale_out_enabled=scale_out_enabled if scale_out_enabled is not None else bool(risk and risk.auto_scale_out),
            status="OPEN",
        )
        db.add(order)
        await db.flush()

        should_fill_now = False
        fill_price = current_ltp

        if order_type == "MARKET":
            should_fill_now = True
            if risk and risk.use_bid_ask_fill:
                if side == "BUY" and is_valid_price(ask):
                    fill_price = symbol_master.price(sym, float(ask))
                elif side == "SELL" and is_valid_price(bid):
                    fill_price = symbol_master.price(sym, float(bid))
            if risk and risk.slippage_pct > 0:
                mult = 1.0 + (risk.slippage_pct / 100.0) if side == "BUY" else max(0.01, 1.0 - (risk.slippage_pct / 100.0))
                fill_price = max(symbol_master.get_tick_size(sym), symbol_master.price(sym, fill_price * mult))
        elif order_type == "LIMIT":
            if (side == "BUY" and current_ltp <= limit_px) or (
                side == "SELL" and current_ltp >= limit_px
            ):
                should_fill_now = True
                fill_price = current_ltp
        elif order_type == "SL":
            if trig_px is not None and (
                (side == "BUY" and current_ltp >= trig_px)
                or (side == "SELL" and current_ltp <= trig_px)
            ):
                should_fill_now = True

        if should_fill_now:
            await self._execute_fill(db, user, order, fill_price)

        await db.flush()
        return order

    async def _has_hedge_for_sell(self, db: AsyncSession, user_id: int, expiry: str, symbol: str, kind: str, exclude_id: int | None = None) -> bool:
        res = await db.execute(
            select(Position).where(
                Position.user_id == user_id,
                Position.is_open.is_(True),
                Position.side == "BUY",
                Position.option_type == kind,
                Position.id != exclude_id,
                Position.expiry == expiry,
            )
        )
        return any(symbol_master.group(p.symbol) == symbol_master.group(symbol) for p in res.scalars())

    async def _execute_fill(
        self,
        db: AsyncSession,
        user: User,
        order: Order,
        fill_price: float,
        sl_price: Optional[float] = None,
        target_price: Optional[float] = None,
        tsl_offset: Optional[float] = None,
        exit_reason: str = "MANUAL",
        scale_out_enabled: Optional[bool] = None,
    ) -> None:
        """Atomically fill an order, update/create Position, and update User margin/P&L."""
        if order.status != "OPEN":
            return

        sl_price = order.sl_price if sl_price is None else sl_price
        target_price = order.target_price if target_price is None else target_price
        tsl_offset = order.tsl_offset if tsl_offset is None else tsl_offset
        if scale_out_enabled is None:
            scale_out_enabled = bool(order.scale_out_enabled)

        now = datetime.now(timezone.utc)
        fill_px = symbol_master.price(order.symbol, fill_price)
        m_res = await db.execute(select(MasterSettings).where(MasterSettings.user_id == user.id))
        master = m_res.scalar_one_or_none()
        brk_per_ord = master.brokerage_per_order if master else None
        sell_m_lot = master.option_sell_margin_per_lot if master else None
        hedge_pct = master.hedge_margin_benefit_pct if master else None
        buy_mult = master.buy_margin_multiplier if master else 1.0
        charges = calculate_charges(order.side, fill_px, order.qty, brokerage_per_order=brk_per_ord)

        # Check existing open position on same symbol
        pos_res = await db.execute(
            select(Position).where(
                Position.user_id == user.id,
                Position.symbol == order.symbol,
                Position.is_open.is_(True),
            )
        )
        existing_pos = pos_res.scalar_one_or_none()

        lot_size = order.qty // order.lots
        if existing_pos and existing_pos.qty != existing_pos.lots * lot_size:
            order.status = "REJECTED"
            order.rejection_reason = "Lot size changed. Close the existing position from Positions first."
            order.updated_at = now
            return
        closing = existing_pos and existing_pos.side != order.side
        close_qty = min(existing_pos.qty, order.qty) if closing else 0
        rem_qty = order.qty - close_qty
        released_margin = round_currency(existing_pos.margin_blocked * close_qty / existing_pos.qty) if closing else 0
        gross_pnl = 0.0
        if closing:
            gross_pnl = round_currency((fill_px - existing_pos.avg_price) * close_qty * (1 if existing_pos.side == "BUY" else -1))
        req_margin = 0.0
        if rem_qty:
            has_hedge = order.side == "SELL" and await self._has_hedge_for_sell(
                db, user.id, order.expiry, order.symbol, order.option_type, existing_pos.id if closing else None)
            req_margin = calculate_required_margin(
                order.side, fill_px, rem_qty // lot_size, lot_size=lot_size, has_hedge=has_hedge, instrument=order.option_type,
                sell_margin_per_lot=sell_m_lot, hedge_benefit_pct=hedge_pct, buy_multiplier=buy_mult,
            )
            available = round_currency(user.available_margin + released_margin + gross_pnl)
            if available < round_currency(req_margin + charges.total):
                order.status = "REJECTED"
                order.rejection_reason = (
                    f"Insufficient margin: required {req_margin + charges.total:.2f}, available {available:.2f}"
                )
                order.updated_at = now
                return

        if rem_qty and tsl_offset and sl_price is None:
            stop = fill_px - tsl_offset if order.side == "BUY" else fill_px + tsl_offset
            sl_price = symbol_master.price(order.symbol, max(symbol_master.get_tick_size(order.symbol), stop))

        # Cancel linked OCO peer orders if part of an OCO group
        if order.oco_group_id:
            oco_res = await db.execute(
                select(Order).where(
                    Order.user_id == user.id,
                    Order.oco_group_id == order.oco_group_id,
                    Order.status == "OPEN",
                    Order.id != order.id,
                )
            )
            for peer in oco_res.scalars().all():
                peer.status = "CANCELLED"
                peer.rejection_reason = "OCO_PEER_FILLED"
                peer.updated_at = datetime.now(timezone.utc)

        # Case 1: Closing or reducing an opposite-side position
        if closing:
            close_lots = close_qty // lot_size
            allocated = round_currency(existing_pos.entry_fees * close_qty / existing_pos.qty)
            existing_pos.entry_fees = round_currency(existing_pos.entry_fees - allocated)
            exit_fees = round_currency(charges.total * close_qty / order.qty)
            trade_fees = round_currency(allocated + exit_fees)
            net_pnl = round_currency(gross_pnl - trade_fees)

            trade = TradeHistory(
                user_id=user.id,
                position_id=existing_pos.id,
                order_id=order.id,
                symbol=order.symbol,
                strike=order.strike,
                option_type=order.option_type,
                expiry=order.expiry,
                side=existing_pos.side,
                qty=close_qty,
                entry_price=existing_pos.avg_price,
                exit_price=fill_px,
                gross_pnl=round_currency(gross_pnl),
                charges=trade_fees,
                net_pnl=net_pnl,
                entry_time=existing_pos.created_at,
                exit_time=now,
                exit_reason=exit_reason,
            )
            db.add(trade)
            if net_pnl < 0:
                r_res = await db.execute(select(RiskSettings).where(RiskSettings.user_id == user.id))
                r_row = r_res.scalar_one_or_none()
                if r_row:
                    r_row.last_loss_at = now

            user.blocked_margin = max(0.0, round_currency(user.blocked_margin - released_margin))
            user.realized_pnl = round_currency(user.realized_pnl + gross_pnl)
            user.total_charges = round_currency(user.total_charges + charges.total)
            user.available_margin = round_currency(
                user.virtual_capital + user.realized_pnl - user.total_charges - user.blocked_margin
            )

            existing_pos.qty -= close_qty
            existing_pos.lots = max(0, existing_pos.lots - close_lots)
            existing_pos.margin_blocked = max(
                0.0, round_currency(existing_pos.margin_blocked - released_margin)
            )
            existing_pos.realized_pnl = round_currency(existing_pos.realized_pnl + gross_pnl)
            existing_pos.last_price = fill_px
            existing_pos.updated_at = now

            if existing_pos.qty == 0:
                existing_pos.is_open = False
                existing_pos.closed_at = now

            order.status = "FILLED"
            order.filled_price = fill_px
            order.charges = charges.total
            order.parent_position_id = existing_pos.id
            order.filled_at = now
            order.updated_at = now

            # If order qty exceeded existing position qty, open remaining on the new side
            if rem_qty > 0:
                rem_lots = rem_qty // lot_size
                order.margin_blocked = req_margin
                user.blocked_margin = round_currency(user.blocked_margin + req_margin)
                user.available_margin = round_currency(
                    user.virtual_capital + user.realized_pnl - user.total_charges - user.blocked_margin
                )
                new_pos = Position(
                    user_id=user.id,
                    symbol=order.symbol,
                    strike=order.strike,
                    option_type=order.option_type,
                    expiry=order.expiry,
                    side=order.side,
                    qty=rem_qty,
                    entry_fees=round_currency(charges.total - exit_fees),
                    lots=rem_lots,
                    avg_price=fill_px,
                    last_price=fill_px,
                    margin_blocked=req_margin,
                    sl_price=sl_price,
                    target_price=target_price,
                    tsl_offset=tsl_offset,
                    tsl_peak_price=fill_px if tsl_offset else None,
                    scale_out_enabled=scale_out_enabled,
                    is_open=True,
                )
                db.add(new_pos)
            return

        # Case 2: Opening or adding to same-side position
        user.blocked_margin = round_currency(user.blocked_margin + req_margin)
        user.total_charges = round_currency(user.total_charges + charges.total)
        user.available_margin = round_currency(
            user.virtual_capital + user.realized_pnl - user.total_charges - user.blocked_margin
        )

        if existing_pos:
            total_qty = existing_pos.qty + order.qty
            weighted_avg = (
                (existing_pos.avg_price * existing_pos.qty) + (fill_px * order.qty)
            ) / total_qty
            existing_pos.avg_price = weighted_avg
            existing_pos.entry_fees = round_currency(existing_pos.entry_fees + charges.total)
            existing_pos.qty = total_qty
            existing_pos.lots += order.lots
            existing_pos.margin_blocked = round_currency(existing_pos.margin_blocked + req_margin)
            existing_pos.last_price = fill_px
            if sl_price is not None:
                existing_pos.sl_price = sl_price
            if target_price is not None:
                existing_pos.target_price = target_price
            if tsl_offset is not None:
                existing_pos.tsl_offset = tsl_offset
                existing_pos.tsl_peak_price = fill_px
            existing_pos.updated_at = now
            pos_id = existing_pos.id
        else:
            new_pos = Position(
                user_id=user.id,
                symbol=order.symbol,
                strike=order.strike,
                option_type=order.option_type,
                expiry=order.expiry,
                side=order.side,
                qty=order.qty,
                lots=order.lots,
                avg_price=fill_px,
                last_price=fill_px,
                margin_blocked=req_margin,
                entry_fees=charges.total,
                sl_price=sl_price,
                target_price=target_price,
                tsl_offset=tsl_offset,
                tsl_peak_price=fill_px if tsl_offset else None,
                scale_out_enabled=scale_out_enabled,
                is_open=True,
            )
            db.add(new_pos)
            await db.flush()
            pos_id = new_pos.id

        order.status = "FILLED"
        order.filled_price = fill_px
        order.margin_blocked = req_margin
        order.charges = charges.total
        order.parent_position_id = pos_id
        order.filled_at = now
        order.updated_at = now

    async def _fill_pending(self, db: AsyncSession, user: User, order: Order, price: float,
                            exit_reason: str = "MANUAL") -> None:
        try:
            await self._check_risk(db, user, order.symbol, order.side, order.qty, order.lots)
        except ValueError as exc:
            order.status = "REJECTED"
            order.rejection_reason = str(exc)
            order.updated_at = datetime.now(timezone.utc)
            return
        await self._execute_fill(db, user, order, price, exit_reason=exit_reason)

    async def on_ticks(self, ticks: dict[str, dict[str, Any]]) -> None:
        """Batch different symbols without overwriting a stop or target crossing."""
        prices = {sym: float(t["ltp"]) for sym, t in ticks.items() if is_valid_price(t.get("ltp"))}
        if not prices:
            return
        if self._pending_prices and prices.keys().isdisjoint(self._pending_prices[-1]):
            self._pending_prices[-1].update(prices)
        else:
            self._pending_prices.append(prices)
        if self._tick_busy:
            return

        self._tick_busy = True
        try:
            while self._pending_prices:
                price_lookup = self._pending_prices.popleft()
                await self._process_price_batch(price_lookup)
        finally:
            self._tick_busy = False

    async def _process_price_batch(self, price_lookup: dict[str, float]) -> None:
        import time

        async with AsyncSessionLocal() as db:
            orders = select(Order).where(Order.status == "OPEN")
            positions = select(Position).where(Position.is_open.is_(True))
            if self.owner_id is not None:
                account = User.replay_owner_id == self.owner_id if self.practice else User.id == self.owner_id
                orders = orders.join(User).where(account)
                positions = positions.join(User).where(account)
            open_orders_res = await db.execute(orders)
            open_orders = list(open_orders_res.scalars().all())

            open_pos_res = await db.execute(positions)
            open_positions = list(open_pos_res.scalars().all())

            user_ids = {o.user_id for o in open_orders} | {p.user_id for p in open_positions}
            if not user_ids:
                return

            now_ts = time.monotonic()
            should_persist_mtm = self.practice or (now_ts - self._last_mtm_persist_ts) >= 1.0
            if should_persist_mtm:
                self._last_mtm_persist_ts = now_ts

            for uid in user_ids:
                u_orders = [o for o in open_orders if o.user_id == uid]
                u_pos_snapshot = [p for p in open_positions if p.user_id == uid]
                # Throttle unrelated ticks only. A brief loss can trigger the daily limit.
                relevant = any(o.symbol in price_lookup for o in u_orders) or any(
                    p.symbol in price_lookup for p in u_pos_snapshot
                )
                if not relevant and not should_persist_mtm:
                    continue

                lock = self.get_user_lock(uid)
                async with lock, AsyncSessionLocal() as locked_db:
                    # The initial scan may predate a manual close, edit or cancellation.
                    u_orders = list(await locked_db.scalars(
                        select(Order).where(Order.user_id == uid, Order.status == "OPEN").order_by(Order.id)
                    ))
                    user_res = await locked_db.execute(select(User).where(User.id == uid))
                    user = user_res.scalar_one_or_none()
                    if not user or (user.replay_owner_id is not None) != self.practice:
                        continue

                    # 1. Evaluate OPEN orders (LIMIT / SL / TSL)
                    for order in u_orders:
                        if order.status != "OPEN":
                            continue
                        ltp = price_lookup.get(order.symbol)
                        if not is_valid_price(ltp):
                            continue
                        cur = symbol_master.price(order.symbol, ltp)

                        if order.order_type == "SL-LIMIT":
                            if (order.side == "BUY" and cur >= order.trigger_price) or (
                                order.side == "SELL" and cur <= order.trigger_price
                            ):
                                # Persist activation across gaps, reversals and restarts.
                                order.order_type = "SL-LIMIT-ON"

                        if order.order_type in ("LIMIT", "SL-LIMIT-ON"):
                            if (order.side == "BUY" and cur <= order.price) or (
                                order.side == "SELL" and cur >= order.price
                            ):
                                await self._fill_pending(locked_db, user, order, cur)

                        elif order.order_type == "SL" and order.trigger_price is not None:
                            if (order.side == "BUY" and cur >= order.trigger_price) or (
                                order.side == "SELL" and cur <= order.trigger_price
                            ):
                                await self._fill_pending(locked_db, user, order, cur, exit_reason="SL_HIT")

                        elif (
                            order.order_type == "TSL"
                            and order.trigger_price is not None
                            and order.trail_offset is not None
                        ):
                            peak = order.trail_peak_price or cur
                            if order.side == "SELL":
                                if cur > peak:
                                    order.trail_peak_price = cur
                                    order.trigger_price = symbol_master.price(order.symbol, max(symbol_master.get_tick_size(order.symbol), cur - order.trail_offset))
                                if cur <= order.trigger_price:
                                    await self._fill_pending(locked_db, user, order, cur, exit_reason="TSL_HIT")
                            else:
                                if cur < peak:
                                    order.trail_peak_price = cur
                                    order.trigger_price = symbol_master.price(order.symbol, cur + order.trail_offset)
                                if cur >= order.trigger_price:
                                    await self._fill_pending(locked_db, user, order, cur, exit_reason="TSL_HIT")

                        await locked_db.flush()

                    # 2. Evaluate Open Positions (MTM update + SL/Target/TSL)
                    u_positions_res = await locked_db.execute(
                        select(Position).where(Position.user_id == uid, Position.is_open.is_(True))
                    )
                    u_positions = list(u_positions_res.scalars().all())
                    unrealized_mtm = 0.0

                    for pos in u_positions:
                        ltp = price_lookup.get(pos.symbol)
                        if not is_valid_price(ltp):
                            direction = 1 if pos.side == "BUY" else -1
                            unrealized_mtm += direction * (pos.last_price - pos.avg_price) * pos.qty
                            continue
                        pos.last_price = symbol_master.price(pos.symbol, ltp)

                        if pos.tsl_offset and pos.tsl_offset > 0:
                            peak = pos.tsl_peak_price or pos.avg_price
                            if pos.side == "BUY":
                                if pos.last_price > peak:
                                    pos.tsl_peak_price = pos.last_price
                                    new_sl = symbol_master.price(pos.symbol, max(symbol_master.get_tick_size(pos.symbol), pos.last_price - pos.tsl_offset))
                                    if pos.sl_price is None or new_sl > pos.sl_price:
                                        pos.sl_price = new_sl
                            else:
                                if pos.last_price < peak:
                                    pos.tsl_peak_price = pos.last_price
                                    new_sl = symbol_master.price(pos.symbol, pos.last_price + pos.tsl_offset)
                                    if pos.sl_price is None or new_sl < pos.sl_price:
                                        pos.sl_price = new_sl

                        # Auto Scale-Out at +25% profit (book 50% lots & shift SL to cost)
                        if (
                            pos.scale_out_enabled
                            and not pos.scale_out_done
                            and pos.lots >= 2
                            and pos.avg_price > 0
                        ):
                            gain_pct = (
                                (pos.last_price - pos.avg_price) / pos.avg_price
                                if pos.side == "BUY"
                                else (pos.avg_price - pos.last_price) / pos.avg_price
                            )
                            if gain_pct >= 0.25:
                                book_lots = max(1, pos.lots // 2)
                                book_qty = book_lots * (pos.qty // pos.lots)
                                exit_side = "SELL" if pos.side == "BUY" else "BUY"
                                scale_order = Order(
                                    user_id=uid,
                                    symbol=pos.symbol,
                                    strike=pos.strike,
                                    option_type=pos.option_type,
                                    expiry=pos.expiry,
                                    side=exit_side,
                                    order_type="MARKET",
                                    qty=book_qty,
                                    lots=book_lots,
                                    price=pos.last_price,
                                    status="OPEN",
                                )
                                locked_db.add(scale_order)
                                await locked_db.flush()
                                await self._execute_fill(
                                    locked_db, user, scale_order, pos.last_price, exit_reason="AUTO_SCALE_OUT"
                                )
                                pos.scale_out_done = True
                                tighter = max if pos.side == "BUY" else min
                                pos.sl_price = tighter(pos.sl_price or pos.avg_price, pos.avg_price)

                        exit_reason: Optional[str] = None
                        if pos.side == "BUY":
                            if pos.sl_price is not None and pos.last_price <= pos.sl_price:
                                exit_reason = "TSL_HIT" if pos.tsl_offset else "SL_HIT"
                            elif pos.target_price is not None and pos.last_price >= pos.target_price:
                                exit_reason = "TARGET_HIT"
                        else:
                            if pos.sl_price is not None and pos.last_price >= pos.sl_price:
                                exit_reason = "TSL_HIT" if pos.tsl_offset else "SL_HIT"
                            elif pos.target_price is not None and pos.last_price <= pos.target_price:
                                exit_reason = "TARGET_HIT"

                        if exit_reason:
                            exit_side = "SELL" if pos.side == "BUY" else "BUY"
                            exit_order = Order(
                                user_id=uid,
                                symbol=pos.symbol,
                                strike=pos.strike,
                                option_type=pos.option_type,
                                expiry=pos.expiry,
                                side=exit_side,
                                order_type="MARKET",
                                qty=pos.qty,
                                lots=pos.lots,
                                price=pos.last_price,
                                status="OPEN",
                            )
                            locked_db.add(exit_order)
                            await locked_db.flush()
                            await self._execute_fill(
                                locked_db, user, exit_order, pos.last_price, exit_reason=exit_reason
                            )
                        else:
                            if pos.side == "BUY":
                                unrealized_mtm += (pos.last_price - pos.avg_price) * pos.qty
                            else:
                                unrealized_mtm += (pos.avg_price - pos.last_price) * pos.qty

                    await locked_db.commit()

                    # 3. Check Daily Max Loss kill-switch & Intraday Auto Square-Off
                    triggered = await evaluate_daily_max_loss(locked_db, user, unrealized_mtm, price_lookup)
                    if not triggered and not self.practice:
                        await evaluate_auto_square_off(locked_db, user, price_lookup)


order_engine = OrderEngine()
