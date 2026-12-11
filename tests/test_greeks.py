import math

from app.market.greeks import (
    black_scholes_price,
    calculate_greeks,
    calculate_pcr,
    format_nifty_option_symbol,
    get_atm_strike,
    implied_volatility,
    is_valid_price,
    round_to_tick,
)


def test_tick_rounding_and_price_guards():
    assert round_to_tick(102.33) == 102.35
    assert round_to_tick(102.31) == 102.3
    assert is_valid_price(100.0) is True
    assert is_valid_price(0.0) is False
    assert is_valid_price(-5.0) is False
    assert is_valid_price(None) is False
    assert is_valid_price(float("nan")) is False
    assert is_valid_price(float("inf")) is False


def test_atm_and_symbol_normalization():
    assert get_atm_strike(24338.5, step=50) == 24350
    assert get_atm_strike(24312.0, step=50) == 24300
    sym = format_nifty_option_symbol("2026-12-17", 24350, "CE")
    assert sym == "NSE:NIFTY26121724350CE"


def test_black_scholes_and_iv_recovery():
    spot = 24350.0
    strike = 24350.0
    t = 7 / 365.0
    sigma = 0.16
    ce_px = black_scholes_price(spot, strike, t, 0.065, sigma, "CE")
    pe_px = black_scholes_price(spot, strike, t, 0.065, sigma, "PE")
    assert ce_px > 100.0
    assert pe_px > 100.0

    iv_ce = implied_volatility(ce_px, spot, strike, t, "CE")
    assert math.isclose(iv_ce, sigma, abs_tol=0.005)


def test_greeks_signs_and_pcr():
    g_ce = calculate_greeks(24350.0, 24350.0, 7 / 365.0, "CE", sigma=0.15)
    g_pe = calculate_greeks(24350.0, 24350.0, 7 / 365.0, "PE", sigma=0.15)
    assert 0.4 < g_ce.delta < 0.65
    assert -0.65 < g_pe.delta < -0.35
    assert g_ce.theta < 0
    assert g_pe.theta < 0
    assert g_ce.gamma > 0
    assert g_ce.vega > 0
    assert calculate_pcr(1500000, 1000000) == 1.5
    assert calculate_pcr(1000, 0) == 0.0
