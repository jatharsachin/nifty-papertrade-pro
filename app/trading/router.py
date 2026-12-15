import csv
import io
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.trading.books import stable_feed, trading_account
from app.trading.reports import router as reports_router
from app.market.symbol_master import symbol_master
from app.config import get_settings
from app.db.database import get_db
from app.db.models import MasterSettings, Order, Position, RiskSettings, TradeHistory, User
from app.market.greeks import format_nifty_option_symbol, is_valid_price, round_currency
from app.market.sessions import active_market
from app.trading.risk_manager import day_realized, day_start, exit_all_positions_for_user

settings = get_settings()
router = APIRouter(prefix="/api/trading", tags=["trading"], dependencies=[Depends(stable_feed)])
router.include_router(reports_router)


class PlaceOrderRequest(BaseModel):
    strike: float = Field(default=0, ge=0)
    option_type: str = Field(pattern=r"^(CE|PE|FUT|EQ)$")
    expiry: str = ""
    side: str = Field(pattern=r"^(BUY|SELL)$")
    order_type: str = Field(default="MARKET", pattern=r"^(MARKET|LIMIT|SL|SL-LIMIT|TSL)$")
    lots: int = Field(ge=1, le=1000000)
    price: Optional[float] = None
    trigger_price: Optional[float] = None
    trail_offset: Optional[float] = None
    sl_price: Optional[float] = None
    target_price: Optional[float] = None
    tsl_offset: Optional[float] = None
    symbol: Optional[str] = None


class ModifySLTargetRequest(BaseModel):
    sl_price: Optional[float] = None
    target_price: Optional[float] = None
    tsl_offset: Optional[float] = None


class PartialExitRequest(BaseModel):
    lots: Optional[int] = Field(default=None, ge=1)


