"""Phase 1 execution core: one side convention, one guarded send path, real outcomes.

Every test here failed before the fix it covers (see each docstring).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from backend.ignite.agent.decision import Decision, Entry, Links, Risk
from backend.ignite.agent.engine import validate_entry
from backend.ignite.agent.position_manager import PositionManager
from backend.ignite.services.execution import (
    ExecutionError,
    create_draft,
    execute_draft,
    execute_draft_autonomous,
)
from tests.test_execution import seed_draft, token_for


def _enable_agent(rt, **extra):
    rt.config_service.update({"enabled": True, "autonomy_level": 2, **extra})


def _llm_draft(rt, side="buy", lots=0.01, sl=3920.0, tp=3950.0):
    analysis_id, _ = seed_draft(rt)
    return create_draft(
        rt,
        analysis_id=analysis_id,
        side=side,
        lots=lots,
        reference_price=3930.13,
        sl=sl,
        tp=tp,
    )


def _decision(action: str, draft_id: str, lots=0.01, sl=3920.0, tp=3950.0) -> Decision:
    return Decision(
        symbol="XAUUSD",
        timeframe="M15",
        action=action,
        conviction=0.7,
        thesis="t",
        evidence=[],
        failed_conditions=[],
        entry=Entry(type="market", price=3930.13),
        risk=Risk(lots=lots, sl=sl, tp=tp),
        expected_rr=2.0,
        invalidate_if=[],
        links=Links(analysis_id=None, draft_id=draft_id, decision_id="dec-1"),
    )


# ------------------------------------------------------------------ side


def test_llm_buy_draft_is_stored_long_and_executes(rt):
    """Was: create_draft stored 'buy', execute raised bad_side."""
    _enable_agent(rt)
    draft = _llm_draft(rt, side="buy")
    assert draft["side"] == "long"
    result = execute_draft_autonomous(rt, draft["id"], decision_id="dec-1")
    assert result["state"] == "filled"
    sent = rt.mcp.called("trade_send_market_order")
    assert len(sent) == 1 and sent[0]["type"] == "buy"


def test_engine_accepts_long_draft_for_long_decision(rt):
    """Was: engine compared 'long' against 'buy' and called it a mismatch."""
    draft = _llm_draft(rt, side="buy")
    rt.store.save_replay(draft["id"], {"target_first": 0.5})
    assert validate_entry(rt, _decision("LONG", draft["id"])) is None
    assert validate_entry(rt, _decision("SHORT", draft["id"])) is not None


# ------------------------------------------------------------- one send path


def test_agent_entry_blocked_in_shadow_execution_mode(rt):
    """Was: execution_mode=shadow was never checked on the send path."""
    _enable_agent(rt)
    rt.config_service.update({"execution_mode": "shadow"})
    draft = _llm_draft(rt)
    with pytest.raises(ExecutionError) as exc:
        execute_draft_autonomous(rt, draft["id"], decision_id="dec-1")
    assert exc.value.code == "shadow_mode"
    assert not rt.mcp.called("trade_send_market_order")


def test_entry_above_per_trade_risk_cap_is_rejected(rt):
    """Was: an LLM draft of any size was sent if margin allowed it."""
    _enable_agent(rt)
    # 1 lot x 100 oz x ~10 USD stop = ~1000 USD on 3000 equity (33%).
    draft = _llm_draft(rt, lots=1.0)
    with pytest.raises(ExecutionError) as exc:
        execute_draft_autonomous(rt, draft["id"], decision_id="dec-1")
    assert exc.value.code == "risk_pct"
    assert not rt.mcp.called("trade_send_market_order")
    assert rt.store.get_draft(draft["id"])["state"] == "draft"


def test_operator_ui_trade_allowed_outside_autonomous_mode(rt):
    """The operator's confirmed trade is theirs: mode ladder applies to the agent."""
    rt.config_service.update({"operating_mode": "prepare", "execution_mode": "shadow"})
    _, draft_id = seed_draft(rt)
    result = execute_draft(rt, draft_id, confirm=True, token=token_for(rt, draft_id))
    assert result["state"] == "filled"


