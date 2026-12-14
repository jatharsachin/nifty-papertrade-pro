import secrets
from pydantic import Field
from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    APP_NAME: str = "PaperTrade Web"
    APP_ENV: str = "development"
    HOST: str = "0.0.0.0"
    PORT: int = 8000
    SECRET_KEY: str = Field(default_factory=lambda: secrets.token_urlsafe(48))
    PUBLIC_ORIGIN: str = "http://127.0.0.1:8000"
    BROKER_KEY: str = ""
    SOCKET_ORIGIN: str = ""
    ENABLE_FYERS: bool = True
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 1440

    DATABASE_URL: str = "sqlite+aiosqlite:///./data/papertrade.db"

    # NIFTY Domain Config (Never hardcode in modules; always read from settings)
    NIFTY_LOT_SIZE: int = 75
    NIFTY_STRIKE_STEP: int = 50
    TICK_SIZE: float = 0.05
    DEFAULT_VIRTUAL_CAPITAL: float = 1_000_000.00
    DEFAULT_DAILY_MAX_LOSS: float = 25_000.00

    # Paper Margin & Charges
    FUTURES_MARGIN_FRACTION: float = 0.15
    OPTION_SELL_MARGIN_PER_LOT: float = 125_000.00
    HEDGE_MARGIN_BENEFIT_PCT: float = 0.55
    BROKERAGE_PER_ORDER: float = 20.00
    STT_SELL_RATE: float = 0.001
    EXCHANGE_TXN_RATE: float = 0.0003503
    GST_RATE: float = 0.18
    SEBI_TURNOVER_RATE: float = 0.000001
    STAMP_DUTY_BUY_RATE: float = 0.00003

    # Market Feed Config (Real-time Fyers API v3 default + optional Replay Mode)
    MARKET_FEED_MODE: str = "fyers"
    STALE_TICK_THRESHOLD_SEC: float = 5.0
    OPTION_CHAIN_POLL_SEC: float = 6.0

    # Fyers API v3 Config
    FYERS_APP_ID: str = ""
    FYERS_SECRET_ID: str = ""
    FYERS_REDIRECT_URI: str = "http://127.0.0.1:8000/api/market/fyers/callback"


@lru_cache
def get_settings() -> Settings:
    return Settings()
