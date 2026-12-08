"""PositionManager keeps the record true and applies only the daily-loss exit.

Stops and early exits are the LLM's: no deterministic trailing, no rule closes.
"""

from __future__ import annotations

from backend.ignite.agent.position_manager import PositionManager


def _open(rt, ticket="12345", sl=3920.0):
    rt.mcp.positions.append({
        "position_id": ticket, "symbol": "XAUUSD", "action": "buy", "volume": 0.01,
        "price_open": 3930.0, "price_last": 3930.0, "sl": sl, "tp": 3950.0,
        "comment": "ignite agent", "create_time": "2026-01-01T00:00:00",
        "update_time": "2026-01-01T00:00:00",
    })


def _enable(rt):
    rt.config_service.update({"enabled": True})
    rt.realised_override = 0.0


def test_a_profitable_position_is_left_to_the_llm(rt):
    _enable(rt)
    _open(rt)
    rt.mcp.bid, rt.mcp.ask = 3945.0, 3945.13  # well in profit
    assert PositionManager(rt, rt.config()).manage_all() == []
    assert rt.mcp.called("trade_modify_sl_tp") == []
    assert rt.mcp.called("trade_close_single_position") == []
    assert rt.store.agent_position("12345")["status"] == "open"


def test_daily_loss_limit_closes_every_position(rt):
    _enable(rt)
    _open(rt)
    rt.realised_override = -1000.0
    actions = PositionManager(rt, rt.config()).manage_all()
    assert [a.reason for a in actions] == ["DAILY_LOSS_LIMIT"]
    assert rt.mcp.called("trade_close_single_position")[-1]["position_ticket"] == "12345"
    assert rt.store.agent_position("12345")["status"] == "closed"


def test_bookkeeping_runs_with_the_kill_switch_on(rt):
    _enable(rt)
    _open(rt)
    mgr = PositionManager(rt, rt.config())
    mgr.manage_all()
    rt.set_kill_switch(True)
    rt.mcp.positions.clear()  # closed at the broker
    assert mgr.manage_all() == []
    assert rt.store.agent_position("12345")["status"] == "closed"
