from app.trading.margin_engine import calculate_charges, calculate_required_margin


def test_option_buying_and_selling_margin():
    buy_m = calculate_required_margin("BUY", 150.0, lots=2, lot_size=75)
    assert buy_m == 150.0 * 150

    sell_m = calculate_required_margin("SELL", 150.0, lots=1, lot_size=75, has_hedge=False)
    hedged_m = calculate_required_margin("SELL", 150.0, lots=1, lot_size=75, has_hedge=True)
    assert sell_m > hedged_m
    assert hedged_m == round(sell_m * 0.45, 2)


def test_charges_breakdown():
    buy_c = calculate_charges("BUY", 100.0, 75)
    sell_c = calculate_charges("SELL", 100.0, 75)
    assert buy_c.brokerage == 20.0
    assert buy_c.stt == 0.0
    assert buy_c.stamp_duty > 0.0
    assert sell_c.stt > 0.0
    assert sell_c.stamp_duty == 0.0
    assert sell_c.total > buy_c.total
