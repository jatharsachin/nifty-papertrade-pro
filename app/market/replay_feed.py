import math
import random
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any

from app.config import get_settings
from app.market.greeks import (
    black_scholes_price,
    calculate_greeks,
    calculate_pcr,
    format_nifty_option_symbol,
    get_atm_strike,
    round_to_tick,
)

settings = get_settings()


class ReplayMarketFeed:
    """Optional Off-Market / Weekend Replay Simulator (1x-10x speed) for testing SL/TSL/OCO/Scale-Out."""

    def __init__(self, initial_spot: float = 25900.0) -> None:
        self.spot_price: float = initial_spot
        self.prev_close: float = initial_spot - 40.0
        self.speed: int = 1
        today = datetime.now(timezone.utc).date()
        days_ahead = (3 - today.weekday()) % 7
        self.expiry: str = (today + timedelta(days=days_ahead)).isoformat()

    def next_snapshot(self) -> dict[str, Any]:
        step_scale = math.sqrt(max(1, self.speed))
        self.spot_price = round_to_tick(self.spot_price + random.gauss(0.0, 3.5 * step_scale))
        atm = get_atm_strike(self.spot_price, step=50)
        t_years = 4.0 / 365.0
        rows = []
        ticks: dict[str, dict[str, Any]] = {}

        spot_tick = {
            "symbol": "NSE:NIFTY50-INDEX",
            "ltp": self.spot_price,
            "prev_close": self.prev_close,
            "change": round(self.spot_price - self.prev_close, 2),
            "change_pct": round(((self.spot_price - self.prev_close) / self.prev_close) * 100.0, 2),
        }
        ticks["NSE:NIFTY50-INDEX"] = spot_tick

        total_ce_oi = 0
        total_pe_oi = 0
        atm_straddle = 0.0

        for i in range(-10, 11):
            strike = atm + i * 50
            iv = 0.14 + 0.5 * (((strike - self.spot_price) / self.spot_price) ** 2)
            ce_sym = format_nifty_option_symbol(self.expiry, strike, "CE")
            pe_sym = format_nifty_option_symbol(self.expiry, strike, "PE")

            ce_ltp = max(0.05, round_to_tick(black_scholes_price(self.spot_price, strike, t_years, 0.065, iv, "CE")))
            pe_ltp = max(0.05, round_to_tick(black_scholes_price(self.spot_price, strike, t_years, 0.065, iv, "PE")))
            g_ce = calculate_greeks(self.spot_price, strike, t_years, "CE", sigma=iv)
            g_pe = calculate_greeks(self.spot_price, strike, t_years, "PE", sigma=iv)

            ce_oi = int(1_500_000 * math.exp(-0.08 * (i ** 2))) + 200_000
            pe_oi = int(1_650_000 * math.exp(-0.08 * (i ** 2))) + 200_000
            total_ce_oi += ce_oi
            total_pe_oi += pe_oi

            if strike == atm:
                atm_straddle = round(ce_ltp + pe_ltp, 2)

            ce_tick = {
                "symbol": ce_sym, "strike": strike, "option_type": "CE", "expiry": self.expiry,
                "ltp": ce_ltp, "bid": max(0.05, round_to_tick(ce_ltp - 0.10)), "ask": round_to_tick(ce_ltp + 0.10),
                "oi": ce_oi, "oi_change": random.randint(-50000, 120000), "volume": ce_oi * 2,
                "iv": g_ce.iv, "delta": g_ce.delta, "gamma": g_ce.gamma, "theta": g_ce.theta, "vega": g_ce.vega,
            }
            pe_tick = {
                "symbol": pe_sym, "strike": strike, "option_type": "PE", "expiry": self.expiry,
                "ltp": pe_ltp, "bid": max(0.05, round_to_tick(pe_ltp - 0.10)), "ask": round_to_tick(pe_ltp + 0.10),
                "oi": pe_oi, "oi_change": random.randint(-50000, 120000), "volume": pe_oi * 2,
                "iv": g_pe.iv, "delta": g_pe.delta, "gamma": g_pe.gamma, "theta": g_pe.theta, "vega": g_pe.vega,
            }
            ticks[ce_sym] = ce_tick
            ticks[pe_sym] = pe_tick
            rows.append({"strike": strike, "is_atm": strike == atm, "CE": ce_tick, "PE": pe_tick})

        return {
            "timestamp": time.time(),
            "mode": "replay",
            "configured": True,
            "connected": True,
            "stale": False,
            "error": None,
            "underlying": "NSE:NIFTY50-INDEX",
            "query_symbol": "NSE:NIFTY50-INDEX",
            "lot_size": settings.NIFTY_LOT_SIZE,
            "expiry": self.expiry,
            "expiry_ts": self.expiry,
            "expiries": [{"date": self.expiry, "expiry": self.expiry}],
            "atm_strike": atm,
            "atm_straddle": atm_straddle,
            "india_vix": round(14.2 + random.uniform(-0.15, 0.15), 2),
            "pcr": calculate_pcr(total_pe_oi, total_ce_oi),
            "total_ce_oi": total_ce_oi,
            "total_pe_oi": total_pe_oi,
            "spot": spot_tick,
            "chain": rows,
            "ticks": ticks,
        }
