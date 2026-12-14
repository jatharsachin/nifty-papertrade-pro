"""Keep API and market tests offline and away from the terminal's accounts."""
import os
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

# Set the URL before importing any application module (engine is created at import).
_test_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{Path(_test_dir.name).as_posix()}/test.db"
os.environ["APP_ENV"] = "test"
os.environ["FYERS_APP_ID"] = os.environ["FYERS_SECRET_ID"] = ""


@pytest.fixture(autouse=True)
def offline_feed(monkeypatch):
    from app.market.symbol_master import symbol_master

    monkeypatch.setattr(symbol_master, "ensure_loaded", AsyncMock())

@pytest.fixture
def signin():
    import uuid
    from app.market.sessions import markets

    def register(client, plan="standard"):
        name = "user_" + uuid.uuid4().hex[:10]
        result = client.post("/api/auth/register", json=dict(
            username=name, email=name + "@example.com", password="Example!2026", plan=plan))
        assert result.status_code == 201, result.text
        assert client.get("/api/market/snapshot").status_code == 200
        return markets[result.json()["user"]["id"]]
    return register
