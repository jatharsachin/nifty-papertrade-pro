import asyncio
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, Request, FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.exceptions import RequestValidationError
from fastapi.staticfiles import StaticFiles

from app.auth.router import router as auth_router
from app.config import get_settings
from app.db.database import init_db
from app.auth.security import get_current_user
from app.db.database import AsyncSessionLocal
from app.db.models import User
from app.market import sessions
from app.market.ws_manager import router as market_router
from app.trading.router import router as trading_router

settings = get_settings()
STATIC_DIR = Path(__file__).resolve().parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    if settings.APP_ENV == "production":
        if not settings.PUBLIC_ORIGIN.startswith("https://") or len(settings.SECRET_KEY) < 32:
            raise RuntimeError("Configure HTTPS PUBLIC_ORIGIN and a strong SECRET_KEY")
    if settings.ENABLE_FYERS:
        from cryptography.fernet import Fernet
        from app.market.fyers_client import get_broker_key
        Fernet(get_broker_key())
    await init_db()
    cleaner = asyncio.create_task(sessions.cleanup())
    try:
        yield
    finally:
        cleaner.cancel()
        await asyncio.gather(cleaner, return_exceptions=True)
        await sessions.shutdown()


app = FastAPI(
    title=settings.APP_NAME,
    version="1.0.0",
    lifespan=lifespan,
)

@app.exception_handler(RequestValidationError)
async def validation_error(request, error):
    # Do not echo passwords, credentials or raw uploaded data in validation errors.
    return JSONResponse({"detail": [{"loc": e["loc"], "msg": e["msg"]} for e in error.errors()]}, status_code=422)


@app.middleware("http")
async def web_security(request: Request, call_next):
    origin = request.headers.get("origin")
    if request.method not in ("GET", "HEAD") and origin and origin != settings.PUBLIC_ORIGIN:
        return JSONResponse({"detail": "Invalid origin"}, status_code=403)
    response = await call_next(request)
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    return response


app.include_router(auth_router)
app.include_router(market_router)
app.include_router(trading_router)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/health")
async def health():
    return {
        "app": "papertrade-pro",
        "status": "ok",
        "mode": "fyers",
    }


@app.get("/")
async def serve_terminal():
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.get("/login")
async def serve_login():
    return FileResponse(str(STATIC_DIR / "login.html"))


@app.post("/api/auth/socket")
async def socket_ticket(owner: User = Depends(get_current_user)):
    return {"ticket": sessions.issue_ticket(owner), "origin": settings.SOCKET_ORIGIN}


@app.websocket("/ws/market")
async def ws_market(websocket: WebSocket):
    if websocket.headers.get("origin") != settings.PUBLIC_ORIGIN:
        await websocket.close(code=1008)
        return
    await websocket.accept()
    market = None
    try:
        ticket = await asyncio.wait_for(websocket.receive_text(), 10)
        uid, sid = sessions.consume_ticket(ticket)
        async with AsyncSessionLocal() as db:
            owner = await db.get(User, uid) if uid else None
            if not owner or not owner.is_active or not sid or owner.session_id != sid:
                await websocket.close(code=1008)
                return
            market = await sessions.active_market(owner)
        await market.add_client(websocket)
        deadline = time.monotonic() + 1800
        while True:
            msg = await asyncio.wait_for(websocket.receive_text(), 60)
            if time.monotonic() >= deadline:
                await websocket.close(code=1000)
                return
            market.last_use = time.monotonic()
            if msg == "ping":
                await websocket.send_json({"type": "pong"})
    except (WebSocketDisconnect, RuntimeError, asyncio.TimeoutError):
        pass
    finally:
        if market:
            market.remove_client(websocket)
