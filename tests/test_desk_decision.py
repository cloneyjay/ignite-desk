"""The dashboard's Analyse runs the LLM, not a rule.

Kronos measures; the same LLM harness decides in operator mode (read and
prepare tools only); a proposed entry waits for the operator's confirmation and
the order links back to the journaled decision.
"""

from __future__ import annotations

import asyncio

from backend.ignite.agent.decision import Decision, Entry, Links, Risk
from backend.ignite.agent.engine import AgentEngine, act_on_decision
from backend.ignite.agent.orchestrator import Orchestrator
from backend.ignite.agent.tools import ToolRegistry, permission_allowed
from backend.ignite.api.serializers import analysis_payload
from backend.ignite.services.execution import create_draft
from tests.test_execution import seed_analysis


def _proposal(rt, analysis_id: str, *, replay: bool = True) -> Decision:
    draft = create_draft(
        rt, analysis_id=analysis_id, side="buy", lots=0.01,
        reference_price=3930.13, sl=3920.0, tp=3950.0,
    )
    if replay:
        rt.store.save_replay(draft["id"], {"target_first": 0.5})
    return Decision(
        symbol="XAUUSD", timeframe="M15", action="LONG", conviction=0.6,
        thesis="t", evidence=["e"], failed_conditions=[],
        entry=Entry(type="market", price=3930.13),
        risk=Risk(lots=0.01, sl=3920.0, tp=3950.0), expected_rr=2.0,
        invalidate_if=["i"],
        links=Links(analysis_id=analysis_id, draft_id=draft["id"], decision_id="dec-desk"),
    )


def test_operator_runs_may_read_and_prepare_but_never_execute():
    for mode, kill, autonomy in (("shadow", True, 0), ("autonomous", False, 2)):
        assert permission_allowed("read", mode, kill, autonomy, operator=True)
        assert permission_allowed("prepare", mode, kill, autonomy, operator=True)
        assert not permission_allowed("execute", mode, kill, autonomy, operator=True)


def test_operator_orchestrator_can_draft_under_the_default_config(rt):
    """Default desk config (prepare, autonomy 0): the cycle cannot draft, the
    dashboard run can, and neither gets an execute tool."""
    rt.config_service.update({"operating_mode": "prepare", "autonomy_level": 0})
    cycle = {t.name for t in Orchestrator(rt)._tools()}
    desk = Orchestrator(rt, operator=True)._tools()
    assert "draft_create" not in cycle
    assert "draft_create" in {t.name for t in desk}
    assert all(t.permission != "execute" for t in desk)


def test_dashboard_proposal_is_journaled_never_sent(rt):
    """Even in autonomous live mode with a valid draft and replay."""
    rt.config_service.update({"enabled": True, "autonomy_level": 2})
    analysis_id = seed_analysis(rt, "a-desk".ljust(32, "0"))
    decision = _proposal(rt, analysis_id)
    executed, error, _, _ = act_on_decision(
        rt, decision, meta={"model": "m"}, source="dashboard", execute=False
    )
    assert executed is False and error.startswith("proposed")
    assert not rt.mcp.called("trade_send_market_order")
    row = rt.store.decision_for_analysis(analysis_id)
    assert row["id"] == "dec-desk" and row["attribution"]["source"] == "dashboard"


def test_dashboard_proposal_without_replay_says_so(rt):
    analysis_id = seed_analysis(rt, "a-norep".ljust(32, "0"))
    decision = _proposal(rt, analysis_id, replay=False)
    _, error, _, _ = act_on_decision(
        rt, decision, meta={}, source="dashboard", execute=False
    )
    assert error.startswith("no_plan_replay")


def test_confirmed_proposal_links_the_order_to_the_decision(rt, client):
    analysis_id = seed_analysis(rt, "a-link".ljust(32, "0"))
    decision = _proposal(rt, analysis_id)
    act_on_decision(rt, decision, meta={}, source="dashboard", execute=False)
    draft_id = decision.links.draft_id

    token = client.post(f"/api/drafts/{draft_id}/confirm", json={"confirm": True}).json()["token"]
    out = client.post(f"/api/drafts/{draft_id}/execute", json={"confirm": True, "token": token})
    assert out.status_code == 200, out.text
    assert out.json()["order"]["id"] == "dec-desk"
    row = rt.store.decision_for_analysis(analysis_id)
    assert row["executed"] and row["execution_error"] is None


def test_analyse_symbol_in_operator_mode_links_the_analysis(rt, monkeypatch):
    analysis_id = seed_analysis(rt, "a-op".ljust(32, "0"))
    seen = {}

    def fake_run_cycle(self, symbol, timeframe, wake=None, analysis_id=None):
        seen["operator"], seen["analysis_id"] = self.operator, analysis_id
        self.last_run = {"provider": "fake", "model": "fake-model"}
        return Decision(
            symbol=symbol, timeframe=timeframe, action="NO_TRADE", conviction=0.2,
            thesis="no edge after spread", evidence=["p_up 0.52"], failed_conditions=[],
            entry=Entry(type="market", price=3930.13), risk=Risk(lots=0.0, sl=0.0, tp=0.0),
            expected_rr=0.0, invalidate_if=[],
            links=Links(analysis_id=None, draft_id=None, decision_id="dec-op"),
        )

    monkeypatch.setattr(Orchestrator, "run_cycle", fake_run_cycle)
    AgentEngine(rt, rt.config()).analyse_symbol("XAUUSD", "M15", operator_analysis_id=analysis_id)
    assert seen == {"operator": True, "analysis_id": analysis_id}

    payload = analysis_payload(rt, rt.store.get_analysis(analysis_id), include_paths=False)
    assert payload["decision"]["id"] == "dec-op"
    assert payload["decision"]["thesis"] == "no edge after spread"
    assert payload["forecast"]["p_up"] == 0.8
    assert "signal" not in payload


def test_knowledge_tool_lists_reviewed_cards_and_renders_one(rt):
    tool = ToolRegistry().get("knowledge_cards")
    index = asyncio.run(tool.handler(rt, {}))["cards"]
    assert index, "the desk ships reviewed cards"
    card = asyncio.run(tool.handler(rt, {"id": index[0]["id"]}))
    assert card["body"] and "{{" not in card["body"]
    assert "error" in asyncio.run(tool.handler(rt, {"id": "nope"}))
