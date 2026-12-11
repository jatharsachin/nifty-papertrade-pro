import asyncio
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.database import AsyncSessionLocal
from app.db.models import MasterSettings, Order, Position, RiskSettings, TradeHistory, User
from app.market.greeks import (
    format_nifty_option_symbol,
    is_valid_price,
    round_currency,
    round_to_tick,
)
from app.market.symbol_master import symbol_master
from app.trading.margin_engine import calculate_charges, calculate_required_margin
from app.trading.risk_manager import evaluate_auto_square_off, evaluate_daily_max_loss

settings = get_settings()


class OrderEngine:
    def __init__(self) -> None:
        self._user_locks: dict[int, asyncio.Lock] = {}
        self._tick_busy: bool = False
        self._pending_prices: dict[str, float] = {}
        self._last_mtm_persist_ts: float = 0.0

    def get_user_lock(self, user_id: int) -> asyncio.Lock:
        if user_id not in self._user_locks:
            self._user_locks[user_id] = asyncio.Lock()
        return self._user_locks[user_id]

    async def place_order(
        self,
        db: AsyncSession,
        user: User,
        *,
        strike: int,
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
        if option_type not in ("CE", "PE"):
            raise ValueError("option_type must be CE or PE")
        if order_type not in ("MARKET", "LIMIT", "SL", "TSL"):
            raise ValueError("order_type must be MARKET, LIMIT, SL, or TSL")
        if lots <= 0:
            raise ValueError("lots must be >= 1")
        if not is_valid_price(ltp):
            raise ValueError("Live market price unavailable or invalid for this contract")

        sym = symbol or format_nifty_option_symbol(expiry, strike, option_type)
        lot_size = symbol_master.get_lot_size(sym)
        qty = lots * lot_size
        current_ltp = round_to_tick(float(ltp))

        lock = self.get_user_lock(user.id)
        async with lock:
            # Refresh user & risk settings inside lock
            await db.refresh(user)
            risk_res = await db.execute(
                select(RiskSettings).where(RiskSettings.user_id == user.id)
            )
            risk = risk_res.scalar_one_or_none()
            if risk and risk.kill_switch_triggered:
                raise ValueError("Daily Max Loss kill-switch is active. Reset risk or account to trade.")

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
                is_closing = opp_res.scalar_one_or_none() is not None

                if not is_closing:
                    if risk.daily_profit_lock > 0 and (user.realized_pnl - user.total_charges) >= risk.daily_profit_lock:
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
                        today_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
                        filled_res = await db.execute(
                            select(Order).where(
                                Order.user_id == user.id,
                                Order.status == "FILLED",
                                Order.filled_at >= today_start,
                            )
                        )
                        if len(filled_res.scalars().all()) >= risk.max_trades_per_day:
                            raise ValueError(f"Max trades/day limit ({risk.max_trades_per_day}) reached.")

                open_pos_res = await db.execute(
                    select(Position).where(Position.user_id == user.id, Position.is_open.is_(True))
                )
                current_open_lots = sum(p.lots for p in open_pos_res.scalars().all())
                if not is_closing and current_open_lots + lots > risk.max_open_lots:
                    raise ValueError(f"Max open lots limit ({risk.max_open_lots}) exceeded.")

            limit_px = round_to_tick(price) if is_valid_price(price) else current_ltp
            trig_px = round_to_tick(trigger_price) if is_valid_price(trigger_price) else None
            t_offset = round_to_tick(trail_offset) if is_valid_price(trail_offset) else None

            if order_type == "LIMIT" and not is_valid_price(price):
                raise ValueError("LIMIT order requires a valid limit price")
            if order_type == "SL" and not is_valid_price(trigger_price):
                raise ValueError("SL order requires a valid trigger price")
            if order_type == "TSL":
                if not is_valid_price(trigger_price) or not is_valid_price(trail_offset):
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
                        fill_price = round_to_tick(float(ask))
                    elif side == "SELL" and is_valid_price(bid):
                        fill_price = round_to_tick(float(bid))
                if risk and risk.slippage_pct > 0:
                    mult = 1.0 + (risk.slippage_pct / 100.0) if side == "BUY" else max(0.01, 1.0 - (risk.slippage_pct / 100.0))
                    fill_price = max(0.05, round_to_tick(fill_price * mult))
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
                eff_scale = scale_out_enabled if scale_out_enabled is not None else bool(risk and risk.auto_scale_out)
                await self._execute_fill(
                    db,
                    user,
                    order,
                    fill_price,
                    sl_price=round_to_tick(sl_price) if is_valid_price(sl_price) else None,
                    target_price=round_to_tick(target_price) if is_valid_price(target_price) else None,
                    tsl_offset=round_to_tick(tsl_offset) if is_valid_price(tsl_offset) else None,
                    scale_out_enabled=eff_scale,
                )

            await db.commit()
            await db.refresh(order)
            return order

    async def _has_hedge_for_sell(self, db: AsyncSession, user_id: int, expiry: str) -> bool:
        res = await db.execute(
            select(Position).where(
                Position.user_id == user_id,
                Position.is_open.is_(True),
                Position.side == "BUY",
                Position.expiry == expiry,
            )
        )
        return res.scalar_one_or_none() is not None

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
        scale_out_enabled: bool = False,
    ) -> None:
        """Atomically fill an order, update/create Position, and update User margin/P&L."""
        if order.status != "OPEN":
            return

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

        now = datetime.now(timezone.utc)
        fill_px = round_to_tick(fill_price)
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

        # Case 1: Closing or reducing an opposite-side position
        if existing_pos and existing_pos.side != order.side:
            close_qty = min(existing_pos.qty, order.qty)
            pos_lot_size = symbol_master.get_lot_size(order.symbol)
            close_lots = close_qty // pos_lot_size

            if existing_pos.side == "BUY":
                gross_pnl = (fill_px - existing_pos.avg_price) * close_qty
            else:
                gross_pnl = (existing_pos.avg_price - fill_px) * close_qty

            released_margin = round_currency(
                existing_pos.margin_blocked * (close_qty / existing_pos.qty)
            )
            net_pnl = round_currency(gross_pnl - charges.total)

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
                charges=charges.total,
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
            rem_qty = order.qty - close_qty
            if rem_qty > 0:
                rem_lots = rem_qty // pos_lot_size
                has_hedge = await self._has_hedge_for_sell(db, user.id, order.expiry)
                req_margin = calculate_required_margin(
                    order.side,
                    fill_px,
                    rem_lots,
                    lot_size=pos_lot_size,
                    has_hedge=has_hedge,
                    sell_margin_per_lot=sell_m_lot,
                    hedge_benefit_pct=hedge_pct,
                    buy_multiplier=buy_mult,
                )
                if user.available_margin < req_margin:
                    order.rejection_reason = "Partial close succeeded; insufficient margin for flip"
                    return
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
        pos_lot_size = symbol_master.get_lot_size(order.symbol)
        has_hedge = await self._has_hedge_for_sell(db, user.id, order.expiry)
        req_margin = calculate_required_margin(
            order.side,
            fill_px,
            order.lots,
            lot_size=pos_lot_size,
            has_hedge=has_hedge,
            sell_margin_per_lot=sell_m_lot,
            hedge_benefit_pct=hedge_pct,
            buy_multiplier=buy_mult,
        )
        if user.available_margin < req_margin + charges.total:
            order.status = "REJECTED"
            order.rejection_reason = (
                f"Insufficient margin: required {req_margin + charges.total:.2f}, "
                f"available {user.available_margin:.2f}"
            )
            order.updated_at = now
            return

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
            existing_pos.avg_price = round_to_tick(weighted_avg)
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
            eff_sl = sl_price
            if tsl_offset and eff_sl is None:
                eff_sl = (
                    round_to_tick(max(0.05, fill_px - tsl_offset))
                    if order.side == "BUY"
                    else round_to_tick(fill_px + tsl_offset)
                )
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
                sl_price=eff_sl,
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

    async def on_ticks(self, ticks: dict[str, dict[str, Any]]) -> None:
        """Called on market ticks; coalesces rapid bursts so manual Exit/Order requests never queue behind ticks."""
        if not ticks:
            return

        for sym, t in ticks.items():
            ltp = t.get("ltp")
            if is_valid_price(ltp):
                self._pending_prices[sym] = float(ltp)

        if self._tick_busy or not self._pending_prices:
            return

        self._tick_busy = True
        try:
            while self._pending_prices:
                price_lookup = self._pending_prices
                self._pending_prices = {}
                await self._process_price_batch(price_lookup)
        finally:
            self._tick_busy = False

    async def _process_price_batch(self, price_lookup: dict[str, float]) -> None:
        import time

        async with AsyncSessionLocal() as db:
            open_orders_res = await db.execute(select(Order).where(Order.status == "OPEN"))
            open_orders = list(open_orders_res.scalars().all())

            open_pos_res = await db.execute(select(Position).where(Position.is_open.is_(True)))
            open_positions = list(open_pos_res.scalars().all())

            user_ids = {o.user_id for o in open_orders} | {p.user_id for p in open_positions}
            if not user_ids:
                return

            now_ts = time.monotonic()
            should_persist_mtm = (now_ts - self._last_mtm_persist_ts) >= 1.0
            if should_persist_mtm:
                self._last_mtm_persist_ts = now_ts

            for uid in user_ids:
                u_orders = [o for o in open_orders if o.user_id == uid]
                u_pos_snapshot = [p for p in open_positions if p.user_id == uid]
                has_triggers = bool(u_orders) or any(
                    p.sl_price is not None or p.target_price is not None or p.tsl_offset is not None
                    for p in u_pos_snapshot
                )
                if not has_triggers and not should_persist_mtm:
                    continue

                lock = self.get_user_lock(uid)
                if lock.locked():
                    # Never block manual Exit/Order if user lock is currently held by REST handler
                    continue

                async with lock:
                    user_res = await db.execute(select(User).where(User.id == uid))
                    user = user_res.scalar_one_or_none()
                    if not user:
                        continue

                    # 1. Evaluate OPEN orders (LIMIT / SL / TSL)
                    for order in u_orders:
                        ltp = price_lookup.get(order.symbol)
                        if not is_valid_price(ltp):
                            continue
                        cur = round_to_tick(ltp)

                        if order.order_type == "LIMIT":
                            if (order.side == "BUY" and cur <= order.price) or (
                                order.side == "SELL" and cur >= order.price
                            ):
                                await self._execute_fill(db, user, order, cur)

                        elif order.order_type == "SL" and order.trigger_price is not None:
                            if (order.side == "BUY" and cur >= order.trigger_price) or (
                                order.side == "SELL" and cur <= order.trigger_price
                            ):
                                await self._execute_fill(db, user, order, cur, exit_reason="SL_HIT")

                        elif (
                            order.order_type == "TSL"
                            and order.trigger_price is not None
                            and order.trail_offset is not None
                        ):
                            peak = order.trail_peak_price or cur
                            if order.side == "SELL":
                                if cur > peak:
                                    order.trail_peak_price = cur
                                    order.trigger_price = round_to_tick(max(0.05, cur - order.trail_offset))
                                if cur <= order.trigger_price:
                                    await self._execute_fill(db, user, order, cur, exit_reason="TSL_HIT")
                            else:
                                if cur < peak:
                                    order.trail_peak_price = cur
                                    order.trigger_price = round_to_tick(cur + order.trail_offset)
                                if cur >= order.trigger_price:
                                    await self._execute_fill(db, user, order, cur, exit_reason="TSL_HIT")

                    # 2. Evaluate Open Positions (MTM update + SL/Target/TSL)
                    u_positions_res = await db.execute(
                        select(Position).where(Position.user_id == uid, Position.is_open.is_(True))
                    )
                    u_positions = list(u_positions_res.scalars().all())
                    unrealized_mtm = 0.0

                    for pos in u_positions:
                        ltp = price_lookup.get(pos.symbol)
                        if not is_valid_price(ltp):
                            ltp = pos.last_price
                        else:
                            pos.last_price = round_to_tick(ltp)

                        if pos.tsl_offset and pos.tsl_offset > 0:
                            peak = pos.tsl_peak_price or pos.avg_price
                            if pos.side == "BUY":
                                if pos.last_price > peak:
                                    pos.tsl_peak_price = pos.last_price
                                    new_sl = round_to_tick(max(0.05, pos.last_price - pos.tsl_offset))
                                    if pos.sl_price is None or new_sl > pos.sl_price:
                                        pos.sl_price = new_sl
                            else:
                                if pos.last_price < peak:
                                    pos.tsl_peak_price = pos.last_price
                                    new_sl = round_to_tick(pos.last_price + pos.tsl_offset)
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
                                book_qty = book_lots * symbol_master.get_lot_size(pos.symbol)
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
                                db.add(scale_order)
                                await db.flush()
                                await self._execute_fill(
                                    db, user, scale_order, pos.last_price, exit_reason="AUTO_SCALE_OUT"
                                )
                                pos.scale_out_done = True
                                pos.sl_price = pos.avg_price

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
                            db.add(exit_order)
                            await db.flush()
                            await self._execute_fill(
                                db, user, exit_order, pos.last_price, exit_reason=exit_reason
                            )
                        else:
                            if pos.side == "BUY":
                                unrealized_mtm += (pos.last_price - pos.avg_price) * pos.qty
                            else:
                                unrealized_mtm += (pos.avg_price - pos.last_price) * pos.qty

                    await db.commit()

                    # 3. Check Daily Max Loss kill-switch & Intraday Auto Square-Off
                    triggered = await evaluate_daily_max_loss(db, user, unrealized_mtm, price_lookup)
                    if not triggered:
                        await evaluate_auto_square_off(db, user, price_lookup)


order_engine = OrderEngine()
