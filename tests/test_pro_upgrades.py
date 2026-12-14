import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.auth.security import hash_password
from app.db.database import Base
from app.db.models import Order, Position, RiskSettings, User
from app.market.replay_feed import ReplayMarketFeed
from app.trading.order_engine import OrderEngine


@pytest.mark.asyncio
async def test_slippage_bid_ask_and_oco_cancellation():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    SessionLocal = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    oe = OrderEngine()

    async with SessionLocal() as db:
        user = User(
            username="pro_tester",
            email="pro@example.com",
            password_hash=hash_password("secret123"),
            virtual_capital=1_000_000.0,
            available_margin=1_000_000.0,
        )
        db.add(user)
        await db.flush()
        db.add(
            RiskSettings(
                user_id=user.id,
                use_bid_ask_fill=True,
                slippage_pct=0.1,
                max_trades_per_day=10,
            )
        )
        await db.commit()
        await db.refresh(user)

        # BUY MARKET with ask=101.0 and slippage=0.1% -> 101.10
        o = await oe.place_order(
            db,
            user,
            strike=25900,
            option_type="CE",
            expiry="2026-12-17",
            side="BUY",
            order_type="MARKET",
            lots=2,
            ltp=100.0,
            bid=99.5,
            ask=101.0,
        )
        assert o.status == "FILLED"
        assert o.filled_price == 101.1

        # OCO paired SL + Target orders
        sl_ord = await oe.place_order(
            db, user, strike=25900, option_type="CE", expiry="2026-12-17",
            side="SELL", order_type="SL", lots=2, ltp=100.0, trigger_price=85.0, oco_group_id="OCO-1"
        )
        tgt_ord = await oe.place_order(
            db, user, strike=25900, option_type="CE", expiry="2026-12-17",
            side="SELL", order_type="LIMIT", lots=2, ltp=100.0, price=130.0, oco_group_id="OCO-1"
        )
        assert sl_ord.status == "OPEN"
        assert tgt_ord.status == "OPEN"

        # Fill target -> SL peer must auto-cancel
        await oe._execute_fill(db, user, tgt_ord, 130.0)
        await db.commit()
        await db.refresh(sl_ord)
        assert tgt_ord.status == "FILLED"
        assert sl_ord.status == "CANCELLED"
        assert sl_ord.rejection_reason == "OCO_PEER_FILLED"

    await engine.dispose()


@pytest.mark.asyncio
async def test_profit_lock_and_replay_feed():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    SessionLocal = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    oe = OrderEngine()

    async with SessionLocal() as db:
        user = User(
            username="lock_tester",
            email="lock@example.com",
            password_hash=hash_password("secret123"),
            virtual_capital=1_000_000.0,
            available_margin=1_000_000.0,
            realized_pnl=10_000.0,
        )
        db.add(user)
        await db.flush()
        db.add(RiskSettings(user_id=user.id, daily_profit_lock=5_000.0))
        await db.commit()
        await db.refresh(user)

        with pytest.raises(ValueError, match="Daily Profit Lock"):
            await oe.place_order(
                db, user, strike=25900, option_type="CE", expiry="2026-12-17",
                side="BUY", order_type="MARKET", lots=1, ltp=100.0,
            )

    await engine.dispose()

    rf = ReplayMarketFeed()
    snap = rf.next_snapshot()
    assert snap["mode"] == "replay"
    assert snap["connected"] is True
    assert snap["atm_straddle"] > 0
    assert len(snap["chain"]) == 21


def test_masters_and_protected_reset(signin):
    from fastapi.testclient import TestClient
    from app.main import app

    with TestClient(app) as client:
        signin(client)
        # Direct reset without RESET confirmation or PIN must be blocked
        bad_reset = client.post("/api/trading/reset-account", json={"confirm_text": ""})
        assert bad_reset.status_code in (400, 403)

        m_get = client.get("/api/trading/masters")
        assert m_get.status_code == 200
        assert "db_engine" in m_get.json()
