import asyncio
from pathlib import Path
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import delete
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import FyersAppConfig, FyersToken

settings = get_settings()

NIFTY_SPOT_SYMBOL = "NSE:NIFTY50-INDEX"
_LOCAL_KEY_PATH = Path("data/.broker_key")


def get_broker_key() -> str:
    if settings.BROKER_KEY:
        return settings.BROKER_KEY
    if settings.APP_ENV == "production":
        raise RuntimeError("Configure a persistent BROKER_KEY for FYERS")
    if _LOCAL_KEY_PATH.exists():
        key = _LOCAL_KEY_PATH.read_text(encoding="utf-8").strip()
        if key:
            return key
    _LOCAL_KEY_PATH.parent.mkdir(parents=True, exist_ok=True)
    key = Fernet.generate_key().decode()
    _LOCAL_KEY_PATH.write_text(key, encoding="utf-8")
    return key


def seal(value):
    return "v1:" + Fernet(get_broker_key()).encrypt(value.encode()).decode()


def unseal(value):
    return Fernet(get_broker_key()).decrypt(value[3:].encode()).decode()


class FyersClientService:
    """Manages Fyers API v3 OAuth flow, GUI/DB credentials, token persistence,
    Option Chain, and History REST queries. Secrets are never exposed to client JS.
    """

    def __init__(self) -> None:
        self._runtime_app_id = self._runtime_secret_id = ""
        self._runtime_redirect_uri = settings.PUBLIC_ORIGIN + "/api/market/fyers/callback"

    def is_configured(self) -> bool:
        return bool(self._runtime_app_id and self._runtime_secret_id)

    def get_app_id(self) -> str:
        return self._runtime_app_id

    async def load_credentials_for_user(self, db: AsyncSession, user_id: int):
        cfg = await db.scalar(select(FyersAppConfig).where(FyersAppConfig.user_id == user_id))
        if settings.ENABLE_FYERS and cfg and cfg.secret_id and cfg.redirect_uri == self._runtime_redirect_uri:
            if not cfg.secret_id.startswith("v1:"):
                # Upgrade only the signed-in owner's legacy app key. Require fresh OAuth.
                cfg.secret_id = seal(cfg.secret_id)
                await db.execute(delete(FyersToken).where(FyersToken.user_id == user_id))
                await db.commit()
            try:
                self._runtime_secret_id = unseal(cfg.secret_id)
                self._runtime_app_id = cfg.app_id
            except InvalidToken:
                self._runtime_app_id = self._runtime_secret_id = ""
        else:
            self._runtime_app_id = self._runtime_secret_id = ""
        return self._runtime_app_id, self._runtime_secret_id, self._runtime_redirect_uri

    async def save_app_config(
        self, db: AsyncSession, user_id: int, app_id: str, secret_id: str, redirect_uri: str
    ) -> None:
        res = await db.execute(select(FyersAppConfig).where(FyersAppConfig.user_id == user_id))
        cfg = res.scalar_one_or_none()
        if cfg:
            cfg.app_id = app_id.strip()
            cfg.secret_id = seal(secret_id.strip())
            cfg.redirect_uri = redirect_uri.strip()
        else:
            cfg = FyersAppConfig(
                user_id=user_id,
                app_id=app_id.strip(),
                secret_id=seal(secret_id.strip()),
                redirect_uri=redirect_uri.strip(),
            )
            db.add(cfg)
        await db.execute(delete(FyersToken).where(FyersToken.user_id == user_id))
        await db.commit()
        self._runtime_app_id = app_id.strip()
        self._runtime_secret_id = secret_id.strip()
        self._runtime_redirect_uri = redirect_uri.strip()

    def get_model(self, access_token: str):
        from fyers_apiv3 import fyersModel

        return fyersModel.FyersModel(
            client_id=self._runtime_app_id,
            is_async=False,
            token=access_token,
            log_path="",
        )

    def generate_auth_url(self, state: str = "papertrade") -> Optional[str]:
        if not self.is_configured():
            return None
        try:
            from fyers_apiv3 import fyersModel

            session = fyersModel.SessionModel(
                client_id=self._runtime_app_id,
                secret_key=self._runtime_secret_id,
                redirect_uri=self._runtime_redirect_uri,
                response_type="code",
                grant_type="authorization_code",
                state=state,
            )
            return session.generate_authcode()
        except Exception:
            return None

    async def exchange_auth_code(
        self, db: AsyncSession, user_id: int, auth_code: str
    ) -> dict[str, Any]:
        app_id, secret_id, redirect_uri = await self.load_credentials_for_user(db, user_id)
        if not app_id or not secret_id:
            return {"ok": False, "error": "Fyers App ID / Secret ID not configured"}
        try:
            from fyers_apiv3 import fyersModel

            session = fyersModel.SessionModel(
                client_id=app_id,
                secret_key=secret_id,
                redirect_uri=redirect_uri,
                response_type="code",
                grant_type="authorization_code",
            )
            session.set_token(auth_code)
            resp = await asyncio.to_thread(session.generate_token)
            if resp.get("s") != "ok" or not resp.get("access_token"):
                return {"ok": False, "error": resp.get("message", "Token exchange failed")}

            access_token = resp["access_token"]
            refresh_token = None
            expires_at = datetime.now(timezone.utc) + timedelta(hours=18)

            existing = await db.execute(
                select(FyersToken).where(FyersToken.user_id == user_id)
            )
            row = existing.scalar_one_or_none()
            if row:
                row.access_token = seal(access_token)
                row.refresh_token = refresh_token
                row.expires_at = expires_at
            else:
                row = FyersToken(
                    user_id=user_id,
                    access_token=seal(access_token),
                    refresh_token=refresh_token,
                    expires_at=expires_at,
                )
                db.add(row)
            await db.commit()
            return {"ok": True, "access_token": access_token, "expires_at": expires_at.isoformat()}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    async def get_token_status(self, db: AsyncSession, user_id: int) -> dict[str, Any]:
        app_id, secret_id, redirect_uri = await self.load_credentials_for_user(db, user_id)
        configured = bool(app_id and secret_id)
        masked_id = f"{app_id[:4]}****" if len(app_id) > 4 else ("****" if app_id else "")

        result = await db.execute(
            select(FyersToken).where(FyersToken.user_id == user_id)
        )
        row = result.scalar_one_or_none()
        if not row or not configured or not row.access_token.startswith("v1:"):
            return {
                "configured": configured,
                "app_id_masked": masked_id,
                "redirect_uri": redirect_uri,
                "connected": False,
                "expired": False,
                "expires_at": None,
            }
        now = datetime.now(timezone.utc)
        expires_at = row.expires_at
        if expires_at and expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        expired = bool(expires_at and now >= expires_at)
        return {
            "configured": configured,
            "app_id_masked": masked_id,
            "redirect_uri": redirect_uri,
            "connected": not expired,
            "expired": expired,
            "expires_at": expires_at.isoformat() if expires_at else None,
        }

    async def get_active_access_token(self, db: AsyncSession, user_id: int) -> Optional[str]:
        await self.load_credentials_for_user(db, user_id)
        result = await db.execute(
            select(FyersToken).where(FyersToken.user_id == user_id)
        )
        row = result.scalar_one_or_none()
        if not row or not self.is_configured() or not row.access_token.startswith("v1:"):
            return None
        now = datetime.now(timezone.utc)
        expires_at = row.expires_at
        if expires_at and expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at and now >= expires_at:
            return None
        try:
            return unseal(row.access_token)
        except InvalidToken:
            return None

    def fetch_option_chain_sync(
        self,
        access_token: str,
        symbol: str = NIFTY_SPOT_SYMBOL,
        strike_count: int = 15,
        timestamp: str = "",
    ) -> dict[str, Any]:
        fyers = self.get_model(access_token)
        payload = {
            "symbol": symbol,
            "strikecount": strike_count,
            "timestamp": timestamp,
        }
        return fyers.optionchain(data=payload)

    def fetch_history_sync(
        self, access_token: str, symbol: str, resolution: str = "1", days: int = 3
    ) -> list[dict[str, Any]]:
        fyers = self.get_model(access_token)
        now_dt = datetime.now(timezone.utc)
        from_dt = now_dt - timedelta(days=days)
        payload = {
            "symbol": symbol,
            "resolution": resolution,
            "date_format": "0",
            "range_from": str(int(from_dt.timestamp())),
            "range_to": str(int(now_dt.timestamp())),
            "cont_flag": "1",
        }
        resp = fyers.history(data=payload)
        if resp.get("s") != "ok":
            return []
        candles = resp.get("candles") or []
        return [
            {
                "time": int(c[0]),
                "open": float(c[1]),
                "high": float(c[2]),
                "low": float(c[3]),
                "close": float(c[4]),
                "volume": float(c[5] or 0) if len(c) > 5 else 0,
            }
            for c in candles
            if len(c) >= 5
        ]
