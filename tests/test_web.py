from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from app.main import app, settings
from app.market.fyers_client import FyersClientService
from app.db.database import AsyncSessionLocal
from app.db.models import FyersAppConfig
from sqlalchemy import select


def test_private_web_accounts_and_socket(signin):
    with TestClient(app) as client:
        assert client.get("/api/trading/portfolio").status_code == 401
        assert client.post("/api/auth/socket").status_code == 401
        first = signin(client, "pro")
        identity = client.get("/api/auth/me").json()
        assert identity["plan"] == "pro"
        token = client.cookies["papertrade_session"]
        assert client.post("/api/market/replay/start", json={}).status_code == 200
        second = signin(client)
        assert client.get("/api/auth/me").json()["plan"] == "standard"
        assert client.post("/api/trading/exit-all", headers={"X-Paper-Account":str(first.owner_id)}).status_code == 401
        assert second.mode == "fyers" and first.mode == "replay"
        assert first.engine is not second.engine and first.broker is not second.broker
        ticket = client.post("/api/auth/socket").json()["ticket"]
        with client.websocket_connect("/ws/market", headers={"origin":settings.PUBLIC_ORIGIN}) as ws:
            ws.send_text(ticket)
            assert ws.receive_json()["data"]["mode"] == "fyers"
        with client.websocket_connect("/ws/market", headers={"origin":settings.PUBLIC_ORIGIN}) as ws:
            ws.send_text(ticket)
            assert ws.receive()["code"] == 1008
        assert client.post("/api/auth/logout").status_code == 200
        assert client.get("/api/auth/me").status_code == 401
        assert client.post("/api/auth/login", json={"username_or_email":identity["email"],
                                                   "password":"Example!2026"}).status_code == 200
        assert client.get("/api/auth/me", headers={"Authorization":"Bearer "+token}).status_code == 401
        assert client.get("/api/market/snapshot").json()["mode"] == "replay"


def test_fyers_owner_state_and_encryption(signin, monkeypatch):
    monkeypatch.setattr(settings, "ENABLE_FYERS", True)
    monkeypatch.setattr(settings, "BROKER_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(FyersClientService, "generate_auth_url", lambda self,state: state)
    with TestClient(app) as client:
        first = signin(client)
        payload = dict(app_id="EXAMPLE-100", secret_id="DEMO_SECRET", redirect_uri=settings.PUBLIC_ORIGIN+"/api/market/fyers/callback")
        result = client.post("/api/market/fyers/config", json=payload)
        assert result.status_code == 200
        async def check():
            async with AsyncSessionLocal() as db:
                row = await db.scalar(select(FyersAppConfig).where(FyersAppConfig.user_id == first.owner_id))
                assert row.secret_id.startswith("v1:") and "DEMO_SECRET" not in row.secret_id
        client.portal.call(check)
        assert client.get("/api/market/fyers/status").json()["configured"]
        signin(client)
        assert not client.get("/api/market/fyers/status").json()["configured"]
        assert client.get("/api/market/fyers/callback",params={"state":result.json()["url"],"code":"unused"}).status_code == 400
        assert client.post("/api/market/fyers/config",json=dict(payload,redirect_uri="https://example.com")).status_code == 400


def test_legacy_keys_upgrade_only_for_owner(signin, monkeypatch):
    monkeypatch.setattr(settings, "ENABLE_FYERS", True)
    monkeypatch.setattr(settings, "BROKER_KEY", Fernet.generate_key().decode())
    with TestClient(app) as client:
        owner = signin(client)

        async def seed():
            async with AsyncSessionLocal() as db:
                db.add(FyersAppConfig(user_id=owner.owner_id, app_id="TEST-100",
                    secret_id="old-demo", redirect_uri=settings.PUBLIC_ORIGIN+"/api/market/fyers/callback"))
                await db.commit()

        client.portal.call(seed)
        status = client.get("/api/market/fyers/status").json()
        assert status["configured"] and not status["connected"]
        assert "old-demo" not in str(status)
        assert client.get("/api/market/fyers/login-url").json()["url"].startswith("https://")
        signin(client)
        assert not client.get("/api/market/fyers/status").json()["configured"]