def test_unprotected_fill_is_flattened_on_the_real_path(rt):
    """Was: execute_draft never checked that the fill carried SL/TP."""
    rt.mcp.drop_sl_tp = True
    _, draft_id = seed_draft(rt)
    with pytest.raises(ExecutionError) as exc:
        execute_draft(rt, draft_id, confirm=True, token=token_for(rt, draft_id))
    assert exc.value.code == "protection_failed"
    assert rt.mcp.called("trade_close_single_position")
    assert rt.store.get_draft(draft_id)["state"] == "failed"


def test_cycle_llm_cannot_place_orders_mid_loop(rt):
    """Entries come only from a journaled decision, matched against its draft:
    the shared registry has no tool that sends an entry."""
    from backend.ignite.agent.orchestrator import Orchestrator

    _enable_agent(rt)
    orch = Orchestrator(rt)
    names = {t.name for t in orch._tools()}
    assert not names & {"execution_place_order", "trade_decide"}
    result = orch._execute_tool("trade_decide", {"draft_id": "x"}, "dec-1")
    assert "error" in result
    assert not rt.mcp.called("trade_send_market_order")


# --------------------------------------------------------------- outcomes


def _journal(rt, decision_id: str, draft_id: str) -> None:
    rt.store.insert_agent_decision(
        {
            "id": decision_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "symbol": "XAUUSD",
            "timeframe": "M15",
            "analysis_id": None,
            "signal_side": "LONG",
            "p_up": 0.6,
            "edge_atr": 0.5,
            "decision": "LONG",
            "confidence": 0.7,
            "reasoning": "t",
            "executed": True,
            "execution_error": None,
            "draft_id": draft_id,
            "attribution_json": "{}",
            "fundamental_json": "{}",
            "technical_json": "{}",
            "risk_json": "{}",
        }
    )


def test_closed_position_records_real_pnl_and_r(rt):
    """Was: link via random order id never matched, and every close wrote R=0."""
    _enable_agent(rt)
    draft = _llm_draft(rt, sl=3920.13, tp=3950.13)
    execute_draft_autonomous(rt, draft["id"], decision_id="dec-1")
    _journal(rt, "dec-1", draft["id"])
    ticket = rt.mcp.positions[0]["position_id"]

    manager = PositionManager(rt, rt.config())
    manager._sync_positions()
    row = rt.store.agent_position(ticket)
    assert row["decision_id"] == "dec-1"
    # fill 3930.13, SL 3920.13 -> 10.00 x 0.01 lot x 100 oz = 10 USD at risk
    assert row["initial_risk_usd"] == pytest.approx(10.0)

    # Broker closes the position at TP: +20 USD = +2R.
    now = datetime.now(timezone.utc)
    deal = {"symbol": "XAUUSD", "action": "buy", "volume": 0.01,
            "commission": 0.0, "swap": 0.0, "comment": "ignite"}
    rt.mcp.positions = []
    rt.mcp.closed_trades_override = [
        {**deal, "position_id": ticket, "entry": "in", "price_open": 3930.13,
         "open_time": (now - timedelta(minutes=30)).isoformat()},
        {**deal, "position_id": ticket, "entry": "out", "price_open": 3950.13,
         "open_time": now.isoformat(), "profit": 20.0},
    ]
    manager._sync_positions()

    closed = rt.store.agent_position(ticket)
    assert closed["closed_at"] is not None
    assert closed["realised_pnl"] == pytest.approx(20.0)
    assert closed["r_multiple"] == pytest.approx(2.0)
    outcomes = rt.store.agent_position_outcomes()
    assert outcomes[0]["decision_id"] == "dec-1"
    assert outcomes[0]["r_multiple"] == pytest.approx(2.0)


def test_close_without_broker_history_records_unknown_not_zero(rt):
    """An unresolvable close is unknown (NULL), never a fabricated 0R loss."""
    _enable_agent(rt)
    draft = _llm_draft(rt)
    execute_draft_autonomous(rt, draft["id"], decision_id="dec-1")
    ticket = rt.mcp.positions[0]["position_id"]
    manager = PositionManager(rt, rt.config())
    manager._sync_positions()
    rt.mcp.positions = []
    manager._sync_positions()
    closed = rt.store.agent_position(ticket)
    assert closed["closed_at"] is not None
    assert closed["r_multiple"] is None
    assert closed["realised_pnl"] is None


# ----------------------------------------------------------------- config


def test_config_api_cannot_set_execution_mode(client):
    """Was: PUT /api/agent/config skipped the promotion evidence gate."""
    response = client.put("/api/agent/config", json={"execution_mode": "live"})
    assert response.status_code == 400


