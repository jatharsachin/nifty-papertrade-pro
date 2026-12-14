from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    plan: Mapped[str] = mapped_column(String(12), default="standard", server_default="standard")
    session_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    replay_owner_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    virtual_capital: Mapped[float] = mapped_column(Float, nullable=False, default=1_000_000.0)
    available_margin: Mapped[float] = mapped_column(Float, nullable=False, default=1_000_000.0)
    blocked_margin: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    realized_pnl: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    total_charges: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    fyers_token: Mapped[Optional["FyersToken"]] = relationship(
        back_populates="user", uselist=False, cascade="all, delete-orphan"
    )
    fyers_config: Mapped[Optional["FyersAppConfig"]] = relationship(
        back_populates="user", uselist=False, cascade="all, delete-orphan"
    )
    risk_settings: Mapped[Optional["RiskSettings"]] = relationship(
        back_populates="user", uselist=False, cascade="all, delete-orphan"
    )
    master_settings: Mapped[Optional["MasterSettings"]] = relationship(
        back_populates="user", uselist=False, cascade="all, delete-orphan"
    )


class MasterSettings(Base):
    __tablename__ = "master_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True)
    custom_virtual_capital: Mapped[float] = mapped_column(Float, nullable=False, default=1_000_000.0)
    option_sell_margin_per_lot: Mapped[float] = mapped_column(Float, nullable=False, default=125_000.0)
    hedge_margin_benefit_pct: Mapped[float] = mapped_column(Float, nullable=False, default=55.0)
    buy_margin_multiplier: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    brokerage_per_order: Mapped[float] = mapped_column(Float, nullable=False, default=20.0)
    reset_pin: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    user: Mapped["User"] = relationship(back_populates="master_settings")


class FyersAppConfig(Base):
    __tablename__ = "fyers_app_config"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True)
    app_id: Mapped[str] = mapped_column(String(128), nullable=False)
    secret_id: Mapped[str] = mapped_column(Text, nullable=False)
    redirect_uri: Mapped[str] = mapped_column(String(512), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    user: Mapped["User"] = relationship(back_populates="fyers_config")


class FyersToken(Base):
    __tablename__ = "fyers_tokens"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True)
    access_token: Mapped[str] = mapped_column(Text, nullable=False)
    refresh_token: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    user: Mapped["User"] = relationship(back_populates="fyers_token")


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        Index("ix_orders_user_status", "user_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    strike: Mapped[float] = mapped_column(Float, nullable=False)
    option_type: Mapped[str] = mapped_column(String(4), nullable=False)  # CE | PE | EQ | FUT
    expiry: Mapped[str] = mapped_column(String(20), nullable=False)
    side: Mapped[str] = mapped_column(String(4), nullable=False)  # BUY | SELL
    order_type: Mapped[str] = mapped_column(String(12), nullable=False)  # MARKET | LIMIT | SL | TSL
    qty: Mapped[int] = mapped_column(Integer, nullable=False)
    lots: Mapped[int] = mapped_column(Integer, nullable=False)
    price: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    trigger_price: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    trail_offset: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    trail_peak_price: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    filled_price: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="PENDING"
    )  # PENDING | OPEN | FILLED | CANCELLED | REJECTED
    rejection_reason: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    margin_blocked: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    charges: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    parent_position_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    oco_group_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    sl_price: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    target_price: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    tsl_offset: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    scale_out_enabled: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    filled_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class Position(Base):
    __tablename__ = "positions"
    __table_args__ = (
        Index("ix_positions_user_open", "user_id", "is_open"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    strike: Mapped[float] = mapped_column(Float, nullable=False)
    option_type: Mapped[str] = mapped_column(String(4), nullable=False)  # CE | PE | EQ | FUT
    expiry: Mapped[str] = mapped_column(String(20), nullable=False)
    side: Mapped[str] = mapped_column(String(4), nullable=False)  # BUY | SELL
    qty: Mapped[int] = mapped_column(Integer, nullable=False)
    lots: Mapped[int] = mapped_column(Integer, nullable=False)
    avg_price: Mapped[float] = mapped_column(Float, nullable=False)
    last_price: Mapped[float] = mapped_column(Float, nullable=False)
    realized_pnl: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    margin_blocked: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    sl_price: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    target_price: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    tsl_offset: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    tsl_peak_price: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    scale_out_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    scale_out_done: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_open: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    entry_fees: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    closed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class TradeHistory(Base):
    __tablename__ = "trade_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    position_id: Mapped[int] = mapped_column(Integer, nullable=False)
    order_id: Mapped[int] = mapped_column(Integer, nullable=False)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    strike: Mapped[float] = mapped_column(Float, nullable=False)
    option_type: Mapped[str] = mapped_column(String(4), nullable=False)
    expiry: Mapped[str] = mapped_column(String(20), nullable=False)
    side: Mapped[str] = mapped_column(String(4), nullable=False)  # BUY | SELL (entry side)
    qty: Mapped[int] = mapped_column(Integer, nullable=False)
    entry_price: Mapped[float] = mapped_column(Float, nullable=False)
    exit_price: Mapped[float] = mapped_column(Float, nullable=False)
    gross_pnl: Mapped[float] = mapped_column(Float, nullable=False)
    charges: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    net_pnl: Mapped[float] = mapped_column(Float, nullable=False)
    entry_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    exit_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    exit_reason: Mapped[str] = mapped_column(String(32), nullable=False, default="MANUAL")


class RiskSettings(Base):
    __tablename__ = "risk_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True)
    daily_max_loss: Mapped[float] = mapped_column(Float, nullable=False, default=25_000.0)
    auto_exit_on_max_loss: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    kill_switch_triggered: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    max_open_lots: Mapped[int] = mapped_column(Integer, nullable=False, default=50)
    use_bid_ask_fill: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    slippage_pct: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    auto_scale_out: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    commodity_close: Mapped[str] = mapped_column(String(5), default="23:15")
    currency_close: Mapped[str] = mapped_column(String(5), default="16:45")
    auto_square_off_time: Mapped[str] = mapped_column(String(10), nullable=False, default="15:15")
    daily_profit_lock: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    max_trades_per_day: Mapped[int] = mapped_column(Integer, nullable=False, default=50)
    cooldown_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_loss_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    reset_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    user: Mapped["User"] = relationship(back_populates="risk_settings")

class PriceAlert(Base):
    __tablename__ = "price_alerts"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    symbol: Mapped[str] = mapped_column(String(80), index=True)
    direction: Mapped[str] = mapped_column(String(5))
    threshold: Mapped[float] = mapped_column(Float)
    fired_price: Mapped[Optional[float]] = mapped_column(Float)
    fired_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
