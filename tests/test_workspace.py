import time
from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.market.history import fetch_day
from app.market.symbol_master import Contract, IST, make_contract, symbol_master
from app.market.sessions import markets
from app.trading.reports import performance

SHARE = Contract("NSE:TEST-EQ", "Test", "TEST", "NSE_CM", "EQ", 1, .01)
OIL = Contract("MCX:CRUDEOIL30DECFUT", "Oil", "CRUDEOIL", "MCX_COM", "FUT", 1, 1, "2030-12-18", 0, 100)
FX = Contract("NSE:USDINR30DEC90.5CE", "Dollar", "USDINR", "NSE_CD", "CE", 1, .0025, "2030-12-18", 90.5, 1000)


@pytest.fixture
def terminal(monkeypatch, tmp_path, signin):
    # Feed changes affect every book on this terminal. Use an independent terminal per test.
    from app.db import database
    from sqlalchemy.ext.asyncio import create_async_engine
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path.as_posix()}/session.db")
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setitem(database.AsyncSessionLocal.kw, "bind", engine)
    monkeypatch.setattr(symbol_master, "contracts", {c.symbol:c for c in (SHARE, OIL, FX)})
    with TestClient(app) as client:
        client.market = signin(client)
        yield client
        client.portal.call(engine.dispose)


def bars():
    start = int(datetime(2025, 1, 6, 9, 15, tzinfo=IST).timestamp())
    return [dict(time=start + n * 60, open=px, high=px+2, low=px-2, close=px, volume=10)
            for n, px in enumerate([100, 104, 105])]


def test_history_orders_alerts_and_separate_book(terminal):
    client = terminal
    before = client.get("/api/trading/analytics").json()
    body = dict(symbol=SHARE.symbol, day="2025-01-06", candles=bars())
    assert client.post("/api/market/history/start", json={**body, "candles":bars()[::-1]}).status_code == 400
    snap = client.post("/api/market/history/start", json=body).json()
    assert snap["history"]["paused"] and snap["spot"]["ltp"] == 100
    params = dict(symbol=SHARE.symbol, resolution=3)
    candles = client.get("/api/market/candles", params=params).json()["candles"]
    assert len(candles) == 1 and candles[0]["high"] == 102
    res = client.post("/api/trading/alerts", json=dict(symbol=SHARE.symbol, direction="above", threshold=103))
    assert res.status_code == 200
    alert_id = res.json()["id"]
    order = dict(symbol=SHARE.symbol, side="BUY", lots=220, option_type="EQ", target_price=104)
    assert client.post("/api/trading/orders", json=order).json()["qty"] == 220
    assert client.post("/api/market/replay/stop").status_code == 409
    assert client.post("/api/market/history/control", json={"action":"step"}).json()["history"]["number"] == 2
    assert client.get("/api/trading/alerts").json()[0]["fired_price"] == 104
    assert client.delete(f"/api/trading/alerts/{alert_id}").status_code == 200
    assert not client.get("/api/trading/positions").json()
    report = client.get("/api/trading/analytics").json()
    trade = list(report["days"].values())[-1]["trades"][-1]
    assert trade["gross"] == 880 and trade["net"] == pytest.approx(880 - trade["charges"])
    assert trade["reason"] == "TARGET_HIT"
    assert client.post("/api/market/replay/stop").status_code == 200
    assert client.get("/api/trading/analytics").json() == before


def test_direct_exchange_tick_and_multiplier(terminal):
    client = terminal
    assert client.get("/api/market/instruments?q=OIL&kind=FUT&segment=MCX_COM").json()["items"][0]["units"] == 100
    assert client.post("/api/market/underlying", json={"underlying":OIL.symbol,"direct":True}).status_code == 200
    body = dict(symbol=OIL.symbol, side="BUY", lots=1, option_type="FUT")

    def send(price, seconds=0):
        client.portal.call(terminal.market._handle_ws_tick, dict(symbol=OIL.symbol, ltp=price, exch_feed_time=time.time()-seconds))

    send(4990, 120)
    assert client.post("/api/trading/orders", json=body).status_code == 400
    send(5000)
    send(4995, 1)
    assert client.post("/api/trading/orders", json={**body,"option_type":"EQ"}).status_code == 400
    preview = client.post("/api/trading/basket/preview", json={"legs":[body]}).json()
    assert preview["total_margin"] == 75000
    result = client.post("/api/trading/orders", json=body).json()
    assert result["filled_price"] == 5000 and result["qty"] == 100
    assert client.post("/api/market/replay/start", json={}).status_code == 409
    send(5003)
    assert client.get("/api/trading/positions").json()[0]["unrealized_pnl"] == 300
    client.post("/api/trading/exit-all")
    assert client.get("/api/trading/journal").json()["trades"][0]["gross_pnl"] == 300


def test_fractional_strike_and_currency_precision(terminal):
    client = terminal
    client.post("/api/market/underlying", json={"underlying":FX.symbol,"direct":True})
    client.portal.call(terminal.market._handle_ws_tick, dict(symbol=FX.symbol, ltp=.1225, exch_feed_time=time.time()))
    order = dict(symbol=FX.symbol, side="BUY", lots=2, option_type="CE", strike=90.5)
    item = client.post("/api/trading/orders", json=order).json()
    assert item["qty"] == 2000 and item["filled_price"] == .1225 and item["strike"] == 90.5
    assert client.get("/api/trading/positions").json()[0]["tick_size"] == .0025
    client.post("/api/trading/exit-all")


