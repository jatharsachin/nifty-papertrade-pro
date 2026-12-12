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
    from app.market.ws_manager import market_manager

    monkeypatch.setattr(symbol_master, "ensure_loaded", AsyncMock())
    monkeypatch.setattr(market_manager, "latest_ticks", {})
    monkeypatch.setattr(market_manager, "latest_snapshot", market_manager._disconnected_snapshot())
