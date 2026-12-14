from datetime import timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.database import get_db
from app.db.models import PriceAlert, TradeHistory, User
from app.market.symbol_master import IST
from app.market.sessions import active_market
from app.trading.books import trading_account

router = APIRouter()


def ist(dt):
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(IST).isoformat(timespec="seconds")


def performance(trades, capital):
    balance = peak = capital
    max_dd = max_pct = 0
    wins = losses = 0
    profit = loss = fees = 0
    curve = [dict(equity=capital, drawdown=0)]
    days = {}
    for t in trades:
        stamp = ist(t.exit_time)
        day = days.setdefault(stamp[:10], dict(net=0, gross=0, charges=0, trades=[]))
        day["net"] = round(day["net"] + t.net_pnl, 2)
        day["gross"] = round(day["gross"] + t.gross_pnl, 2)
        day["charges"] = round(day["charges"] + t.charges, 2)
        day["trades"].append(dict(symbol=t.symbol, side=t.side, qty=t.qty, entry=ist(t.entry_time),
                                  exit=stamp, entry_price=t.entry_price, exit_price=t.exit_price,
                                  gross=t.gross_pnl, charges=t.charges, net=t.net_pnl, reason=t.exit_reason))
        balance = round(balance + t.net_pnl, 2)
        peak = max(peak, balance)
        dd = round(peak - balance, 2)
        max_dd = max(dd, max_dd)
        max_pct = max(max_pct, dd * 100 / peak if peak > 0 else 0)
        curve.append(dict(time=stamp, equity=balance, drawdown=dd))
        fees += t.charges
        if t.net_pnl > 0:
            wins += 1
            profit += t.net_pnl
        elif t.net_pnl < 0:
            losses += 1
            loss -= t.net_pnl
    count = len(trades)
    return dict(curve=curve, days=days, max_drawdown=max_dd, max_drawdown_pct=round(max_pct, 2),
                total_trades=count, wins=wins, losses=losses, win_rate=round(100 * wins / count, 2) if count else 0,
                total_net_pnl=round(balance - capital, 2), charges=round(fees, 2),
                average_win=round(profit / wins, 2) if wins else 0,
                average_loss=round(-loss / losses, 2) if losses else 0,
                profit_factor=round(profit / loss, 2) if loss else (None if profit else 0),
                expectancy=round((balance - capital) / count, 2) if count else 0)


@router.get("/analytics")
async def analytics(db: AsyncSession = Depends(get_db), user: User = Depends(trading_account), market_manager=Depends(active_market)):
    trades = await db.scalars(select(TradeHistory).where(TradeHistory.user_id == user.id)
                              .order_by(TradeHistory.exit_time, TradeHistory.id))
    return performance(trades.all(), user.virtual_capital)


class AlertRequest(BaseModel):
    symbol: str = Field(max_length=80)
    direction: str = Field(pattern="^(above|below)$")
    threshold: float = Field(gt=0, allow_inf_nan=False)


@router.get("/alerts")
async def alerts(db: AsyncSession = Depends(get_db), user: User = Depends(trading_account), market_manager=Depends(active_market)):
    rows = await db.scalars(select(PriceAlert).where(PriceAlert.user_id == user.id).order_by(PriceAlert.id.desc()))
    return [dict(id=r.id, symbol=r.symbol, direction=r.direction, threshold=r.threshold,
                 fired_price=r.fired_price, fired_at=ist(r.fired_at) if r.fired_at else None) for r in rows]


@router.post("/alerts")
async def add_alert(body: AlertRequest, db: AsyncSession = Depends(get_db), user: User = Depends(trading_account), market_manager=Depends(active_market)):
    snap = market_manager.latest_snapshot
    symbols = {r[k]["symbol"] for r in snap.get("chain", []) for k in ("CE", "PE")}
    symbols.add((snap.get("spot") or {}).get("symbol"))
    symbols.add((snap.get("direct") or {}).get("symbol"))
    if body.symbol not in symbols:
        raise HTTPException(400, "Choose an instrument from the current market")
    alert = PriceAlert(user_id=user.id, **body.model_dump())
    async with market_manager.monitor.lock:
        db.add(alert)
        await db.commit()
        market_manager.monitor.watched.add(alert.symbol)
    if market_manager.mode == "fyers":
        await market_manager.subscribe({alert.symbol})
    return {"id": alert.id}


@router.delete("/alerts/{alert_id}")
async def remove_alert(alert_id: int, db: AsyncSession = Depends(get_db), user: User = Depends(trading_account), market_manager=Depends(active_market)):
    alert = await db.scalar(select(PriceAlert).where(PriceAlert.id == alert_id, PriceAlert.user_id == user.id))
    if not alert:
        raise HTTPException(404, "Alert no longer exists")
    await db.delete(alert)
    await db.commit()
    return {"removed": alert_id}
