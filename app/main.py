from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.auth.router import router as auth_router
from app.config import get_settings
from app.db.database import init_db
from app.market.ws_manager import market_manager, router as market_router
from app.trading.order_engine import order_engine
from app.trading.books import monitor
from app.trading.router import router as trading_router

settings = get_settings()
STATIC_DIR = Path(__file__).resolve().parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    market_manager.register_tick_listener(monitor.on_ticks)
    market_manager.register_tick_listener(order_engine.on_ticks)
    await market_manager.start()
    try:
        yield
    finally:
        await market_manager.stop()


app = FastAPI(
    title=settings.APP_NAME,
    version="1.0.0",
    lifespan=lifespan,
)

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
        "mode": market_manager.mode,
        "stale": market_manager.is_stale(),
    }


@app.get("/")
async def serve_terminal():
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.get("/login")
async def serve_login():
    return FileResponse(str(STATIC_DIR / "login.html"))


@app.websocket("/ws/market")
async def ws_market(websocket: WebSocket):
    await market_manager.add_client(websocket)
    try:
        while True:
            # Keep connection alive; ignore or handle ping messages
            msg = await websocket.receive_text()
            if msg == "ping":
                await websocket.send_json({"type": "pong"})
    except WebSocketDisconnect:
        market_manager.remove_client(websocket)
    except Exception:
        market_manager.remove_client(websocket)