def test_history_fetch_and_contract_metadata():
    model = Mock()
    model.history.return_value = {"s":"ok", "candles":[list(b.values()) for b in bars()]}
    assert fetch_day(model, SHARE.symbol, date(2025,1,6))[0].close == 100
    payload = model.history.call_args.kwargs["data"]
    assert payload["resolution"] == "1" and int(payload["range_to"])-int(payload["range_from"]) == 86399
    assert datetime.fromtimestamp(int(payload["range_from"]), IST).hour == 0
    contract = make_contract("MCX_COM", OIL.symbol, "Oil", OIL.root, 1, 1, 1923804000, 0, "XX", 100)
    assert contract.units == 100 and contract.option_type == "FUT"


def test_equity_curve_counts_fees_once_and_uses_ist():
    stamp = datetime(2025, 2, 1, 19, tzinfo=timezone.utc)
    trades = [SimpleNamespace(entry_time=stamp,exit_time=stamp.replace(tzinfo=None), net_pnl=pnl,
              gross_pnl=pnl+5, charges=5, qty=1, symbol="TEST",side="BUY",entry_price=500,
              exit_price=505+pnl, exit_reason="EXIT") for pnl in [100,-50,-60,40]]
    stats = performance(trades,1000)
    assert stats["max_drawdown"] == 110 and stats["max_drawdown_pct"] == 10
    assert stats["days"]["2025-02-02"]["net"] == 30 and stats["expectancy"] == 7.5
    assert stats["curve"][-1] == dict(time="2025-02-02T00:30:00+05:30", equity=1030, drawdown=70)


def test_feed_change_rejects_ticket_from_old_tab(terminal):
    result = terminal.post("/api/trading/orders", headers={"X-Paper-Feed": "history"},
                           json=dict(symbol=SHARE.symbol, side="BUY", lots=10, option_type="EQ"))
    assert result.status_code == 409
    assert not terminal.get("/api/trading/orders").json()


def test_fyers_read_only_quote_and_chain(terminal, monkeypatch):
    fyers_service = terminal.market.broker

    model = Mock(spec=["quotes", "optionchain"])
    model.quotes.return_value = {"d":[{"s":"ok","v":{"lp":102.01, "bid":102, "ask":102.02, "tt":time.time()}}]}
    monkeypatch.setattr(fyers_service, "get_model", lambda token: model)
    terminal.market.access_token = "test-only"
    response = terminal.post("/api/market/underlying", json={"underlying":SHARE.symbol,"direct":True})
    assert response.status_code == 200
    snap = terminal.get("/api/market/snapshot").json()
    assert not snap["stale"] and snap["spot"]["bid"] == 102
    terminal.portal.call(terminal.market._handle_ws_tick, dict(
        symbol=SHARE.symbol, ltp=102.01, bid_price=0, ask_price=0, exch_feed_time=time.time()))
    assert "bid" not in terminal.market.latest_ticks[SHARE.symbol]
    assert snap["spot"]["bid"] == 102
    leg = dict(symbol=SHARE.symbol, option_type="EQ", side="BUY", lots=10)
    assert terminal.post("/api/trading/orders",json=leg).json()["filled_price"] == 102.01
    terminal.post("/api/trading/exit-all")
    model.quotes.assert_called_once()
    model.optionchain.return_value = {"s":"ok", "data":{"optionsChain":[
        {"symbol":SHARE.symbol,"ltp":102.01},
        {"symbol":"NSE:TESTCE","ltp":5,"strike_price":100.5,"option_type":"CE"},
        {"symbol":"NSE:TESTPE","ltp":3,"strike_price":100.5,"option_type":"PE"},
    ]}}
    terminal.post("/api/market/underlying",json={"underlying":SHARE.symbol})
    snap = terminal.get("/api/market/snapshot").json()
    assert snap["chain"][0]["strike"] == 100.5
    assert terminal.market.entry_price("NSE:TESTCE") is None
    model.optionchain.assert_called_once()
    terminal.market.access_token = None


def test_multi_market_basket_and_monitored_alert(terminal):
    client = terminal

    def select_and_tick(item, price):
        client.post("/api/market/underlying", json={"underlying":item.symbol, "direct":True})
        client.portal.call(terminal.market._handle_ws_tick, dict(symbol=item.symbol, ltp=price, exch_feed_time=time.time()))

    select_and_tick(SHARE, 100)
    client.post("/api/trading/alerts", json=dict(symbol=SHARE.symbol, direction="below", threshold=99))
    select_and_tick(OIL, 5000)
    basket = {"legs":[dict(symbol=SHARE.symbol, option_type="EQ", side="BUY", lots=10),
                      dict(symbol=OIL.symbol, option_type="FUT", side="SELL", lots=1)]}
    preview = client.post("/api/trading/basket/preview", json=basket).json()
    assert not preview["hedge_applied"] and preview["total_margin"] == 76000
    assert client.post("/api/trading/basket", json=basket).json()["executed_count"] == 2
    client.portal.call(terminal.market._handle_ws_tick, dict(symbol=SHARE.symbol, ltp=98, exch_feed_time=time.time()))
    assert client.get("/api/trading/alerts").json()[0]["fired_price"] == 98
    assert client.get("/api/market/snapshot").json()["spot"]["ltp"] == 5000
    assert client.post("/api/trading/exit-all").json()["closed_positions"] == 2
