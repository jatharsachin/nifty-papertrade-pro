"""Single-worker web sessions. A user's tabs share only that user's feed."""
import asyncio
import secrets
import time

from fastapi import Depends, HTTPException
from app.auth.security import get_current_user
from app.db.models import User

markets = {}
_tickets = {}
_locks = {}


async def active_market(owner: User = Depends(get_current_user)):
    from app.market.ws_manager import MarketFeedManager

    async with _locks.setdefault(owner.id, asyncio.Lock()):
        market = markets.get(owner.id)
        if market is None:
            market = MarketFeedManager(owner.id)
            await market.start()
            markets[owner.id] = market
        market.last_use = time.monotonic()
        return market


def issue_ticket(owner):
    now = time.monotonic()
    for key, (_, _, expires) in list(_tickets.items()):
        if expires < now:
            del _tickets[key]
    ticket = secrets.token_urlsafe(32)
    _tickets[ticket] = (owner.id, owner.session_id, now + 30)
    return ticket


def consume_ticket(ticket):
    uid, sid, expiry = _tickets.pop(ticket, (None, None, 0))
    return (uid, sid) if time.monotonic() < expiry else (None, None)


async def disconnect(uid):
    market = markets.get(uid)
    if market:
        market.oauth_state = None
        for ws in list(market.ws_clients):
            try:
                await ws.close(code=1008)
            except RuntimeError:
                pass
            market.remove_client(ws)


async def cleanup():
    while True:
        await asyncio.sleep(60)
        for uid, market in list(markets.items()):
            if not market.ws_clients and time.monotonic() - market.last_use > 1800:
                async with _locks[uid]:
                    if not market.ws_clients and time.monotonic() - market.last_use > 1800:
                        try:
                            await market.require_flat()
                        except HTTPException:
                            continue
                        await market.stop()
                        markets.pop(uid, None)


async def shutdown():
    for market in list(markets.values()):
        await market.stop()
    markets.clear()
    _locks.clear()
    _tickets.clear()
