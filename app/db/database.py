from pathlib import Path
from typing import AsyncGenerator

from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app.config import get_settings

settings = get_settings()


def _ensure_sqlite_dir(db_url: str) -> None:
    if db_url.startswith("sqlite"):
        # Extract path after ///
        parts = db_url.split("///", 1)
        if len(parts) == 2 and parts[1] != ":memory:":
            db_path = Path(parts[1])
            db_path.parent.mkdir(parents=True, exist_ok=True)


_ensure_sqlite_dir(settings.DATABASE_URL)

engine = create_async_engine(
    settings.DATABASE_URL,
    echo=False,
    future=True,
    pool_pre_ping=True,
)

if settings.DATABASE_URL.startswith("sqlite"):
    @event.listens_for(engine.sync_engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.execute("PRAGMA synchronous=NORMAL;")
        cursor.execute("PRAGMA foreign_keys=ON;")
        cursor.execute("PRAGMA busy_timeout=5000;")
        cursor.close()


AsyncSessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)


class Base(DeclarativeBase):
    pass


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with AsyncSessionLocal() as session:
        try:
            yield session
        finally:
            await session.close()


async def init_db() -> None:
    # Import models so metadata is registered before create_all
    from app.db import models  # noqa: F401
    from sqlalchemy import text

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        if settings.DATABASE_URL.startswith("sqlite"):
            migrations = [
                ("users", "plan", "VARCHAR(12) NOT NULL DEFAULT 'standard'"),
                ("users", "session_id", "VARCHAR(64)"),
                ("users", "replay_owner_id", "INTEGER"),
                ("risk_settings", "commodity_close", "VARCHAR(5) NOT NULL DEFAULT '23:15'"),
                ("risk_settings", "currency_close", "VARCHAR(5) NOT NULL DEFAULT '16:45'"),
                ("orders", "sl_price", "FLOAT"),
                ("orders", "target_price", "FLOAT"),
                ("orders", "tsl_offset", "FLOAT"),
                ("orders", "scale_out_enabled", "BOOLEAN"),
                ("positions", "entry_fees", "FLOAT NOT NULL DEFAULT 0"),
                ("risk_settings", "reset_at", "DATETIME"),
                ("orders", "oco_group_id", "VARCHAR(64)"),
                ("positions", "scale_out_enabled", "BOOLEAN NOT NULL DEFAULT 0"),
                ("positions", "scale_out_done", "BOOLEAN NOT NULL DEFAULT 0"),
                ("risk_settings", "use_bid_ask_fill", "BOOLEAN NOT NULL DEFAULT 0"),
                ("risk_settings", "slippage_pct", "FLOAT NOT NULL DEFAULT 0.0"),
                ("risk_settings", "auto_scale_out", "BOOLEAN NOT NULL DEFAULT 0"),
                ("risk_settings", "auto_square_off_time", "VARCHAR(10) NOT NULL DEFAULT '15:15'"),
                ("risk_settings", "daily_profit_lock", "FLOAT NOT NULL DEFAULT 0.0"),
                ("risk_settings", "max_trades_per_day", "INTEGER NOT NULL DEFAULT 50"),
                ("risk_settings", "cooldown_minutes", "INTEGER NOT NULL DEFAULT 0"),
                ("risk_settings", "last_loss_at", "DATETIME"),
            ]
            for table, col, col_def in migrations:
                res = await conn.execute(text(f"PRAGMA table_info({table});"))
                existing_cols = {row[1] for row in res.fetchall()}
                if col not in existing_cols:
                    await conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {col_def};"))

        elif engine.dialect.name == "postgresql":
            for statement in (
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS plan VARCHAR(12) NOT NULL DEFAULT 'standard'",
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS session_id VARCHAR(64)",
                "ALTER TABLE fyers_app_config ALTER COLUMN secret_id TYPE TEXT",
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS replay_owner_id INTEGER",
                "ALTER TABLE risk_settings ADD COLUMN IF NOT EXISTS commodity_close VARCHAR(5) NOT NULL DEFAULT '23:15'",
                "ALTER TABLE risk_settings ADD COLUMN IF NOT EXISTS currency_close VARCHAR(5) NOT NULL DEFAULT '16:45'",
            ):
                await conn.execute(text(statement))
            for table in ("orders", "positions", "trade_history"):
                if await conn.scalar(text(
                    "SELECT 1 FROM information_schema.columns WHERE table_schema=current_schema() "
                    "AND table_name=:table AND column_name='strike' AND data_type='integer'"
                ), {"table": table}):
                    await conn.execute(text(f"ALTER TABLE {table} ALTER COLUMN strike TYPE DOUBLE PRECISION"))
