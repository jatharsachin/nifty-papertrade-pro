import uuid
from fastapi.testclient import TestClient

from app.main import app
from app.market.ws_manager import market_manager


def test_full_auth_market_and_trading_flow():
    with TestClient(app) as client:
        h = client.get("/health")
        assert h.status_code == 200
        assert h.json()["status"] == "ok"
        assert h.json()["mode"] == "fyers"

        uname = f"u_{uuid.uuid4().hex[:8]}"
        reg = client.post(
            "/api/auth/register",
            json={"username": uname, "email": f"{uname}@test.com", "password": "password123"},
        )
        assert reg.status_code == 201
        token = reg.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        me = client.get("/api/auth/me", headers=headers)
        assert me.status_code == 200
        assert me.json()["username"] == uname

        snap = client.get("/api/market/snapshot", headers=headers)
        assert snap.status_code == 200
        assert snap.json()["mode"] == "fyers"
        assert isinstance(snap.json()["connected"], bool)
        assert isinstance(snap.json()["chain"], list)

        st = client.get("/api/trading/storage-info", headers=headers)
        assert st.status_code == 200
        assert "db_path" in st.json()

        # Simulate an incoming Fyers WebSocket tick in memory for order engine verification
        sym = "NSE:NIFTY26121724350CE"
        market_manager.latest_ticks[sym] = {"symbol": sym, "ltp": 145.5}

        ord_res = client.post(
            "/api/trading/orders",
            headers=headers,
            json={
                "strike": 24350,
                "option_type": "CE",
                "expiry": "2026-12-17",
                "symbol": sym,
                "side": "BUY",
                "order_type": "MARKET",
                "lots": 1,
            },
        )
        assert ord_res.status_code == 200
        assert ord_res.json()["status"] == "FILLED"

        pos_res = client.get("/api/trading/positions", headers=headers)
        assert pos_res.status_code == 200
        assert len(pos_res.json()) == 1

        exit_res = client.post("/api/trading/exit-all", headers=headers)
        assert exit_res.status_code == 200
        assert exit_res.json()["closed_positions"] == 1

        j_res = client.get("/api/trading/journal", headers=headers)
        assert j_res.status_code == 200
        assert j_res.json()["summary"]["total_trades"] == 1