class RiskUpdateRequest(BaseModel):
    daily_max_loss: float = Field(ge=500.0)
    auto_exit_on_max_loss: bool = True
    max_open_lots: int = Field(ge=1, le=500)
    reset_kill_switch: bool = False
    use_bid_ask_fill: bool = False
    slippage_pct: float = Field(default=0.0, ge=0.0, le=2.0)
    auto_scale_out: bool = False
    auto_square_off_time: str = Field(default="15:15", pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    commodity_close: str = Field(default="23:15", pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    currency_close: str = Field(default="16:45", pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    daily_profit_lock: float = Field(default=0.0, ge=0.0)
    max_trades_per_day: int = Field(default=50, ge=1, le=500)
    cooldown_minutes: int = Field(default=0, ge=0, le=120)


class BasketLegRequest(BaseModel):
    strike: float = Field(default=0, ge=0)
    option_type: str = Field(pattern=r"^(CE|PE|FUT|EQ)$")
    expiry: str = ""
    side: str = Field(pattern=r"^(BUY|SELL)$")
    lots: int = Field(ge=1, le=1000000)
    symbol: Optional[str] = None


class BasketOrderRequest(BaseModel):
    legs: list[BasketLegRequest] = Field(min_length=1, max_length=6)


class OcoOrderRequest(BaseModel):
    strike: float = Field(default=0, ge=0)
    option_type: str = Field(pattern=r"^(CE|PE|FUT|EQ)$")
    expiry: str = ""
    side: str = Field(pattern=r"^(BUY|SELL)$")
    lots: int = Field(ge=1, le=1000000)
    sl_trigger_price: float = Field(gt=0)
    target_limit_price: float = Field(gt=0)
    symbol: Optional[str] = None


def _symbol(leg, market_manager):
    if leg.option_type != "EQ" and leg.lots > 200:
        raise HTTPException(400, "Maximum 200 lots per order")
    if not leg.symbol and leg.option_type in ("EQ", "FUT"):
        raise HTTPException(400, "Select an exact contract")
    try:
        sym = leg.symbol or format_nifty_option_symbol(leg.expiry, int(leg.strike), leg.option_type)
    except ValueError as exc:
        raise HTTPException(400, "Choose a listed contract and expiry") from exc
    item = symbol_master.contracts.get(sym)
    if market_manager.mode == "replay":
        if not any(row[typ]["symbol"] == sym and leg.option_type == typ and row["strike"] == leg.strike
                   for row in market_manager.latest_snapshot.get("chain", []) for typ in ("CE", "PE")):
            raise HTTPException(400, "Select a simulated contract")
        leg.expiry = market_manager.latest_snapshot["expiry"]
    elif not item or item.option_type != leg.option_type or item.strike != leg.strike:
        raise HTTPException(400, "Contract not found or mismatched. Refresh Markets.")
    else:
        leg.expiry = item.expiry
    return sym


def _serialize_order(o: Order, reason=None) -> dict:
    return {
        "id": o.id,
        "symbol": o.symbol,
        "strike": o.strike,
        "option_type": o.option_type,
        "expiry": o.expiry,
        "side": o.side,
        "order_type": "SL-LIMIT" if o.order_type == "SL-LIMIT-ON" else o.order_type,
        "triggered": o.order_type == "SL-LIMIT-ON",
        "qty": o.qty,
        "lots": o.lots,
        "price": o.price,
        "trigger_price": o.trigger_price,
        "trail_offset": o.trail_offset,
        "filled_price": o.filled_price,
        "status": o.status,
        "rejection_reason": o.rejection_reason,
        "exit_reason": reason if reason != "MANUAL" else None,
        "margin_blocked": o.margin_blocked,
        "charges": o.charges,
        "created_at": o.created_at.isoformat() if o.created_at else None,
        "filled_at": o.filled_at.isoformat() if o.filled_at else None,
    }


def _serialize_position(p: Position, live_ltp: Optional[float]) -> dict:
    ltp = symbol_master.price(p.symbol, live_ltp) if is_valid_price(live_ltp) else p.last_price
    if p.side == "BUY":
        unrealized = (ltp - p.avg_price) * p.qty
    else:
        unrealized = (p.avg_price - ltp) * p.qty
    return {
        "id": p.id,
        "symbol": p.symbol,
        "tick_size": symbol_master.get_tick_size(p.symbol),
        "strike": p.strike,
        "option_type": p.option_type,
        "expiry": p.expiry,
        "side": p.side,
        "qty": p.qty,
        "lots": p.lots,
        "avg_price": p.avg_price,
        "ltp": ltp,
        "unrealized_pnl": round_currency(unrealized),
        "realized_pnl": p.realized_pnl,
        "margin_blocked": p.margin_blocked,
        "sl_price": p.sl_price,
        "target_price": p.target_price,
        "tsl_offset": p.tsl_offset,
        "is_open": p.is_open,
        "created_at": p.created_at.isoformat() if p.created_at else None,
    }


@router.post("/orders")
async def place_order(
    body: PlaceOrderRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(trading_account), market_manager=Depends(active_market),
):
    sym = _symbol(body, market_manager)
    tick = market_manager.latest_ticks.get(sym) or {}
    ltp = market_manager.entry_price(sym)
    if not is_valid_price(ltp):
        raise HTTPException(
            status_code=400,
            detail=f"Live market price unavailable for {sym}. Ensure feed is active.",
        )
    try:
        order = await market_manager.engine.place_order(
            db,
            current_user,
            strike=body.strike,
            option_type=body.option_type,
            expiry=body.expiry,
            side=body.side,
            order_type=body.order_type,
            lots=body.lots,
            ltp=ltp,
            price=body.price,
            trigger_price=body.trigger_price,
            trail_offset=body.trail_offset,
            sl_price=body.sl_price,
            target_price=body.target_price,
            tsl_offset=body.tsl_offset,
            symbol=sym,
            bid=tick.get("bid"),
            ask=tick.get("ask"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return _serialize_order(order)


@router.post("/orders/cancel-all")
async def cancel_all_open_orders(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(trading_account), market_manager=Depends(active_market),
):
    lock = market_manager.engine.get_user_lock(current_user.id)
    async with lock:
        res = await db.execute(
            select(Order).where(Order.user_id == current_user.id, Order.status == "OPEN")
        )
        cancelled = 0
        now = datetime.now(timezone.utc)
        for o in res.scalars().all():
            o.status = "CANCELLED"
            o.rejection_reason = "USER_CANCEL_ALL"
            o.updated_at = now
            cancelled += 1
        await db.commit()
        return {"cancelled_orders": cancelled}


@router.post("/orders/oco")
async def place_oco_orders(
    body: OcoOrderRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(trading_account), market_manager=Depends(active_market),
):
    import uuid

    sym = _symbol(body, market_manager)
    ltp = market_manager.entry_price(sym)
    if not is_valid_price(ltp):
        raise HTTPException(status_code=400, detail=f"Live market price unavailable for {sym}")

    group_id = f"OCO-{uuid.uuid4().hex[:10]}"
    leg = dict(strike=body.strike, option_type=body.option_type, expiry=body.expiry,
               side=body.side, lots=body.lots, ltp=ltp, symbol=sym, oco_group_id=group_id)
    try:
        sl_order, tgt_order = await market_manager.engine.place_group(db, current_user, [
            dict(leg, order_type="SL", trigger_price=body.sl_trigger_price),
            dict(leg, order_type="LIMIT", price=body.target_limit_price),
        ], expected="OPEN")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"oco_group_id": group_id, "orders": [_serialize_order(sl_order), _serialize_order(tgt_order)]}


@router.post("/basket/preview")
async def preview_basket(
    body: BasketOrderRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(trading_account), market_manager=Depends(active_market),
):
    from app.trading.margin_engine import calculate_charges, calculate_required_margin

    master = await db.scalar(select(MasterSettings).where(MasterSettings.user_id == current_user.id))
    longs = list(await db.scalars(select(Position).where(
        Position.user_id == current_user.id, Position.is_open.is_(True), Position.side == "BUY")))
    for leg in body.legs:
        leg.symbol = _symbol(leg, market_manager)
        if leg.side == "BUY":
            longs.append(leg)
    hedge_applied = False
    total_margin = 0.0
    total_charges = 0.0
    legs_out = []
    for leg in body.legs:
        sym = _symbol(leg, market_manager)
        ltp = market_manager.entry_price(sym)
        if not is_valid_price(ltp):
            raise HTTPException(status_code=400, detail=f"Price unavailable for {sym}")
        ls = settings.NIFTY_LOT_SIZE if market_manager.mode == "replay" else symbol_master.get_lot_size(sym)
        hedged = leg.side == "SELL" and leg.option_type in ("CE", "PE") and any(
            other.symbol != sym and other.option_type == leg.option_type and other.expiry == leg.expiry
            and symbol_master.group(other.symbol) == symbol_master.group(sym) for other in longs)
        hedge_applied |= hedged
        m = calculate_required_margin(
            leg.side, ltp, leg.lots, lot_size=ls, instrument=leg.option_type, has_hedge=hedged,
            sell_margin_per_lot=master.option_sell_margin_per_lot if master else None,
            hedge_benefit_pct=master.hedge_margin_benefit_pct if master else None,
            buy_multiplier=master.buy_margin_multiplier if master else 1.0,
        )
        c = calculate_charges(leg.side, ltp, leg.lots * ls, master.brokerage_per_order if master else None).total
        total_margin += m
        total_charges += c
        legs_out.append({"symbol": sym, "ltp": ltp, "margin": m, "charges": c, "units": ls,
                         "group": symbol_master.group(sym), "expiry": leg.expiry})
    return {
        "total_margin": round_currency(total_margin),
        "total_charges": round_currency(total_charges),
        "hedge_applied": hedge_applied,
        "legs": legs_out,
    }


@router.post("/basket")
async def execute_basket(
    body: BasketOrderRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(trading_account), market_manager=Depends(active_market),
):
    # Execute BUY legs first so SELL legs receive hedge margin benefit automatically
    ordered_legs = sorted(body.legs, key=lambda l: 0 if l.side.upper() == "BUY" else 1)
    legs = []
    for leg in ordered_legs:
        sym = _symbol(leg, market_manager)
        tick = market_manager.latest_ticks.get(sym) or {}
        ltp = market_manager.entry_price(sym)
        if not is_valid_price(ltp):
            raise HTTPException(status_code=400, detail=f"Price unavailable for {sym}")
        legs.append(dict(leg.model_dump(), symbol=sym, order_type="MARKET", ltp=ltp,
                         bid=tick.get("bid"), ask=tick.get("ask")))
    try:
        orders = await market_manager.engine.place_group(db, current_user, legs, expected="FILLED")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"executed_count": len(orders), "orders": [_serialize_order(o) for o in orders]}


@router.delete("/orders/{order_id}")
async def cancel_order(
    order_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(trading_account), market_manager=Depends(active_market),
):
    lock = market_manager.engine.get_user_lock(current_user.id)
    async with lock:
        res = await db.execute(
            select(Order).where(Order.id == order_id, Order.user_id == current_user.id)
        )
        order = res.scalar_one_or_none()
        if not order:
            raise HTTPException(status_code=404, detail="Order not found")
        if order.status != "OPEN":
            raise HTTPException(status_code=400, detail=f"Cannot cancel order in {order.status} state")
        order.status = "CANCELLED"
        order.updated_at = datetime.now(timezone.utc)
        await db.commit()
        return _serialize_order(order)


@router.get("/orders")
async def list_orders(
    status: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(trading_account), market_manager=Depends(active_market),
):
    stmt = select(Order).where(Order.user_id == current_user.id)
    if status:
        stmt = stmt.where(Order.status == status.upper())
    stmt = stmt.order_by(desc(Order.created_at), desc(Order.id)).limit(limit)
    res = await db.execute(stmt)
    orders = res.scalars().all()
    reasons = dict((await db.execute(select(TradeHistory.order_id, TradeHistory.exit_reason).where(
        TradeHistory.user_id == current_user.id, TradeHistory.order_id.in_([o.id for o in orders])))).all())
    return [_serialize_order(o, reasons.get(o.id)) for o in orders]


@router.get("/positions")
async def list_positions(
    include_closed: bool = Query(default=False),
    with_today: bool = False,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(trading_account), market_manager=Depends(active_market),
):
    stmt = select(Position).where(Position.user_id == current_user.id)
    if not include_closed:
        stmt = stmt.where(Position.is_open.is_(True))
    stmt = stmt.order_by(desc(Position.created_at))
    res = await db.execute(stmt)
    items = []
    for p in res.scalars().all():
        live_ltp = market_manager.get_ltp(p.symbol)
        items.append(_serialize_position(p, live_ltp))
    if with_today:
        return {"positions": items, "exits": await today_exits(db, current_user.id)}
    return items


async def today_exits(db: AsyncSession, user_id: int):
    """Group today's fills by position, keeping re-entries separate."""
    start = day_start(None)
    t = TradeHistory
    last = func.max(t.exit_time)
    rows = await db.execute(
        select(t.position_id, t.symbol, t.side, Position.is_open, last,
               func.sum(t.qty), func.sum(t.qty * t.entry_price), func.sum(t.qty * t.exit_price),
               func.sum(t.charges), func.sum(t.net_pnl))
        .join(Position, Position.id == t.position_id)
        .where(t.user_id == user_id, Position.user_id == user_id,
               t.exit_time >= start, t.exit_time < start + timedelta(days=1))
        .group_by(t.position_id, t.symbol, t.side, Position.is_open)
        .order_by(last.desc(), t.position_id.desc())
    )
    return [
        {"position_id": pid, "symbol": symbol, "side": side, "partial": is_open,
         "qty": qty, "entry_price": entry / qty, "exit_price": exit_value / qty,
         "charges": round(fees, 2), "net_pnl": round(net, 2),
         "exit_time": (stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)).isoformat()}
        for pid, symbol, side, is_open, stamp, qty, entry, exit_value, fees, net in rows if qty
    ]


@router.patch("/positions/{position_id}/sl-target")
async def modify_position_sl_target(
    position_id: int,
    body: ModifySLTargetRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(trading_account), market_manager=Depends(active_market),
):
    lock = market_manager.engine.get_user_lock(current_user.id)
    async with lock:
        res = await db.execute(
            select(Position).where(
                Position.id == position_id,
                Position.user_id == current_user.id,
                Position.is_open.is_(True),
            )
        )
        pos = res.scalar_one_or_none()
        if not pos:
            raise HTTPException(status_code=404, detail="Open position not found")
        for field, value in body.model_dump(exclude_unset=True).items():
            setattr(pos, field, symbol_master.price(pos.symbol, value) if is_valid_price(value) else None)
        if "tsl_offset" in body.model_fields_set:
            pos.tsl_peak_price = None
            if pos.tsl_offset:
                peak = market_manager.get_ltp(pos.symbol) or pos.last_price
                pos.tsl_peak_price = peak
                if pos.sl_price is None:
                    stop = peak - pos.tsl_offset if pos.side == "BUY" else peak + pos.tsl_offset
                    pos.sl_price = max(symbol_master.get_tick_size(pos.symbol), symbol_master.price(pos.symbol, stop))
        pos.updated_at = datetime.now(timezone.utc)
        await db.commit()
        return _serialize_position(pos, market_manager.get_ltp(pos.symbol))


@router.post("/positions/{position_id}/exit")
async def exit_position(
    position_id: int,
    body: PartialExitRequest = PartialExitRequest(),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(trading_account), market_manager=Depends(active_market),
):
    async with market_manager.engine.get_user_lock(current_user.id):
        await db.refresh(current_user)
        res = await db.execute(
            select(Position).where(
                Position.id == position_id,
                Position.user_id == current_user.id,
                Position.is_open.is_(True),
            )
        )
        pos = res.scalar_one_or_none()
        if not pos:
            raise HTTPException(status_code=404, detail="Open position not found")

        exit_lots = body.lots if body.lots is not None else pos.lots
        if exit_lots > pos.lots:
            raise HTTPException(status_code=400, detail=f"Cannot exit {exit_lots} lots; only {pos.lots} open")

        ltp = market_manager.get_ltp(pos.symbol) or pos.last_price
        exit_side = "SELL" if pos.side == "BUY" else "BUY"
        order = await market_manager.engine.place_locked(
            db,
            current_user,
            strike=pos.strike,
            option_type=pos.option_type,
            expiry=pos.expiry,
            side=exit_side,
            order_type="MARKET",
            lots=exit_lots,
            exit_units=pos.qty // pos.lots,
            ltp=ltp,
            symbol=pos.symbol,
            bid=market_manager.latest_ticks.get(pos.symbol, {}).get("bid"),
            ask=market_manager.latest_ticks.get(pos.symbol, {}).get("ask"),
        )
        await db.commit()
    return _serialize_order(order)


@router.post("/exit-all")
async def exit_all(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(trading_account), market_manager=Depends(active_market),
):
    lock = market_manager.engine.get_user_lock(current_user.id)
    async with lock:
        await db.refresh(current_user)
        price_lookup = {
            sym: float(t["ltp"])
            for sym, t in market_manager.latest_ticks.items()
            if is_valid_price(t.get("ltp"))
        }
        result = await exit_all_positions_for_user(db, current_user, price_lookup, reason="EXIT_ALL")
        return result


@router.get("/portfolio")
async def get_portfolio(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(trading_account), market_manager=Depends(active_market),
):
    pos_res = await db.execute(
        select(Position).where(Position.user_id == current_user.id, Position.is_open.is_(True))
    )
    open_positions = list(pos_res.scalars().all())
    unrealized_mtm = 0.0
    for p in open_positions:
        ltp = market_manager.get_ltp(p.symbol) or p.last_price
        if p.side == "BUY":
            unrealized_mtm += (ltp - p.avg_price) * p.qty
        else:
            unrealized_mtm += (p.avg_price - ltp) * p.qty

    risk_res = await db.execute(
        select(RiskSettings).where(RiskSettings.user_id == current_user.id)
    )
    risk = risk_res.scalar_one_or_none()

    master = await db.scalar(select(MasterSettings).where(MasterSettings.user_id == current_user.id))
    net_realized = current_user.realized_pnl - current_user.total_charges
    total_mtm = net_realized + unrealized_mtm

    return {
        "virtual_capital": round_currency(current_user.virtual_capital),
        "available_margin": round_currency(current_user.available_margin),
        "blocked_margin": round_currency(current_user.blocked_margin),
        "realized_pnl": round_currency(current_user.realized_pnl),
        "total_charges": round_currency(current_user.total_charges),
        "unrealized_mtm": round_currency(unrealized_mtm),
        "net_day_pnl": round_currency(await day_realized(db, current_user, risk) + unrealized_mtm),
        "equity": round_currency(current_user.virtual_capital + total_mtm),
        "open_positions_count": len(open_positions),
        "lot_size": market_manager.latest_snapshot.get("lot_size", settings.NIFTY_LOT_SIZE),
        "margin_config": {
            "futures_fraction": settings.FUTURES_MARGIN_FRACTION,
            "buy_multiplier": master.buy_margin_multiplier if master else 1.0,
            "sell_per_lot": master.option_sell_margin_per_lot if master else settings.OPTION_SELL_MARGIN_PER_LOT,
        },
        "risk": {
            "daily_max_loss": risk.daily_max_loss if risk else settings.DEFAULT_DAILY_MAX_LOSS,
            "auto_exit_on_max_loss": risk.auto_exit_on_max_loss if risk else True,
            "kill_switch_triggered": risk.kill_switch_triggered if risk else False,
            "max_open_lots": risk.max_open_lots if risk else 50,
            "use_bid_ask_fill": risk.use_bid_ask_fill if risk else False,
            "slippage_pct": risk.slippage_pct if risk else 0.0,
            "auto_scale_out": risk.auto_scale_out if risk else False,
            "auto_square_off_time": risk.auto_square_off_time if risk else "15:15",
            "commodity_close": risk.commodity_close if risk else "23:15",
            "currency_close": risk.currency_close if risk else "16:45",
            "daily_profit_lock": risk.daily_profit_lock if risk else 0.0,
            "max_trades_per_day": risk.max_trades_per_day if risk else 50,
            "cooldown_minutes": risk.cooldown_minutes if risk else 0,
        },
    }


@router.put("/risk")
async def update_risk(
    body: RiskUpdateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(trading_account), market_manager=Depends(active_market),
):
    res = await db.execute(
        select(RiskSettings).where(RiskSettings.user_id == current_user.id)
    )
    risk = res.scalar_one_or_none()
    if not risk:
        risk = RiskSettings(user_id=current_user.id)
        db.add(risk)
    risk.daily_max_loss = body.daily_max_loss
    risk.auto_exit_on_max_loss = body.auto_exit_on_max_loss
    risk.max_open_lots = body.max_open_lots
    risk.use_bid_ask_fill = body.use_bid_ask_fill
    risk.slippage_pct = body.slippage_pct
    risk.auto_scale_out = body.auto_scale_out
    risk.auto_square_off_time = body.auto_square_off_time
    risk.commodity_close = body.commodity_close
    risk.currency_close = body.currency_close
    risk.daily_profit_lock = body.daily_profit_lock
    risk.max_trades_per_day = body.max_trades_per_day
    risk.cooldown_minutes = body.cooldown_minutes
    if body.reset_kill_switch:
        risk.kill_switch_triggered = False
        risk.last_loss_at = None
    await db.commit()
    return {
        "daily_max_loss": risk.daily_max_loss,
        "auto_exit_on_max_loss": risk.auto_exit_on_max_loss,
        "kill_switch_triggered": risk.kill_switch_triggered,
        "max_open_lots": risk.max_open_lots,
        "use_bid_ask_fill": risk.use_bid_ask_fill,
        "slippage_pct": risk.slippage_pct,
        "auto_scale_out": risk.auto_scale_out,
        "auto_square_off_time": risk.auto_square_off_time,
        "commodity_close": risk.commodity_close,
        "currency_close": risk.currency_close,
        "daily_profit_lock": risk.daily_profit_lock,
        "max_trades_per_day": risk.max_trades_per_day,
        "cooldown_minutes": risk.cooldown_minutes,
    }


class ResetAccountRequest(BaseModel):
    confirm_text: str = Field(default="")
    pin: Optional[str] = None


class MasterSettingsUpdateRequest(BaseModel):
    custom_virtual_capital: float = Field(ge=10000.0, le=100_000_000.0)
    option_sell_margin_per_lot: float = Field(ge=10000.0, le=2_000_000.0)
    hedge_margin_benefit_pct: float = Field(ge=0.0, le=90.0)
    buy_margin_multiplier: float = Field(ge=0.1, le=5.0)
    brokerage_per_order: float = Field(ge=0.0, le=500.0)
    reset_pin: Optional[str] = Field(default=None, max_length=32)


@router.get("/masters")
async def get_masters(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(trading_account), market_manager=Depends(active_market),
):
    res = await db.execute(select(MasterSettings).where(MasterSettings.user_id == current_user.id))
    m = res.scalar_one_or_none()
    return {
        "custom_virtual_capital": m.custom_virtual_capital if m else current_user.virtual_capital,
        "option_sell_margin_per_lot": m.option_sell_margin_per_lot if m else settings.OPTION_SELL_MARGIN_PER_LOT,
        "hedge_margin_benefit_pct": m.hedge_margin_benefit_pct if m else round(settings.HEDGE_MARGIN_BENEFIT_PCT * 100.0, 1),
        "buy_margin_multiplier": m.buy_margin_multiplier if m else 1.0,
        "brokerage_per_order": m.brokerage_per_order if m else settings.BROKERAGE_PER_ORDER,
        "has_reset_pin": bool(m and m.reset_pin),
        "db_engine": "PostgreSQL (asyncpg)" if settings.DATABASE_URL.startswith("postgresql") else "SQLite 3 (WAL Mode)",
    }


@router.put("/masters")
async def update_masters(
    body: MasterSettingsUpdateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(trading_account), market_manager=Depends(active_market),
):
    res = await db.execute(select(MasterSettings).where(MasterSettings.user_id == current_user.id))
    m = res.scalar_one_or_none()
    if not m:
        m = MasterSettings(user_id=current_user.id)
        db.add(m)
    m.custom_virtual_capital = body.custom_virtual_capital
    m.option_sell_margin_per_lot = body.option_sell_margin_per_lot
    m.hedge_margin_benefit_pct = body.hedge_margin_benefit_pct
    m.buy_margin_multiplier = body.buy_margin_multiplier
    m.brokerage_per_order = body.brokerage_per_order
    if body.reset_pin is not None:
        m.reset_pin = body.reset_pin.strip() or None

    # Update user's virtual capital if no positions are open and capital changed
    delta_cap = body.custom_virtual_capital - current_user.virtual_capital
    if delta_cap != 0:
        current_user.virtual_capital = round_currency(body.custom_virtual_capital)
        current_user.available_margin = round_currency(
            current_user.virtual_capital + current_user.realized_pnl - current_user.total_charges - current_user.blocked_margin
        )
    await db.commit()
    return {
        "custom_virtual_capital": m.custom_virtual_capital,
        "option_sell_margin_per_lot": m.option_sell_margin_per_lot,
        "hedge_margin_benefit_pct": m.hedge_margin_benefit_pct,
        "buy_margin_multiplier": m.buy_margin_multiplier,
        "brokerage_per_order": m.brokerage_per_order,
        "has_reset_pin": bool(m.reset_pin),
    }


@router.post("/reset-account")
async def reset_account(
    body: ResetAccountRequest = ResetAccountRequest(),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(trading_account), market_manager=Depends(active_market),
):
    m_res = await db.execute(select(MasterSettings).where(MasterSettings.user_id == current_user.id))
    m = m_res.scalar_one_or_none()
    if m and m.reset_pin:
        if (body.pin or "").strip() != m.reset_pin:
            raise HTTPException(status_code=403, detail="Invalid Reset PIN. Enter your configured Reset PIN.")
    elif body.confirm_text.strip().upper() != "RESET":
        raise HTTPException(status_code=400, detail="Direct reset blocked. Type RESET to confirm account reset.")

    target_cap = m.custom_virtual_capital if m else current_user.virtual_capital
    lock = market_manager.engine.get_user_lock(current_user.id)
    async with lock:
        await db.refresh(current_user)
        price_lookup = {
            sym: float(t["ltp"])
            for sym, t in market_manager.latest_ticks.items()
            if is_valid_price(t.get("ltp"))
        }
        await exit_all_positions_for_user(db, current_user, price_lookup, reason="ACCOUNT_RESET")
        current_user.virtual_capital = target_cap
        current_user.available_margin = target_cap
        current_user.blocked_margin = 0.0
        current_user.realized_pnl = 0.0
        current_user.total_charges = 0.0
        risk_res = await db.execute(
            select(RiskSettings).where(RiskSettings.user_id == current_user.id)
        )
        risk = risk_res.scalar_one_or_none()
        if risk:
            risk.reset_at = datetime.now(timezone.utc)
            risk.kill_switch_triggered = False
            risk.last_loss_at = None
        await db.commit()
        return {"status": "reset", "virtual_capital": current_user.virtual_capital}


@router.get("/journal")
async def get_journal(
    limit: int = Query(default=200, ge=1, le=1000),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(trading_account), market_manager=Depends(active_market),
):
    res = await db.execute(
        select(TradeHistory)
        .where(TradeHistory.user_id == current_user.id)
        .order_by(desc(TradeHistory.exit_time))
        .limit(limit)
    )
    trades = list(res.scalars().all())
    total_trades = len(trades)
    wins = [t for t in trades if t.net_pnl > 0]
    losses = [t for t in trades if t.net_pnl <= 0]
    gross_profit = sum(t.net_pnl for t in wins)
    gross_loss = abs(sum(t.net_pnl for t in losses))
    win_rate = round((len(wins) / total_trades) * 100.0, 2) if total_trades > 0 else 0.0
    profit_factor = round(gross_profit / gross_loss, 2) if gross_loss > 0 else (None if gross_profit > 0 else 0.0)

    return {
        "summary": {
            "total_trades": total_trades,
            "wins": len(wins),
            "losses": len(losses),
            "win_rate": win_rate,
            "profit_factor": profit_factor,
            "total_net_pnl": round_currency(sum(t.net_pnl for t in trades)),
            "total_charges": round_currency(sum(t.charges for t in trades)),
        },
        "trades": [
            {
                "id": t.id,
                "symbol": t.symbol,
                "strike": t.strike,
                "option_type": t.option_type,
                "expiry": t.expiry,
                "side": t.side,
                "qty": t.qty,
                "entry_price": t.entry_price,
                "exit_price": t.exit_price,
                "gross_pnl": t.gross_pnl,
                "charges": t.charges,
                "net_pnl": t.net_pnl,
                "exit_reason": t.exit_reason,
                "entry_time": t.entry_time.isoformat() if t.entry_time else None,
                "exit_time": t.exit_time.isoformat() if t.exit_time else None,
            }
            for t in trades
        ],
    }


@router.get("/journal/csv")
async def export_journal_csv(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(trading_account), market_manager=Depends(active_market),
):
    res = await db.execute(
        select(TradeHistory)
        .where(TradeHistory.user_id == current_user.id)
        .order_by(desc(TradeHistory.exit_time))
    )
    trades = list(res.scalars().all())
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "ID",
            "Symbol",
            "Strike",
            "Type",
            "Expiry",
            "Side",
            "Qty",
            "Entry Price",
            "Exit Price",
            "Gross PnL",
            "Charges",
            "Net PnL",
            "Exit Reason",
            "Entry Time",
            "Exit Time",
        ]
    )
    for t in trades:
        writer.writerow(
            [
                t.id,
                t.symbol,
                t.strike,
                t.option_type,
                t.expiry,
                t.side,
                t.qty,
                t.entry_price,
                t.exit_price,
                t.gross_pnl,
                t.charges,
                t.net_pnl,
                t.exit_reason,
                t.entry_time.isoformat() if t.entry_time else "",
                t.exit_time.isoformat() if t.exit_time else "",
            ]
        )
    buf.seek(0)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=nifty_papertrade_journal.csv"},
    )


@router.get("/storage-info")
async def get_storage_info(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(trading_account), market_manager=Depends(active_market),
):
    from pathlib import Path

    orders_cnt = (await db.execute(select(func.count(Order.id)).where(Order.user_id == current_user.id))).scalar() or 0
    pos_cnt = (await db.execute(select(func.count(Position.id)).where(Position.user_id == current_user.id, Position.is_open.is_(True)))).scalar() or 0
    trades_cnt = (await db.execute(select(func.count(TradeHistory.id)).where(TradeHistory.user_id == current_user.id))).scalar() or 0

    from sqlalchemy.engine import make_url

    url = make_url(settings.DATABASE_URL)
    db_file = Path(url.database).resolve() if url.get_backend_name() == "sqlite" and url.database else None
    size_kb = round(db_file.stat().st_size / 1024.0, 1) if db_file and db_file.is_file() else 0.0
    return {
        "db_path": "Private database" if settings.APP_ENV == "production" else (str(db_file) if db_file else url.database),
        "size_kb": size_kb,
        "orders_count": orders_cnt,
        "open_positions_count": pos_cnt,
        "closed_trades_count": trades_cnt,
    }
