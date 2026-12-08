"""Tests for position status lifecycle and events."""

from __future__ import annotations

import pytest

from backend.ignite.agent.position_manager import (
    PositionManager,
    PositionAction,
)


def _add_position(rt, ticket="12345", symbol="XAUUSD", side="buy", volume=0.03, sl=3920.0, tp=3950.0):
    rt.mcp.positions.append({
        "position_id": ticket,
        "symbol": symbol,
        "action": side,
        "volume": volume,
        "price_open": 3930.0,
        "price_last": 3930.0,
        "sl": sl,
        "tp": tp,
        "comment": "ignite agent",
        "create_time": "2026-01-01T00:00:00",
        "update_time": "2026-01-01T00:00:00",
    })


def test_apply_action_close_routes_through_gateway(rt):

    _add_position(rt, ticket="12345")
    rt.store.upsert_agent_position(_create_position_dict(ticket="12345"))
    mgr = PositionManager(rt, rt.config())

    mgr._apply_action(PositionAction(type="CLOSE", ticket="12345", reason="SESSION_END"))

    calls = rt.mcp.called("trade_close_single_position")
    assert calls and calls[-1]["position_ticket"] == "12345"
    assert rt.store.agent_position("12345")["status"] == "closed"
    audits = rt.store.get_audit_log(limit=5)
    assert any(a["action"] == "position_close" and a["result"] == "ok" for a in audits)


def _create_position_dict(ticket="12345", symbol="XAUUSD", side="BUY", entry=3930.0, volume=0.01, sl=3920.0, tp=3950.0, status="open"):
    return {
        "ticket": ticket,
        "symbol": symbol,
        "side": side,
        "entry_price": entry,
        "volume": volume,
        "sl": sl,
        "tp": tp,
        "opened_at": "2026-01-01T00:00:00Z",
        "managed_by_agent": 1,
        "trail_sl": sl,
        "scale_in_count": 0,
        "scale_out_count": 0,
        "max_favourable_atr": 0.0,
        "max_adverse_atr": 0.0,
        "last_managed_at": "2026-01-01T00:00:00Z",
        "closed_at": None,
        "close_reason": None,
        "realised_pnl": None,
        "r_multiple": None,
        "status": status,
    }


def test_position_status_transitions(rt):
    # New position from gateway
    rt.store.upsert_agent_position(_create_position_dict(status="pending"))
    pos = rt.store.agent_position("12345")
    assert pos["status"] == "pending"
    
    # After protection confirmed
    rt.store.upsert_agent_position(_create_position_dict(status="protected"))
    pos = rt.store.agent_position("12345")
    assert pos["status"] == "protected"
    
    # After trailing
    rt.store.upsert_agent_position(_create_position_dict(status="trailing"))
    pos = rt.store.agent_position("12345")
    assert pos["status"] == "trailing"
    
    # After scale-out
    rt.store.upsert_agent_position(_create_position_dict(status="partial"))
    pos = rt.store.agent_position("12345")
    assert pos["status"] == "partial"
    
    # After close
    rt.store.close_agent_position("12345", "AGENT_EXIT", 45.0, 1.0)
    pos = rt.store.agent_position("12345")
    assert pos["status"] == "closed"
