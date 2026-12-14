import asyncio
import secrets
import time
from collections import defaultdict, deque
from typing import Literal

from fastapi import Request
from pydantic import EmailStr
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.security import (
    AUTH_COOKIE_NAME,
    create_access_token,
    get_current_user,
    hash_password,
    verify_password,
)
from app.config import get_settings
from app.db.database import get_db
from app.db.models import RiskSettings, User

settings = get_settings()
router = APIRouter(prefix="/api/auth", tags=["auth"])


class RegisterRequest(BaseModel):
    username: str = Field(min_length=3, max_length=64, pattern=r"^[a-zA-Z0-9_.-]+$")
    email: EmailStr = Field(max_length=255)
    plan: Literal["standard", "pro"] = "standard"
    password: str = Field(min_length=10, max_length=128)


class LoginRequest(BaseModel):
    username_or_email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=1, max_length=128)


class UserResponse(BaseModel):
    plan: str
    id: int
    username: str
    email: str
    virtual_capital: float
    available_margin: float
    blocked_margin: float
    realized_pnl: float
    total_charges: float


_attempts = defaultdict(deque)


def throttle(request: Request):
    now = time.monotonic()
    key = (request.client.host if request.client else "unknown", request.url.path)
    if len(_attempts) > 5000:
        for k in list(_attempts):
            if _attempts[k][-1] < now - 60:
                del _attempts[k]
    hits = _attempts[key]
    while hits and hits[0] < now - 60:
        hits.popleft()
    if len(hits) >= 20:
        raise HTTPException(429, "Too many attempts. Try again in one minute.")
    hits.append(now)


def _set_auth_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=AUTH_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        secure=settings.APP_ENV == "production",
        max_age=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        path="/",
    )


@router.post("/register", status_code=status.HTTP_201_CREATED)
async def register(
    body: RegisterRequest,
    response: Response,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    throttle(request)
    if not body.password.strip() or len(body.password.encode("utf-8")) > 72:
        raise HTTPException(status_code=422, detail="Use a nonblank password of at most 72 bytes")
    existing = await db.execute(
        select(User).where(
            or_(func.lower(User.username) == body.username.lower(), User.email == body.email.lower())
        )
    )
    if existing.scalars().first():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Username or email already registered",
        )

    user = User(
        username=body.username.lower(),
        plan=body.plan,
        session_id=secrets.token_hex(24),
        email=body.email.lower(),
        password_hash=await asyncio.to_thread(hash_password, body.password),
        virtual_capital=settings.DEFAULT_VIRTUAL_CAPITAL,
        available_margin=settings.DEFAULT_VIRTUAL_CAPITAL,
        blocked_margin=0.0,
        realized_pnl=0.0,
        total_charges=0.0,
    )
    db.add(user)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "Username or email already registered") from exc

    risk = RiskSettings(
        user_id=user.id,
        daily_max_loss=settings.DEFAULT_DAILY_MAX_LOSS,
        auto_exit_on_max_loss=True,
        kill_switch_triggered=False,
        max_open_lots=50,
    )
    db.add(risk)
    await db.commit()
    await db.refresh(user)

    token = create_access_token(user.id, user.username, user.session_id)
    _set_auth_cookie(response, token)

    return {
        "access_token": token,
        "token_type": "bearer",
        "user": UserResponse(
            id=user.id,
            plan=user.plan,
            username=user.username,
            email=user.email,
            virtual_capital=round(user.virtual_capital, 2),
            available_margin=round(user.available_margin, 2),
            blocked_margin=round(user.blocked_margin, 2),
            realized_pnl=round(user.realized_pnl, 2),
            total_charges=round(user.total_charges, 2),
        ),
    }


@router.post("/login")
async def login(
    body: LoginRequest,
    response: Response,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    throttle(request)
    if len(body.password.encode("utf-8")) > 72:
        raise HTTPException(401, "Invalid credentials")
    ident = body.username_or_email.strip()
    result = await db.execute(
        select(User).where(
            or_(func.lower(User.username) == ident.lower(), User.email == ident.lower())
        )
    )
    user = result.scalars().first()
    if not user or not user.is_active or not await asyncio.to_thread(verify_password, body.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
        )

    user.session_id = secrets.token_hex(24)
    await db.commit()
    from app.market.sessions import disconnect
    await disconnect(user.id)
    token = create_access_token(user.id, user.username, user.session_id)
    _set_auth_cookie(response, token)

    return {
        "access_token": token,
        "token_type": "bearer",
        "user": UserResponse(
            id=user.id,
            plan=user.plan,
            username=user.username,
            email=user.email,
            virtual_capital=round(user.virtual_capital, 2),
            available_margin=round(user.available_margin, 2),
            blocked_margin=round(user.blocked_margin, 2),
            realized_pnl=round(user.realized_pnl, 2),
            total_charges=round(user.total_charges, 2),
        ),
    }


@router.post("/logout")
async def logout(response: Response, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    from app.market.sessions import disconnect
    user.session_id = None
    await db.commit()
    await disconnect(user.id)
    response.delete_cookie(key=AUTH_COOKIE_NAME, path="/")
    return {"status": "logged_out"}


@router.get("/me", response_model=UserResponse)
async def me(current_user: User = Depends(get_current_user)):
    return UserResponse(
        id=current_user.id,
        plan=current_user.plan,
        username=current_user.username,
        email=current_user.email,
        virtual_capital=round(current_user.virtual_capital, 2),
        available_margin=round(current_user.available_margin, 2),
        blocked_margin=round(current_user.blocked_margin, 2),
        realized_pnl=round(current_user.realized_pnl, 2),
        total_charges=round(current_user.total_charges, 2),
    )
