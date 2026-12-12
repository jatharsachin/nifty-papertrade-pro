from dataclasses import dataclass

from app.config import get_settings
from app.market.greeks import round_currency

settings = get_settings()


@dataclass(frozen=True)
class ChargesBreakdown:
    brokerage: float
    stt: float
    exchange_txn: float
    sebi_fee: float
    stamp_duty: float
    gst: float
    total: float


def calculate_charges(
    side: str,
    price: float,
    qty: int,
    brokerage_per_order: float | None = None,
) -> ChargesBreakdown:
    turnover = max(0.0, float(price) * int(qty))
    brk = brokerage_per_order if brokerage_per_order is not None else settings.BROKERAGE_PER_ORDER
    brokerage = brk if turnover > 0 else 0.0
    exchange_txn = turnover * settings.EXCHANGE_TXN_RATE
    sebi_fee = turnover * settings.SEBI_TURNOVER_RATE
    stt = turnover * settings.STT_SELL_RATE if side.upper() == "SELL" else 0.0
    stamp_duty = turnover * settings.STAMP_DUTY_BUY_RATE if side.upper() == "BUY" else 0.0
    gst = (brokerage + exchange_txn + sebi_fee) * settings.GST_RATE
    total = brokerage + stt + exchange_txn + sebi_fee + stamp_duty + gst

    return ChargesBreakdown(
        brokerage=round_currency(brokerage),
        stt=round_currency(stt),
        exchange_txn=round_currency(exchange_txn),
        sebi_fee=round_currency(sebi_fee),
        stamp_duty=round_currency(stamp_duty),
        gst=round_currency(gst),
        total=round_currency(total),
    )


def calculate_required_margin(
    side: str,
    price: float,
    lots: int,
    lot_size: int | None = None,
    has_hedge: bool = False,
    sell_margin_per_lot: float | None = None,
    hedge_benefit_pct: float | None = None,
    buy_multiplier: float = 1.0,
    instrument: str = "CE",
) -> float:
    ls = lot_size if lot_size is not None else settings.NIFTY_LOT_SIZE
    qty = int(lots) * ls
    if instrument in {"EQ", "FUT"}:
        fraction = settings.FUTURES_MARGIN_FRACTION if instrument == "FUT" else 1.0
        return round_currency(price * qty * fraction)
    if side.upper() == "BUY":
        return round_currency(max(0.0, float(price)) * qty * max(0.1, float(buy_multiplier)))

    per_lot = sell_margin_per_lot if sell_margin_per_lot is not None else settings.OPTION_SELL_MARGIN_PER_LOT
    benefit = (hedge_benefit_pct / 100.0) if hedge_benefit_pct is not None else settings.HEDGE_MARGIN_BENEFIT_PCT
    base_sell_margin = per_lot * int(lots)
    if has_hedge:
        base_sell_margin *= max(0.05, 1.0 - benefit)
    return round_currency(base_sell_margin)