def test_config_api_bounds_autonomy_level(client):
    assert client.put("/api/agent/config", json={"autonomy_level": 3}).status_code in (400, 422)
    assert client.put("/api/agent/config", json={"autonomy_level": -1}).status_code in (400, 422)
    assert client.put("/api/agent/config", json={"autonomy_level": 2}).status_code == 200


# ----------------------------------------------------------------- harness


def test_tool_budget_cut_still_answers_every_tool_call(rt):
    """Was: calls past max_tool_calls got no tool reply, which OpenAI-style
    providers reject on the follow-up request."""
    from backend.ignite.agent.llm_harness import LLMHarness
    from backend.ignite.llm.client import LLMResult, ToolCall

    seen: list[list[dict]] = []

    class BatchLLM:
        def complete(self, messages, tools=None, **kwargs):
            seen.append([dict(m) for m in messages])
            if tools:
                calls = [ToolCall(id=f"tc{i}", name="noop", arguments={}) for i in range(3)]
                return LLMResult(text="", tool_calls=calls, provider="f", model="f", latency_ms=1)
            return LLMResult(text="done", provider="f", model="f", latency_ms=1)

    from backend.ignite.agent.tools import ToolSpec

    noop = ToolSpec(
        name="noop", permission="read", description="", input_schema={},
        output_schema={}, timeout_s=1.0, handler=None,  # type: ignore[arg-type]
    )
    rt.llm = BatchLLM()
    harness = LLMHarness(
        rt, system_prompt="s", tool_specs=[noop], execute=lambda n, a: {"ok": True},
        max_steps=2, max_tool_calls=1,
    )
    result = harness.run([{"role": "user", "content": "go"}])
    assert result.exhausted is True
    final_messages = seen[-1]
    requested = {tc["id"] for m in final_messages if m.get("tool_calls") for tc in m["tool_calls"]}
    answered = {m["tool_call_id"] for m in final_messages if m.get("role") == "tool"}
    assert requested == answered


# ----------------------------------------------------------- chat entries


def _chat_entry_args(draft, **extra):
    return {
        "draft_id": draft["id"], "action": "LONG", "lots": draft["lots"],
        "sl": draft["sl"], "tp": draft["tp"], "conviction": 0.6,
        "thesis": "t", "evidence": ["e"], "invalidate_if": ["i"], **extra,
    }


def test_chat_entry_without_replay_is_journaled_not_sent(rt):
    """Was: chat execute tools sent a draft with no decision row and no replay."""
    from backend.ignite.agent.chat_agent import UnifiedChatAgent

    _enable_agent(rt, operating_mode="autonomous")
    draft = _llm_draft(rt)
    out = UnifiedChatAgent(rt)._trade_decide(rt, _chat_entry_args(draft))
    assert out["executed"] is False and out["detail"].startswith("no_plan_replay")
    assert not rt.mcp.called("trade_send_market_order")
    row = rt.store.agent_decisions(limit=1)[0]
    assert row["id"] == out["decision_id"] and not row["executed"]
    assert row["attribution"]["source"] == "chat"


def test_chat_entry_with_replay_goes_through_the_one_path(rt):
    from backend.ignite.agent.chat_agent import UnifiedChatAgent

    _enable_agent(rt, operating_mode="autonomous")
    draft = _llm_draft(rt)
    rt.store.save_replay(draft["id"], {"target_first": 0.5})
    out = UnifiedChatAgent(rt)._trade_decide(rt, _chat_entry_args(draft))
    assert out["executed"] is True
    assert len(rt.mcp.called("trade_send_market_order")) == 1
    assert rt.store.agent_decisions(limit=1)[0]["executed"]
    assert rt.store.order(out["decision_id"]) is not None  # orders.id = decision id


def test_chat_entry_must_restate_the_draft_risk(rt):
    from backend.ignite.agent.chat_agent import UnifiedChatAgent

    _enable_agent(rt, operating_mode="autonomous")
    draft = _llm_draft(rt)
    rt.store.save_replay(draft["id"], {"target_first": 0.5})
    out = UnifiedChatAgent(rt)._trade_decide(rt, _chat_entry_args(draft, lots=0.5))
    assert out["executed"] is False and "mismatch" in out["detail"]
    assert not rt.mcp.called("trade_send_market_order")
