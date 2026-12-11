import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.auth.security import hash_password
from app.db.database import Base
from app.db.models import Position, RiskSettings, User
from app.trading.order_engine import OrderEngine
from app.trading.risk_manager import evaluate_daily_max_loss, exit_all_positions_for_user


@pytest.mark.asyncio
async def test_market_order_and_exit_all():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    SessionLocal = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    oe = OrderEngine()

    async with SessionLocal() as db:
        user = User(
            username="tester",
            email="tester@example.com",
            password_hash=hash_password("secret123"),
            virtual_capital=1_000_000.0,
            available_margin=1_000_000.0,
        )
        db.add(user)
        await db.flush()
        db.add(RiskSettings(user_id=user.id, daily_max_loss=25_000.0))
        await db.commit()
        await db.refresh(user)

        order = await oe.place_order(
            db,
            user,
            strike=24350,
            option_type="CE",
            expiry="2026-12-17",
            side="BUY",
            order_type="MARKET",
            lots=1,
            ltp=120.0,
            sl_price=100.0,
            target_price=160.0,
            tsl_offset=10.0,
        )
        assert order.status == "FILLED"
        assert order.filled_price == 120.0
        assert user.blocked_margin == 120.0 * 75

        res = await exit_all_positions_for_user(
            db, user, {"NSE:NIFTY26121724350CE": 135.0}, reason="TEST_EXIT"
        )
        assert res["closed_positions"] == 1
        assert user.blocked_margin == 0.0
        assert user.realized_pnl == (135.0 - 120.0) * 75

    await engine.dispose()


@pytest.mark.asyncio
async def test_limit_order_and_tsl_logic():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    SessionLocal = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    oe = OrderEngine()

    async with SessionLocal() as db:
        user = User(
            username="tsl_tester",
            email="tsl@example.com",
            password_hash=hash_password("secret123"),
            virtual_capital=1_000_000.0,
            available_margin=1_000_000.0,
        )
        db.add(user)
        await db.flush()
        db.add(RiskSettings(user_id=user.id, daily_max_loss=5_000.0))
        await db.commit()
        await db.refresh(user)

        # Resting BUY LIMIT at 95 when LTP is 100
        lim = await oe.place_order(
            db,
            user,
            strike=24400,
            option_type="PE",
            expiry="2026-12-17",
            side="BUY",
            order_type="LIMIT",
            lots=1,
            ltp=100.0,
            price=95.0,
        )
        assert lim.status == "OPEN"

        # Fill it at 95 with TSL offset 10
        await oe._execute_fill(db, user, lim, 95.0, tsl_offset=10.0)
        await db.commit()
        assert lim.status == "FILLED"

        pos_res = await db.execute(select(Position).where(Position.user_id == user.id, Position.is_open.is_(True)))
        pos = pos_res.scalar_one()
        assert pos.sl_price == 85.0  # 95 - 10

        # Test daily max loss kill switch
        triggered = await evaluate_daily_max_loss(
            db, user, unrealized_mtm=-6_000.0, price_lookup={"NSE:NIFTY26121724400PE": 15.0}
        )
        assert triggered is True
        risk_res = await db.execute(select(RiskSettings).where(RiskSettings.user_id == user.id))
        assert risk_res.scalar_one().kill_switch_triggered is True

    await engine.dispose()
