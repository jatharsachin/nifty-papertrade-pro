import time
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db.database import AsyncSessionLocal, init_db
from app.db.models import Order, Position, RiskSettings, TradeHistory, User
from app.main import app
from app.market.ws_manager import MarketFeedManager
from app.trading.order_engine import OrderEngine
from app.trading.router import today_exits
from app.trading.risk_manager import day_realized, evaluate_auto_square_off, exit_all_positions_for_user

CONTRACT = dict(strike=25900, expiry="2026-12-17", option_type="CE", lots=1, side="BUY")


@pytest_asyncio.fixture
async def trader(request):
    await init_db()
    async with AsyncSessionLocal() as db:
        name = request.node.name
        user = User(username=name, email=f"{name}@test.com", password_hash="unused",
                    available_margin=1_000_000, virtual_capital=1_000_000)
        db.add(user)
        await db.flush()
        db.add(RiskSettings(user_id=user.id, auto_square_off_time="15:15"))
        await db.commit()
        yield db, user, OrderEngine()


@pytest.mark.asyncio
@pytest.mark.parametrize("positions", [0, 2])
async def test_square_off_includes_pending_orders_and_multiple_positions(trader, positions):
    db, user, engine = trader
    for i in range(positions):
        await engine.place_order(db, user, **CONTRACT, symbol=f"trade{i}", order_type="MARKET", ltp=100)
    pending = await engine.place_order(db, user, **CONTRACT, order_type="LIMIT", ltp=100, price=90)
    with patch("app.trading.risk_manager.datetime", wraps=datetime) as clock:
        clock.now.side_effect = lambda tz: datetime(2026, 12, 11, 9, 46, tzinfo=timezone.utc).astimezone(tz)
        assert await evaluate_auto_square_off(db, user, {})
    assert pending.status == "CANCELLED"
    assert user.blocked_margin == 0


@pytest.mark.asyncio
async def test_resting_limit_preserves_protection(trader):
    db, user, engine = trader
    order = await engine.place_order(db, user, **CONTRACT, order_type="LIMIT", ltp=100,
                                     price=95, sl_price=80, target_price=110, tsl_offset=5)
    with patch("app.trading.order_engine.evaluate_auto_square_off", return_value=False):
        await engine.on_ticks({order.symbol: {"ltp": 95}})
        pos = (await db.scalars(select(Position).where(Position.user_id == user.id))).one()
        assert (pos.sl_price, pos.target_price, pos.tsl_offset) == (80, 110, 5)
        await engine.on_ticks({order.symbol: {"ltp": 111}})
    await db.refresh(pos)
    assert not pos.is_open


@pytest.mark.asyncio
async def test_journal_and_portfolio_agree_on_fees(trader):
    db, user, engine = trader
    await engine.place_order(db, user, **CONTRACT, order_type="MARKET", ltp=100)
    await engine.place_order(db, user, **{**CONTRACT, "side": "SELL"}, order_type="MARKET", ltp=110)
    trade = (await db.scalars(select(TradeHistory).where(TradeHistory.user_id == user.id))).one()
    assert trade.charges == user.total_charges
    assert trade.net_pnl == pytest.approx(user.realized_pnl - user.total_charges)


def test_basket_is_atomic_on_missing_quote_or_rejection(signin):
    with TestClient(app) as client:
        market_manager = signin(client)
        before = client.get("/api/trading/orders").json()
        first = dict(CONTRACT, symbol="test_A")
        second = dict(CONTRACT, symbol="test_B", side="SELL", lots=20)
        market_manager.latest_snapshot["connected"] = True
        market_manager.latest_ticks["test_A"] = {"ltp": 100, "received_at": time.time()}
        for tick in [{}, {"ltp": 100, "received_at": time.time()}]:
            market_manager.latest_ticks["test_B"] = tick
            res = client.post("/api/trading/basket", json={"legs": [first, second]})
            assert res.status_code == 400
            assert client.get("/api/trading/orders").json() == before


@pytest.mark.asyncio
async def test_replay_isolated_from_live_quotes():
    feed = MarketFeedManager()
    feed.latest_ticks["live"] = {"ltp": 100}
    await feed.start_replay()
    await feed._handle_ws_tick({"symbol": "live", "ltp": 125})
    assert feed.get_ltp("live") is None
    feed.latest_ticks["sim"] = {"ltp": 75}
    await feed.stop_replay()
    assert feed.get_ltp("sim") is None

@pytest.mark.asyncio
async def test_pending_orders_recheck_lot_limit_on_fill(trader):
    db, user, engine = trader
    risk = await db.scalar(select(RiskSettings).where(RiskSettings.user_id == user.id))
    risk.max_open_lots = 1
    await db.commit()
    orders = [await engine.place_order(db, user, **CONTRACT, order_type="LIMIT", ltp=100, price=90)
              for _ in range(2)]
    with patch("app.trading.order_engine.evaluate_auto_square_off", return_value=False):
        await engine.on_ticks({orders[0].symbol: {"ltp": 89}})
    for order in orders:
        await db.refresh(order)
    assert sorted(o.status for o in orders) == ["FILLED", "REJECTED"]


