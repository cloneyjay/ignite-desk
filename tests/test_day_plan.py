"""Day plan: kept across cycles, revised by the agent, gone the next trading day."""

from __future__ import annotations

from datetime import timedelta

from backend.ignite.agent import day_plan
from backend.ignite.agent.decision import Decision, Entry, Links, Risk
from backend.ignite.agent.engine import AgentEngine
from backend.ignite.agent.orchestrator import Orchestrator
from backend.ignite.llm.client import LLMResult
from tests.conftest import SESSION_OPEN_UTC

NOW = SESSION_OPEN_UTC


def _wait(plan: str | None) -> Decision:
    return Decision(
        symbol="XAUUSD", timeframe="M15", action="WAIT", conviction=0.3,
        thesis="no edge yet", evidence=[], failed_conditions=[],
        entry=Entry(type="market", price=0.0), risk=Risk(lots=0.0, sl=0.0, tp=0.0),
        expected_rr=0.0, invalidate_if=[], links=Links(decision_id="d1"), plan=plan,
    )


class _LLM:
    def __init__(self, decision: Decision):
        self.text = decision.model_dump_json()

    def complete(self, messages, tools=None, tool_choice="auto", **kwargs):
        return LLMResult(text=self.text, provider="fake", model="fake", latency_ms=1)


def _cycle(rt, plan):
    rt.llm = _LLM(_wait(plan))
    AgentEngine(rt, rt.config()).analyse_symbol("XAUUSD", "M15")


def test_plan_is_kept_when_a_decision_omits_it_and_replaced_when_written(rt):
    rt.config_service.update({"enabled": True, "execution_mode": "shadow"})
    rt.realised_override = 0.0
    _cycle(rt, "Bullish above 3925; buy a retest after the opening range.")
    _cycle(rt, None)
    assert day_plan.plans(rt, NOW)["XAUUSD"]["text"].startswith("Bullish above 3925")
    _cycle(rt, "Range broke down: stand aside today.")
    assert day_plan.plans(rt, NOW)["XAUUSD"]["text"] == "Range broke down: stand aside today."
    _cycle(rt, "")
    assert day_plan.plans(rt, NOW) == {}


def test_plan_belongs_to_one_trading_day(rt):
    day_plan.set_plan(rt, "XAUUSD", "fade the high", NOW)
    assert "XAUUSD" in day_plan.plans(rt, NOW)
    assert day_plan.plans(rt, NOW + timedelta(days=1)) == {}


def test_plan_is_capped(rt):
    day_plan.set_plan(rt, "XAUUSD", "x" * 5000, NOW)
    assert len(day_plan.plans(rt, NOW)["XAUUSD"]["text"]) == day_plan.MAX_CHARS


def test_context_carries_the_plan(rt):
    _, msg = Orchestrator(rt)._build_context_pack("XAUUSD", "M15", "d1")
    assert "Your day plan for XAUUSD: none yet today" in msg["content"]
    day_plan.set_plan(rt, "XAUUSD", "fade the high", NOW)
    _, msg = Orchestrator(rt)._build_context_pack("XAUUSD", "M15", "d1")
    assert "(written 10:00 New York) fade the high" in msg["content"]
