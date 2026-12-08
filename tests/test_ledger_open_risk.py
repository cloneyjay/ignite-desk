"""Open risk counted by the portfolio cap: signed from entry, fail closed without a stop."""

from backend.ignite.services.ledger import position_risk_usd


def _pos(side, sl, entry=3000.0):
    return {"side": side, "price_open": entry, "sl": sl, "lots": 0.01, "contract_size": 100.0}


def test_stop_below_entry_on_a_buy_is_risk():
    assert position_risk_usd(_pos("buy", 2990.0)) == 10.0


def test_stop_past_entry_locks_profit_and_risks_nothing():
    assert position_risk_usd(_pos("buy", 3010.0)) == 0.0
    assert position_risk_usd(_pos("sell", 2990.0)) == 0.0


def test_sell_stop_above_entry_is_risk():
    assert position_risk_usd(_pos("sell", 3005.0)) == 5.0


def test_no_stop_risks_the_whole_notional():
    assert position_risk_usd(_pos("buy", 0.0)) == 3000.0
    assert position_risk_usd(_pos("sell", None)) == 3000.0