@pytest.mark.asyncio
async def test_partial_exit_then_exit_all_allocates_entry_fees_once(trader):
    db, user, engine = trader
    start = await engine.place_order(db, user, **{**CONTRACT, "lots": 3}, order_type="MARKET", ltp=100)
    await engine.place_order(db, user, **{**CONTRACT, "side": "SELL"}, order_type="MARKET", ltp=102)
    partial, = await today_exits(db, user.id)
    assert partial["partial"]
    await exit_all_positions_for_user(db, user, {start.symbol: 105})
    history = (await db.scalars(select(TradeHistory).where(TradeHistory.user_id == user.id))).all()
    assert len(history) == 2
    closed, = await today_exits(db, user.id)
    assert not closed["partial"]
    assert closed["qty"] == 3 * partial["qty"]
    assert closed["exit_price"] == pytest.approx(sum(t.exit_price * t.qty for t in history) / closed["qty"])
    assert closed["net_pnl"] == pytest.approx(sum(t.net_pnl for t in history))
    assert await today_exits(db, -1) == []
    for trade in history:
        trade.exit_time -= timedelta(days=1)
    await db.flush()
    assert await today_exits(db, user.id) == []
    assert sum(t.charges for t in history) == pytest.approx(user.total_charges)
    assert sum(t.net_pnl for t in history) == pytest.approx(user.realized_pnl - user.total_charges)


@pytest.mark.asyncio
async def test_day_pnl_excludes_previous_sessions(trader):
    db, user, engine = trader
    order = await engine.place_order(db, user, **CONTRACT, order_type="MARKET", ltp=100)
    order.filled_at = datetime.now(timezone.utc) - timedelta(days=2)
    user.created_at = order.filled_at
    await db.commit()
    assert await day_realized(db, user, None) == 0
    assert user.total_charges > 0


def test_stale_contract_cannot_be_used_for_entry(signin):
    with TestClient(app) as client:
        market_manager = signin(client)
        market_manager.latest_snapshot["connected"] = True
        market_manager.latest_ticks["old"] = {"ltp": 100, "received_at": 1}
        res = client.post("/api/trading/orders", json=dict(CONTRACT, symbol="old"))
        assert res.status_code == 400


def test_simulated_candle_history_has_consistent_ohlc():
    feed = MarketFeedManager().replay_feed
    feed.start_session()
    snapshot = feed.next_snapshot()
    for tick in (snapshot["spot"], snapshot["chain"][10]["PE"]):
        bars = feed.candles(tick["symbol"], "3", tick)
        assert 40 <= len(bars) <= 42
        assert bars[-1]["close"] == tick["ltp"]
        assert all(bar["low"] <= min(bar["open"], bar["close"]) <= max(bar["open"], bar["close"]) <= bar["high"]
                   for bar in bars)

@pytest.mark.asyncio
async def test_rejected_reversal_leaves_existing_position_untouched(trader):
    db, user, engine = trader
    await engine.place_order(db, user, **CONTRACT, order_type="MARKET", ltp=100)
    fees = user.total_charges
    order = await engine.place_order(db, user, **{**CONTRACT, "lots": 21, "side": "SELL"},
                                     order_type="MARKET", ltp=110)
    assert order.status == "REJECTED"
    pos = (await db.scalars(select(Position).where(Position.user_id == user.id))).one()
    assert pos.is_open and pos.lots == 1
    assert user.total_charges == fees and user.realized_pnl == 0


@pytest.mark.asyncio
async def test_burst_preserves_crossing_before_rebound():
    import asyncio
    engine = OrderEngine()
    seen = []
    started, resume = asyncio.Event(), asyncio.Event()

    async def collect(batch):
        seen.append(batch["TEST"])
        started.set()
        await resume.wait()

    engine._process_price_batch = collect
    first = asyncio.create_task(engine.on_ticks({"TEST": {"ltp": 100}}))
    await started.wait()
    await engine.on_ticks({"TEST": {"ltp": 80}})
    await engine.on_ticks({"TEST": {"ltp": 105}})
    resume.set()
    await first
    assert seen == [100, 80, 105]


@pytest.mark.asyncio
async def test_daily_loss_checked_even_on_fast_tick(trader):
    import time
    db, user, engine = trader
    risk = await db.scalar(select(RiskSettings).where(RiskSettings.user_id == user.id))
    risk.daily_max_loss = 500
    await db.commit()
    order = await engine.place_order(db, user, **CONTRACT, order_type="MARKET", ltp=100)
    engine._last_mtm_persist_ts = time.monotonic()
    await engine.on_ticks({order.symbol: {"ltp": 60}})
    await db.refresh(risk)
    assert risk.kill_switch_triggered

@pytest.mark.asyncio
@pytest.mark.parametrize("side,d", [("BUY", 1), ("SELL", -1)])
async def test_sl_limit_gap_and_reversal(trader, side, d):
    db, user, engine = trader
    params = dict(CONTRACT, side=side, order_type="SL-LIMIT", ltp=100, trigger_price=100+5*d)
    with pytest.raises(ValueError, match="trigger"):
        await engine.place_order(db, user, **params, price=100+4*d)
    order = await engine.place_order(db, user, **params, price=100+6*d)
    with patch("app.trading.order_engine.evaluate_auto_square_off", return_value=False):
        for move, expected in [(2, "SL-LIMIT"), (9, "SL-LIMIT-ON"), (8, "SL-LIMIT-ON")]:
            await engine.on_ticks({order.symbol: {"ltp": 100+move*d}})
            await db.refresh(order)
            assert (order.status, order.order_type) == ("OPEN", expected)
        await engine.on_ticks({order.symbol: {"ltp": 100+3*d}})
        await db.refresh(order)
        assert (order.status, order.filled_price) == ("FILLED", 100+3*d)
