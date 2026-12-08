from backend.ignite.analysis.risk import SymbolSpec, size_lots

XAU = SymbolSpec(
    symbol="XAUUSD",
    digits=2,
    point=0.01,
    contract_size=100.0,
    tick_value=0.1,
    volume_min=0.01,
    volume_max=100.0,
    volume_step=0.01,
    stops_level=0,
)


def test_size_lots_floors_to_the_step_and_never_rounds_up_to_the_minimum():
    assert size_lots(15.0, 15.0, XAU) == 0.01
    assert size_lots(29.99, 15.0, XAU) == 0.01
    assert size_lots(30.0, 15.0, XAU) == 0.02
    assert size_lots(1.0, 15.0, XAU) == 0.0  # 0.01 lots would risk 15 USD
    assert size_lots(15.0, 0.0, XAU) == 0.0
    assert size_lots(0.0, 15.0, XAU) == 0.0


def test_size_lots_caps_at_the_broker_maximum():
    assert size_lots(10_000_000.0, 1.0, XAU) == XAU.volume_max


def test_risk_evaluate_tool_measures_from_the_live_price(rt):
    """Was: stop distance measured from 0, so 0.01 lot of gold 'risked' ~$3,900."""
    import asyncio

    from backend.ignite.agent.tools import ToolRegistry

    bid, ask = rt.quote("XAUUSD")
    contract = rt.spec("XAUUSD").contract_size
    equity = float(rt.account()["equity"])
    args = {"symbol": "XAUUSD", "side": "buy", "lots": 0.01, "sl": ask - 5.0, "tp": ask + 10.0}
    out = asyncio.run(ToolRegistry().get("risk_evaluate").handler(rt, args))
    assert out["risk_usd"] == round(5.0 * 0.01 * contract, 2)
    assert out["risk_pct"] == round(out["risk_usd"] / equity, 6)
