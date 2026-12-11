import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Literal, Optional

from app.config import get_settings

settings = get_settings()

INV_SQRT_2PI = 1.0 / math.sqrt(2.0 * math.pi)


def norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def norm_pdf(x: float) -> float:
    return INV_SQRT_2PI * math.exp(-0.5 * x * x)


def is_valid_price(price: Optional[float]) -> bool:
    if price is None:
        return False
    try:
        val = float(price)
        return math.isfinite(val) and val > 0.0
    except (TypeError, ValueError):
        return False


def round_to_tick(price: float, tick_size: Optional[float] = None) -> float:
    tick = tick_size if tick_size is not None else settings.TICK_SIZE
    if tick <= 0:
        return round(price, 2)
    return round(round(price / tick) * tick, 2)


def round_currency(value: float) -> float:
    return round(float(value), 2)


def get_atm_strike(spot: float, step: Optional[int] = None) -> int:
    s = step if step is not None else settings.NIFTY_STRIKE_STEP
    return int(round(spot / s) * s)


def get_upcoming_expiries(count: int = 4, ref_date: Optional[date] = None) -> list[str]:
    """Return upcoming Thursday weekly NIFTY expiries in YYYY-MM-DD format."""
    today = ref_date or datetime.now(timezone.utc).date()
    days_ahead = (3 - today.weekday()) % 7  # Thursday == 3
    first_expiry = today + timedelta(days=days_ahead)
    return [(first_expiry + timedelta(weeks=i)).isoformat() for i in range(count)]


def format_nifty_option_symbol(expiry: str, strike: int, option_type: Literal["CE", "PE"]) -> str:
    """Normalize NIFTY option symbol, e.g. NSE:NIFTY26121724350CE."""
    dt = date.fromisoformat(expiry)
    yy = dt.strftime("%y")
    mm = dt.strftime("%m")
    dd = dt.strftime("%d")
    return f"NSE:NIFTY{yy}{mm}{dd}{strike}{option_type}"


@dataclass(frozen=True)
class OptionGreeks:
    iv: float      # Percentage, e.g. 14.5
    delta: float   # -1 to +1
    gamma: float
    theta: float   # Daily decay in INR
    vega: float    # Per 1% IV change


def black_scholes_price(
    spot: float,
    strike: float,
    t_years: float,
    rate: float,
    sigma: float,
    option_type: Literal["CE", "PE"],
) -> float:
    if t_years <= 1e-6 or sigma <= 1e-6:
        intrinsic = max(0.0, spot - strike) if option_type == "CE" else max(0.0, strike - spot)
        return intrinsic

    sqrt_t = math.sqrt(t_years)
    d1 = (math.log(spot / strike) + (rate + 0.5 * sigma * sigma) * t_years) / (sigma * sqrt_t)
    d2 = d1 - sigma * sqrt_t

    if option_type == "CE":
        return spot * norm_cdf(d1) - strike * math.exp(-rate * t_years) * norm_cdf(d2)
    return strike * math.exp(-rate * t_years) * norm_cdf(-d2) - spot * norm_cdf(-d1)


def implied_volatility(
    market_price: float,
    spot: float,
    strike: float,
    t_years: float,
    option_type: Literal["CE", "PE"],
    rate: float = 0.065,
) -> float:
    """Calculate annualized IV (as decimal, e.g. 0.14) using Newton-Raphson with bisection fallback."""
    if market_price <= 0 or spot <= 0 or strike <= 0 or t_years <= 1e-6:
        return 0.15

    intrinsic = max(0.0, spot - strike) if option_type == "CE" else max(0.0, strike - spot)
    if market_price <= intrinsic + 0.01:
        return 0.10

    sigma = 0.18
    for _ in range(30):
        price = black_scholes_price(spot, strike, t_years, rate, sigma, option_type)
        diff = price - market_price
        if abs(diff) < 1e-4:
            return max(0.03, min(sigma, 2.5))
        sqrt_t = math.sqrt(t_years)
        d1 = (math.log(spot / strike) + (rate + 0.5 * sigma * sigma) * t_years) / (sigma * sqrt_t)
        vega = spot * norm_pdf(d1) * sqrt_t
        if vega < 1e-6:
            break
        sigma -= diff / vega
        if sigma <= 0.01 or sigma > 3.0:
            break

    # Bisection fallback
    low, high = 0.02, 2.5
    for _ in range(35):
        mid = 0.5 * (low + high)
        price = black_scholes_price(spot, strike, t_years, rate, mid, option_type)
        if price > market_price:
            high = mid
        else:
            low = mid
        if high - low < 1e-4:
            break
    return max(0.03, min(0.5 * (low + high), 2.5))


def calculate_greeks(
    spot: float,
    strike: float,
    t_years: float,
    option_type: Literal["CE", "PE"],
    sigma: Optional[float] = None,
    market_price: Optional[float] = None,
    rate: float = 0.065,
) -> OptionGreeks:
    t = max(t_years, 1.0 / (365.0 * 24.0))  # floor at 1 hour
    if sigma is None:
        if market_price is not None and market_price > 0:
            sigma = implied_volatility(market_price, spot, strike, t, option_type, rate)
        else:
            sigma = 0.15

    sqrt_t = math.sqrt(t)
    d1 = (math.log(spot / strike) + (rate + 0.5 * sigma * sigma) * t) / (sigma * sqrt_t)
    d2 = d1 - sigma * sqrt_t
    pdf_d1 = norm_pdf(d1)

    if option_type == "CE":
        delta = norm_cdf(d1)
        theta_annual = (
            -(spot * pdf_d1 * sigma) / (2.0 * sqrt_t)
            - rate * strike * math.exp(-rate * t) * norm_cdf(d2)
        )
    else:
        delta = norm_cdf(d1) - 1.0
        theta_annual = (
            -(spot * pdf_d1 * sigma) / (2.0 * sqrt_t)
            + rate * strike * math.exp(-rate * t) * norm_cdf(-d2)
        )

    gamma = pdf_d1 / (spot * sigma * sqrt_t)
    theta_daily = theta_annual / 365.0
    vega_pct = (spot * pdf_d1 * sqrt_t) / 100.0

    return OptionGreeks(
        iv=round(sigma * 100.0, 2),
        delta=round(delta, 4),
        gamma=round(gamma, 6),
        theta=round(theta_daily, 2),
        vega=round(vega_pct, 2),
    )


def calculate_pcr(total_pe_oi: int, total_ce_oi: int) -> float:
    if total_ce_oi <= 0:
        return 0.0
    return round(total_pe_oi / total_ce_oi, 2)
