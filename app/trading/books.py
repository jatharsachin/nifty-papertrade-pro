import asyncio
from datetime import datetime, timezone
import secrets

from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.security import get_current_user
from app.db.database import AsyncSessionLocal, get_db
from app.db.models import Order, Position, PriceAlert, RiskSettings, User

from app.market.sessions import active_market

_creation_lock = asyncio.Lock()


async def stable_feed(request: Request, market_manager=Depends(active_market)):
    """Keep order writes on the same paper book through commit."""

    if request.method == "GET":
        yield
        return
    async with market_manager.feed_changes:
        expected = request.headers.get("X-Paper-Feed")
        if expected and expected != market_manager.mode:
            raise HTTPException(409, "The market feed changed. Review the order again.")
        yield


async def trading_account(db: AsyncSession = Depends(get_db), owner: User = Depends(get_current_user),
                          market_manager=Depends(active_market)):

    if market_manager.mode == "fyers":
        return owner
    async with _creation_lock:
        book = await db.scalar(select(User).where(User.replay_owner_id == owner.id))
        if book is None:
            tag = secrets.token_hex(10)
            book = User(username=f"practice_{tag}", email=f"{tag}@practice.invalid", password_hash="!",
                        replay_owner_id=owner.id, is_active=False, virtual_capital=owner.virtual_capital,
                        available_margin=owner.virtual_capital)
            db.add(book)
            await db.flush()
            db.add(RiskSettings(user_id=book.id))
            await db.commit()
        return book


class AlertMonitor:
    def __init__(self, owner_id):
        self.owner_id = owner_id
        self.watched = set()
        self.practice = False
        self.lock = asyncio.Lock()

    async def reload(self, practice):
        async with AsyncSessionLocal() as db:
            account = User.replay_owner_id == self.owner_id if practice else User.id == self.owner_id
            self.practice = practice
            self.watched = set(await db.scalars(select(PriceAlert.symbol).join(User).where(
                account, PriceAlert.fired_at.is_(None))))
            orders = await db.scalars(select(Order.symbol).join(User).where(account, Order.status == "OPEN"))
            positions = await db.scalars(select(Position.symbol).join(User).where(account, Position.is_open.is_(True)))
            return self.watched | set(orders) | set(positions)

    async def on_ticks(self, ticks):
        relevant = self.watched.intersection(ticks)
        if not relevant:
            return
        async with self.lock, AsyncSessionLocal() as db:
            account = User.replay_owner_id == self.owner_id if self.practice else User.id == self.owner_id
            alerts = await db.scalars(select(PriceAlert).join(User).where(
                account, PriceAlert.fired_at.is_(None), PriceAlert.symbol.in_(relevant)))
            keep = set()
            for alert in alerts:
                price = ticks[alert.symbol]["ltp"]
                if (price >= alert.threshold if alert.direction == "above" else price <= alert.threshold):
                    alert.fired_price = price
                    alert.fired_at = datetime.now(timezone.utc)
                else:
                    keep.add(alert.symbol)
            await db.commit()
            self.watched.difference_update(relevant - keep)
