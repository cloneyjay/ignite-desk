"""Watches: the agent asks to be woken early; a watch never trades."""

from __future__ import annotations

from datetime import datetime, timezone

from backend.ignite.agent import watch as watches
from backend.ignite.agent.decision import Decision, Entry, Links, Risk, Watch
from backend.ignite.agent.engine import AgentEngine
from backend.ignite.agent.orchestrator import Orchestrator
from backend.ignite.llm.client import LLMResult
from backend.ignite.services.runtime import Runtime
from tests.conftest import SESSION_OPEN_UTC

NOW = SESSION_OPEN_UTC  # fake bid 3930.00 / ask 3930.13


def _wait(watch: Watch | None) -> Decision:
    return Decision(
        symbol="XAUUSD", timeframe="M15", action="WAIT", conviction=0.3,
        thesis="waiting for the range break", evidence=[], failed_conditions=[],
        entry=Entry(type="market", price=0.0), risk=Risk(lots=0.0, sl=0.0, tp=0.0),
        expected_rr=0.0, invalidate_if=[],
        links=Links(decision_id="d1"), watch=watch,
    )


class _LLM:
    def __init__(self, decision: Decision):
        self.text = decision.model_dump_json()
        self.messages = None

    def complete(self, messages, tools=None, tool_choice="auto", **kwargs):
        self.messages = messages
        return LLMResult(text=self.text, provider="fake", model="fake", latency_ms=1)


def test_a_level_already_crossed_is_dropped(rt):
    dropped = watches.set_watch(rt, "XAUUSD", Watch(above=3920.0, below=3900.0), NOW)
    assert "already crossed" in dropped
    assert watches.watches(rt)["XAUUSD"]["above"] is None
    assert watches.watches(rt)["XAUUSD"]["below"] == 3900.0


def test_due_only_after_the_price_crosses(rt, monkeypatch):
    monkeypatch.setattr(rt.store, "agent_decisions", lambda **kw: [])
    watches.set_watch(rt, "XAUUSD", Watch(above=3940.0, note="break"), NOW)
    assert watches.due(rt, NOW) == []
    rt.mcp.bid, rt.mcp.ask = 3941.0, 3941.13
    assert [s for s, _ in watches.due(rt, NOW)] == ["XAUUSD"]


def test_cooldown_holds_a_wake_after_a_recent_decision(rt, monkeypatch):
    recent = [{"created_at": NOW.isoformat()}]
    monkeypatch.setattr(rt.store, "agent_decisions", lambda **kw: recent)
    watches.set_watch(rt, "XAUUSD", Watch(above=3940.0), NOW)
    rt.mcp.bid, rt.mcp.ask = 3941.0, 3941.13
    assert watches.due(rt, NOW) == []


def test_cycle_decision_sets_and_clears_the_watch(rt):
    rt.config_service.update({"enabled": True, "execution_mode": "shadow"})
    rt.realised_override = 0.0
    rt.llm = _LLM(_wait(Watch(above=3945.0, note="long on a break")))
    AgentEngine(rt, rt.config()).analyse_symbol("XAUUSD", "M15")
    assert watches.watches(rt)["XAUUSD"]["above"] == 3945.0

    rt.llm = _LLM(_wait(None))
    AgentEngine(rt, rt.config()).analyse_symbol("XAUUSD", "M15")
    assert watches.watches(rt) == {}


def test_context_shows_the_watch_or_the_wake(rt):
    watches.set_watch(rt, "XAUUSD", Watch(below=3900.0, note="fade"), NOW)
    orch = Orchestrator(rt)
    _, msg = orch._build_context_pack("XAUUSD", "M15", "d1")
    assert "Your watch on this symbol: below 3900 (fade)." in msg["content"]
    _, msg = orch._build_context_pack("XAUUSD", "M15", "d1", wake="ask 3899 crossed below 3900")
    assert "Woken early by your watch: ask 3899 crossed below 3900." in msg["content"]


def test_watch_job_wakes_one_cycle_for_the_crossed_symbol(rt, monkeypatch):
    rt.config_service.update({"enabled": True})
    rt.store.set_kill_switch(False)
    monkeypatch.setattr(rt.store, "agent_decisions", lambda **kw: [])
    watches.set_watch(rt, "XAUUSD", Watch(above=3940.0), NOW)
    rt.mcp.bid, rt.mcp.ask = 3941.0, 3941.13
    runs = []
    monkeypatch.setattr(AgentEngine, "run_cycle", lambda self, wakes=None: runs.append(wakes))
    rt._watch_job()
    assert list(runs[0]) == ["XAUUSD"]
    assert watches.watches(rt) == {}  # fires once
    rt._watch_job()
    assert len(runs) == 1


def test_watch_job_waits_while_the_kill_switch_is_on(rt, monkeypatch):
    rt.config_service.update({"enabled": True})
    rt.store.set_kill_switch(True)
    watches.set_watch(rt, "XAUUSD", Watch(above=3940.0), NOW)
    rt.mcp.bid, rt.mcp.ask = 3941.0, 3941.13
    runs = []
    monkeypatch.setattr(AgentEngine, "run_cycle", lambda self, wakes=None: runs.append(wakes))
    rt._watch_job()
    assert runs == [] and "XAUUSD" in watches.watches(rt)


def test_watch_outlives_the_entry_window_while_a_position_is_open(rt, monkeypatch):
    watches.set_watch(rt, "XAUUSD", Watch(below=3920.0, note="protect the long"), NOW)
    rt.store.upsert_agent_position({
        "ticket": "1", "symbol": "XAUUSD", "side": "BUY", "entry_price": 3925.0,
        "volume": 0.01, "sl": 3915.0, "tp": 3945.0, "opened_at": NOW.isoformat(),
    })
    # 15:30 New York: entries closed, flat-by (16:30) not reached.
    monkeypatch.setattr(
        Runtime, "now_utc", lambda self: datetime(2026, 1, 6, 20, 30, tzinfo=timezone.utc)
    )
    rt._watch_job()
    assert "XAUUSD" in watches.watches(rt)


def test_watches_lapse_when_entries_close(rt, monkeypatch):
    watches.set_watch(rt, "XAUUSD", Watch(above=3940.0), NOW)
    # 16:00 New York: after last entry (15:00).
    monkeypatch.setattr(
        Runtime, "now_utc", lambda self: datetime(2026, 1, 6, 21, 0, tzinfo=timezone.utc)
    )
    rt._watch_job()
    assert watches.watches(rt) == {}
