# NIFTY 50 Options Paper Trading Web Application — Architecture & Build Plan

> **Repository:** https://github.com/jatharsachin/nifty-papertrade-pro  
> **Mode:** 100% Paper Trading Simulation using **Real-Time Fyers API v3** (No mock/simulation ticks)

---

## 1. Architecture Overview
- **Backend:** FastAPI + Uvicorn + Async SQLAlchemy + SQLite WAL (`data/papertrade.db`)
- **Market Data:** Fyers API v3 (`fyersModel` Option Chain & Intraday History + `FyersDataSocket` live WebSocket ticks)
- **Quant / Greeks:** Pure-Python Black-Scholes IV (Newton-Raphson + bisection fallback), Delta, Gamma, Theta, Vega, PCR, `0.05` tick rounding
- **Paper Execution Engine:** Per-user `asyncio.Lock` atomic execution for `MARKET`, `LIMIT`, `SL`, `TSL`, position-level SL/Target/TSL, Option Buying/Selling margin with hedge benefit, simulated brokerage/STT/GST/exchange charges, Daily Max Loss kill-switch, and 1-click Exit All
- **Frontend:** `100vh` Pro Trading App Shell (Left Icon Rail, TradingView Lightweight Charts with real-time ticking candles, Full-Width Option Chain with OI bars & tick-flash, Persistent Right Order Ticket, Trade Journal + CSV Export, Database Storage Inspector, and In-App Fyers API Setup Modal)

---

## 2. Completed Phases

- [x] **Phase 1: Foundation & Database**
  - `requirements.txt`, `.env.example`, `Dockerfile`, `pytest.ini`, `.gitignore`
  - `app/config.py` (Pydantic v2 settings; configurable lot size, strike step, tick size, margins, charges)
  - `app/db/database.py` (Async SQLAlchemy engine with SQLite WAL mode)
  - `app/db/models.py` (`User`, `FyersAppConfig`, `FyersToken`, `Order`, `Position`, `TradeHistory`, `RiskSettings`)

- [x] **Phase 2: Auth & Local Bypass**
  - `app/auth/security.py` (`bcrypt` + JWT helpers; auto-creates `local_trader` so terminal opens directly without temporary login friction)
  - `app/auth/router.py` (`/api/auth/register`, `/api/auth/login`, `/api/auth/logout`, `/api/auth/me`)

- [x] **Phase 3: Real-Time Fyers API v3 & Greeks**
  - `app/market/greeks.py` (Black-Scholes IV, Greeks, PCR, `0.05` tick rounding, `NaN`/zero/null price guards)
  - `app/market/fyers_client.py` (GUI/DB Fyers credentials management, OAuth token exchange/persistence, `optionchain()`, `history()`)
  - `app/market/ws_manager.py` (Live `FyersDataSocket` + Option Chain sync + `/ws/market` broadcast; zero mock data)

- [x] **Phase 4: Paper Order Engine, Margin & Risk**
  - `app/trading/margin_engine.py` (Option Buying `LTP * Qty` vs. Option Selling margin with hedge benefit, full Indian F&O charges)
  - `app/trading/order_engine.py` (Atomic `MARKET`/`LIMIT`/`SL`/`TSL` fills & tick-triggered position SL/Target/TSL)
  - `app/trading/risk_manager.py` (Daily Max Loss kill-switch & 1-click Exit All)
  - `app/trading/router.py` (Orders, Positions, Portfolio, Risk, Journal, CSV export, `/api/trading/storage-info`)

- [x] **Phase 5: FastAPI Entry & Lifespan**
  - `app/main.py` (Lifespan DB init, Fyers feed startup, tick-to-order listener, `/health`, `/ws/market`, static mount)

- [x] **Phase 6: `100vh` Modern Pro UI & Zero-CMD Launchers**
  - `app/static/index.html`, `app/static/css/styles.css`, `app/static/js/{api,ws,chart,option_chain,order_panel,positions,journal,app}.js`
  - Silent Windows GUI launchers: `NIFTY_PaperTrade_Pro.vbs`, `Stop_PaperTrade.vbs`, `Open_Terminal.url`, `Launch_Browser.html`

- [x] **Phase 7: Testing & GitHub**
  - `tests/{test_greeks,test_margin,test_order_engine,test_api}.py` (9/9 passing via `pytest`)
  - Pushed to public GitHub repo `jatharsachin/nifty-papertrade-pro`

---

