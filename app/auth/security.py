from datetime import datetime, timedelta, timezone
from typing import Optional

import bcrypt
import secrets
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.database import get_db
from app.db.models import User

settings = get_settings()
bearer_scheme = HTTPBearer(auto_error=False)

AUTH_COOKIE_NAME = "papertrade_session"


def hash_password(password: str) -> str:
    salt = bcrypt.gensalt(rounds=12)
    return bcrypt.hashpw(password.encode("utf-8"), salt).decode("utf-8")


def verify_password(plain_password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(
            plain_password.encode("utf-8"),
            password_hash.encode("utf-8"),
        )
    except Exception:
        return False


def create_access_token(user_id: int, username: str) -> str:
    expire = datetime.now(timezone.utc) + timedelta(
        minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES
    )
    payload = {
        "sub": str(user_id),
        "username": username,
        "exp": expire,
    }
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


def decode_access_token(token: str) -> Optional[dict]:
    try:
        return jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
    except JWTError:
        return None


def extract_token_from_request(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = None,
) -> Optional[str]:
    if credentials and credentials.credentials:
        return credentials.credentials
    cookie_token = request.cookies.get(AUTH_COOKIE_NAME)
    if cookie_token:
        return cookie_token
    return None


async def get_or_create_default_user(db: AsyncSession) -> User:
    from app.db.models import RiskSettings

    result = await db.execute(select(User).where(User.replay_owner_id.is_(None)).order_by(User.id.asc()))
    user = result.scalars().first()
    if user:
        return user

    user = User(
        username="local_trader",
        email="trader@local.papertrade",
        password_hash=hash_password(secrets.token_urlsafe(32)),
        virtual_capital=settings.DEFAULT_VIRTUAL_CAPITAL,
        available_margin=settings.DEFAULT_VIRTUAL_CAPITAL,
        blocked_margin=0.0,
        realized_pnl=0.0,
        total_charges=0.0,
    )
    db.add(user)
    await db.flush()
    db.add(
        RiskSettings(
            user_id=user.id,
            daily_max_loss=settings.DEFAULT_DAILY_MAX_LOSS,
            auto_exit_on_max_loss=True,
            kill_switch_triggered=False,
            max_open_lots=50,
        )
    )
    await db.commit()
    await db.refresh(user)
    return user


async def get_current_user(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> User:
    token = extract_token_from_request(request, credentials)
    if token:
        payload = decode_access_token(token)
        if payload and "sub" in payload:
            try:
                user_id = int(payload["sub"])
                result = await db.execute(select(User).where(User.id == user_id))
                user = result.scalar_one_or_none()
                if user and user.is_active:
                    return user
            except (ValueError, TypeError):
                pass
    if token or "authorization" in request.headers or settings.APP_ENV == "production":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Please sign in again")
    return await get_or_create_default_user(db)
