from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Order, Position, RiskSettings, TradeHistory, User
from app.market.greeks import is_valid_price, round_currency, round_to_tick
from app.trading.margin_engine import calculate_charges


async def exit_all_positions_for_user(
    db: AsyncSession,
    user: User,
    price_lookup: dict[str, float],
    reason: str = "EXIT_ALL",
) -> dict[str, Any]:
    """Atomically cancel all OPEN orders and close all open positions for a user."""
    now = datetime.now(timezone.utc)

    open_orders_res = await db.execute(
        select(Order).where(Order.user_id == user.id, Order.status == "OPEN")
    )
    cancelled_count = 0
    for order in open_orders_res.scalars().all():
        order.status = "CANCELLED"
        order.rejection_reason = reason
        order.updated_at = now
        cancelled_count += 1

    open_pos_res = await db.execute(
        select(Position).where(Position.user_id == user.id, Position.is_open.is_(True))
    )
    closed_count = 0
    total_net_pnl = 0.0

    for pos in open_pos_res.scalars().all():
        raw_ltp = price_lookup.get(pos.symbol)
        exit_price = (
            round_to_tick(raw_ltp)
            if is_valid_price(raw_ltp)
            else round_to_tick(pos.last_price)
        )
        exit_side = "SELL" if pos.side == "BUY" else "BUY"
        charges = calculate_charges(exit_side, exit_price, pos.qty)

        if pos.side == "BUY":
            gross_pnl = (exit_price - pos.avg_price) * pos.qty
        else:
            gross_pnl = (pos.avg_price - exit_price) * pos.qty

        net_pnl = round_currency(gross_pnl - charges.total)

        exit_order = Order(
            user_id=user.id,
            symbol=pos.symbol,
            strike=pos.strike,
            option_type=pos.option_type,
            expiry=pos.expiry,
            side=exit_side,
            order_type="MARKET",
            qty=pos.qty,
            lots=pos.lots,
            price=exit_price,
            filled_price=exit_price,
            status="FILLED",
            charges=charges.total,
            parent_position_id=pos.id,
            filled_at=now,
        )
        db.add(exit_order)
        await db.flush()

        trade = TradeHistory(
            user_id=user.id,
            position_id=pos.id,
            order_id=exit_order.id,
            symbol=pos.symbol,
            strike=pos.strike,
            option_type=pos.option_type,
            expiry=pos.expiry,
            side=pos.side,
            qty=pos.qty,
            entry_price=pos.avg_price,
            exit_price=exit_price,
            gross_pnl=round_currency(gross_pnl),
            charges=charges.total,
            net_pnl=net_pnl,
            entry_time=pos.created_at,
            exit_time=now,
            exit_reason=reason,
        )
        db.add(trade)

        user.blocked_margin = max(0.0, round_currency(user.blocked_margin - pos.margin_blocked))
        user.realized_pnl = round_currency(user.realized_pnl + gross_pnl)
        user.total_charges = round_currency(user.total_charges + charges.total)
        user.available_margin = round_currency(
            user.virtual_capital + user.realized_pnl - user.total_charges - user.blocked_margin
        )

        pos.last_price = exit_price
        pos.realized_pnl = round_currency(pos.realized_pnl + gross_pnl)
        pos.margin_blocked = 0.0
        pos.is_open = False
        pos.closed_at = now
        pos.updated_at = now

        total_net_pnl = round_currency(total_net_pnl + net_pnl)
        closed_count += 1

    await db.commit()
    return {
        "cancelled_orders": cancelled_count,
        "closed_positions": closed_count,
        "net_pnl": total_net_pnl,
    }


async def evaluate_daily_max_loss(
    db: AsyncSession,
    user: User,
    unrealized_mtm: float,
    price_lookup: dict[str, float],
) -> bool:
    """Returns True if kill switch was triggered on this evaluation."""
    risk_res = await db.execute(
        select(RiskSettings).where(RiskSettings.user_id == user.id)
    )
    risk = risk_res.scalar_one_or_none()
    if not risk or risk.kill_switch_triggered or not risk.auto_exit_on_max_loss:
        return False

    net_day_pnl = (user.realized_pnl - user.total_charges) + unrealized_mtm
    if net_day_pnl <= -abs(risk.daily_max_loss):
        risk.kill_switch_triggered = True
        await exit_all_positions_for_user(db, user, price_lookup, reason="MAX_LOSS_KILL_SWITCH")
        return True
    return False


async def evaluate_auto_square_off(
    db: AsyncSession,
    user: User,
    price_lookup: dict[str, float],
) -> bool:
    """Auto square-off all open positions & pending orders at configured IST time (default 15:15)."""
    from zoneinfo import ZoneInfo

    risk_res = await db.execute(select(RiskSettings).where(RiskSettings.user_id == user.id))
    risk = risk_res.scalar_one_or_none()
    if not risk or not risk.auto_square_off_time:
        return False

    try:
        hh, mm = [int(x) for x in risk.auto_square_off_time.split(":")]
    except Exception:
        return False

    now_ist = datetime.now(ZoneInfo("Asia/Kolkata"))
    # Only trigger during weekday market close window (15:15 - 15:30 IST)
    if now_ist.weekday() >= 5:
        return False
    if (now_ist.hour, now_ist.minute) >= (hh, mm) and now_ist.hour < 16:
        open_pos_res = await db.execute(
            select(Position).where(Position.user_id == user.id, Position.is_open.is_(True))
        )
        if open_pos_res.scalar_one_or_none() is not None:
            await exit_all_positions_for_user(db, user, price_lookup, reason="AUTO_SQUARE_OFF_MIS")
            return True
    return False
