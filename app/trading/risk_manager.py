from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import MasterSettings, Order, Position, RiskSettings, TradeHistory, User
from app.market.greeks import is_valid_price, round_currency
from app.market.symbol_master import symbol_master
from app.trading.margin_engine import calculate_charges


IST = timezone(timedelta(hours=5, minutes=30))


def day_start(risk: RiskSettings | None) -> datetime:
    start = datetime.now(IST).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    if risk and risk.reset_at:
        return max(start, risk.reset_at.replace(tzinfo=timezone.utc))
    return start


async def day_realized(db: AsyncSession, user: User, risk: RiskSettings | None) -> float:
    """Today's gross closed P&L less all charges paid today, including entries."""
    start = day_start(risk)
    gross = await db.scalar(select(func.sum(TradeHistory.gross_pnl)).where(
        TradeHistory.user_id == user.id, TradeHistory.exit_time >= start))
    fees = await db.scalar(select(func.sum(Order.charges)).where(
        Order.user_id == user.id, Order.status == "FILLED", Order.filled_at >= start))
    if fees is None and gross is None and user.created_at.replace(tzinfo=timezone.utc) >= start:
        return user.realized_pnl - user.total_charges
    return round_currency((gross or 0) - (fees or 0))


async def exit_all_positions_for_user(
    db: AsyncSession,
    user: User,
    price_lookup: dict[str, float],
    reason: str = "EXIT_ALL",
    sessions: set[str] | None = None,
) -> dict[str, Any]:
    """Atomically cancel all OPEN orders and close all open positions for a user."""
    now = datetime.now(timezone.utc)

    open_orders_res = await db.execute(
        select(Order).where(Order.user_id == user.id, Order.status == "OPEN")
    )
    cancelled_count = 0
    for order in open_orders_res.scalars().all():
        if sessions is not None and symbol_master.session(order.symbol) not in sessions:
            continue
        order.status = "CANCELLED"
        order.rejection_reason = reason
        order.updated_at = now
        cancelled_count += 1

    open_pos_res = await db.execute(
        select(Position).where(Position.user_id == user.id, Position.is_open.is_(True))
    )
    closed_count = 0
    total_net_pnl = 0.0

    master = await db.scalar(select(MasterSettings).where(MasterSettings.user_id == user.id))
    risk = await db.scalar(select(RiskSettings).where(RiskSettings.user_id == user.id))
    for pos in open_pos_res.scalars().all():
        if sessions is not None and symbol_master.session(pos.symbol) not in sessions:
            continue
        raw_ltp = price_lookup.get(pos.symbol)
        exit_price = (
            symbol_master.price(pos.symbol, raw_ltp)
            if is_valid_price(raw_ltp)
            else symbol_master.price(pos.symbol, pos.last_price)
        )
        exit_side = "SELL" if pos.side == "BUY" else "BUY"
        charges = calculate_charges(exit_side, exit_price, pos.qty, master.brokerage_per_order if master else None)

        if pos.side == "BUY":
            gross_pnl = (exit_price - pos.avg_price) * pos.qty
        else:
            gross_pnl = (pos.avg_price - exit_price) * pos.qty

        trade_fees = round_currency(pos.entry_fees + charges.total)
        net_pnl = round_currency(gross_pnl - trade_fees)
        if net_pnl < 0 and risk:
            risk.last_loss_at = now
        pos.entry_fees = 0.0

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
            charges=trade_fees,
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

    net_day_pnl = await day_realized(db, user, risk) + unrealized_mtm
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

    risk_res = await db.execute(select(RiskSettings).where(RiskSettings.user_id == user.id))
    risk = risk_res.scalar_one_or_none()
    now = datetime.now(IST)
    if not risk or now.weekday() >= 5:
        return False
    due = set()
    times = {"equity": risk.auto_square_off_time, "currency": risk.currency_close,
             "commodity": risk.commodity_close}
    for session, cutoff in times.items():
        try:
            hour, minute = map(int, cutoff.split(":"))
        except (ValueError, AttributeError):
            continue
        if 0 <= now.hour * 60 + now.minute - hour * 60 - minute < 45:
            due.add(session)
    if not due:
        return False
    result = await exit_all_positions_for_user(db, user, price_lookup, reason="AUTO_SQUARE_OFF_MIS", sessions=due)
    return bool(result["closed_positions"] or result["cancelled_orders"])