## 3. Suggested Review Checklist for External Reviewer
1. **Concurrency & Atomicity:** Review `app/trading/order_engine.py` (`_user_locks`, `_execute_fill`, `on_ticks`) for race conditions between concurrent WebSocket ticks and REST exits.
2. **Fyers WebSocket & Rate Limits:** Review `app/market/ws_manager.py` (`_option_chain_loop` polling interval + `FyersDataSocket` reconnect/resubscribe handling).
3. **Margin & Charges Accuracy:** Review `app/trading/margin_engine.py` against NSE NIFTY F&O brokerage/STT/stamp-duty rules.
4. **Security Before Production:** Re-enable mandatory auth in `app/auth/security.py` and `app/main.py`, encrypt `FyersAppConfig.secret_id` / `FyersToken.access_token` at rest, and set a strong `SECRET_KEY` in `.env`.

---

## 4. Incremental Pro Upgrade Plan (Pending Approval)

### Upgrade Phase A — Execution Hardening, Slippage, OCO & Basket Orders
- **Thread-Safety (`app/market/ws_manager.py`):** Replace `loop.call_soon_threadsafe(lambda m=message: asyncio.create_task(...))` with `asyncio.run_coroutine_threadsafe(self._handle_ws_tick(message), self._loop)` for thread-safe Fyers background-thread dispatch.
- **Bid/Ask & Slippage Simulation (`app/db/models.py`, `app/trading/order_engine.py`, `app/trading/router.py`):** Add backward-compatible columns/settings for `use_bid_ask_fill` and `slippage_pct` (rounded to `0.05` tick size).
- **Linked OCO / Bracket Orders (`app/db/models.py`, `app/trading/order_engine.py`):** Add `oco_group_id` on `Order` so hitting either Target or SL automatically cancels its paired leg.
- **Auto Scale-Out & Multi-Leg Basket Orders (`app/trading/order_engine.py`, `app/trading/router.py`, `app/static/`):** Staged profit booking (e.g., `+25%` book `50%` & move SL to cost) + 2–4 leg Basket Builder with combined hedge margin preview.

### Upgrade Phase B — Scalping, Option Chain Metrics & Risk Guards
- **Quick Lot Presets & `Esc` Cancel-All (`app/static/index.html`, `app/static/js/app.js`):** Keep existing `1L/2L/5L/10L` presets; bind `Esc` (or `Shift+Esc` when modal closed) to cancel all open pending orders.
- **ATM Combined Straddle & India VIX Strip (`app/market/ws_manager.py`, `app/static/index.html`, `app/static/js/app.js`):** Add live `ATM CE + PE` straddle premium and India VIX in the top KPI strip.
- **Inline `+5 / -5` SL/Target Nudge & `50%` Partial Exit (`app/static/js/positions.js`):** Add 1-click `+5`/`-5` SL/Target nudge buttons and `50%` partial exit directly on each open position row.
- **Hard Risk Guards (`app/db/models.py`, `app/trading/risk_manager.py`, `app/trading/router.py`):** Add Intraday Auto Square-Off (`15:15 IST`), Daily Profit Lock, Max Trades/Day cap, Post-Loss Cooldown Timer, and confirmation dialog on Reset Virtual Capital.

### Upgrade Phase C — Charts, Payoff Graph & Optional Off-Market Replay
- **VWAP & Supertrend Overlays (`app/static/js/chart.js`):** Complement existing `1x`/`2x`/`3x` dual/tri-view charts + EMA 9/21 with toggleable VWAP and Supertrend overlays.
- **Live Multi-Leg Payoff Graph (`app/static/index.html`, `app/static/js/payoff.js`):** Interactive payoff curve showing Max Profit, Max Loss, and Breakeven points for open positions / basket legs.
- **Optional Off-Market Replay Mode (`app/market/replay_feed.py`, `app/market/ws_manager.py`):** Explicit toggleable `1x–10x` Replay Mode using historical candles/ticks for after-hours SL/TSL/OCO testing, keeping Live Fyers as default.

### Upgrade Phase D — Feed Health, Rate-Limit Safety & Audio Alerts
- **Stale-Tick Guard & Rate-Limit Cadence (`app/market/ws_manager.py`, `app/config.py`):** Set `STALE_TICK_THRESHOLD_SEC=5.0` during market hours, pause automated triggers while stale, and adjust Option Chain REST polling to `6.0s` (5–10s safe Fyers cadence).
- **Token Expiry UX (`app/static/js/app.js`):** Explicit `"Fyers Token Expired — Reconnect"` banner state.
- **Web Audio Alerts (`app/static/js/audio.js`):** Toggleable Web Audio API chimes for Order Filled, SL Hit, Target Hit, and Kill-Switch triggered.
