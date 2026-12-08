"""Tests for the UnifiedChatAgent: LLM-first conversational router with MCP tools."""

from __future__ import annotations

from backend.ignite.agent.chat_agent import ChatResponse, UnifiedChatAgent


def test_unified_chat_agent_exists():
    """UnifiedChatAgent and ChatResponse can be imported."""
    assert UnifiedChatAgent is not None
    assert ChatResponse is not None


def test_chat_agent_execute_tool_fails_closed_when_execute_not_allowed(rt):
    """PRD Invariant #4: execution-time re-check of the permission gate.

    The rt fixture runs in autonomous + live, but autonomy level 0 < 2, so
    execute tools are gated out. A model that names execution_desk_execute
    anyway must get a refusal, not an execution.
    """
    from backend.ignite.llm.client import ToolCall

    agent = UnifiedChatAgent(rt)
    agent._get_tools()  # snapshot the session tool map

    result = agent._execute_tool(
        ToolCall(id="tc_1", name="execution_desk_execute", arguments={"draft_id": "d1"})
    )
    assert "not allowed" in result["error"]

    # A tool that is registered but gated out of the visible list is also refused
    result = agent._execute_tool(
        ToolCall(id="tc_2", name="execution_place_order", arguments={"draft_id": "d1"})
    )
    assert "not allowed" in result["error"]

    # Unknown tool still reports unknown
    result = agent._execute_tool(
        ToolCall(id="tc_3", name="no_such_tool", arguments={})
    )
    assert "unknown tool" in result["error"]


def test_unified_chat_agent_responds(rt):
    """UnifiedChatAgent.respond returns a ChatResponse with narrative."""
    from unittest.mock import MagicMock

    from backend.ignite.llm.client import LLMResult

    class FakeLLM:
        def complete(self, messages, tools=None, tool_choice="auto", **kwargs):
            return LLMResult(
                text="Hello! I'm Aegus, your trading assistant.",
                provider="fake",
                model="fake",
                latency_ms=1,
            )

    rt.llm = FakeLLM()  # type: ignore[method-assign]

    agent = UnifiedChatAgent(rt)
    response = agent.respond("session_1", "What is my risk?", [])

    assert isinstance(response, ChatResponse)
    assert isinstance(response.narrative, str)
    assert len(response.narrative) > 0
    assert isinstance(response.tool_calls, list)
    assert isinstance(response.structured, dict)


def test_unified_chat_agent_detects_analysis_intent(rt):
    """Market brief queries route through the LLM to analyst_assess."""
    from backend.ignite.llm.client import LLMResult, ToolCall

    class FakeLLM:
        def complete(self, messages, tools=None, tool_choice="auto", **kwargs):
            return LLMResult(
                text="",
                tool_calls=[
                    ToolCall(
                        id="tc_1",
                        name="analyst_assess",
                        arguments={"symbol": "XAUUSD", "timeframe": "M15"},
                    )
                ],
                provider="fake",
                model="fake",
                latency_ms=1,
            )

    rt.llm = FakeLLM()  # type: ignore[method-assign]
    agent = UnifiedChatAgent(rt)
    response = agent.respond("session_1", "brief me on XAUUSD price action", [])

    assert isinstance(response, ChatResponse)
    assert isinstance(response.narrative, str)
    assert len(response.tool_calls) > 0
    assert response.tool_calls[0]["name"] == "analyst_assess"


def test_unified_chat_agent_detects_outlook_intent(rt):
    """Outlook queries route through the LLM to analyst_assess."""
    from backend.ignite.llm.client import LLMResult, ToolCall

    class FakeLLM:
        def complete(self, messages, tools=None, tool_choice="auto", **kwargs):
            return LLMResult(
                text="",
                tool_calls=[
                    ToolCall(
                        id="tc_1",
                        name="analyst_assess",
                        arguments={"symbol": "XAUUSD", "timeframe": "M15"},
                    )
                ],
                provider="fake",
                model="fake",
                latency_ms=1,
            )

    rt.llm = FakeLLM()  # type: ignore[method-assign]
    agent = UnifiedChatAgent(rt)
    response = agent.respond("session_1", "what should i expect from gold this week", [])

    assert isinstance(response, ChatResponse)
    assert len(response.tool_calls) > 0
    assert response.tool_calls[0]["name"] == "analyst_assess"


def test_unified_chat_agent_identity(rt):
    """Identity questions are answered by the LLM."""
    from backend.ignite.llm.client import LLMResult

    class FakeLLM:
        def complete(self, messages, tools=None, tool_choice="auto", **kwargs):
            return LLMResult(
                text="I'm Aegus, your trading assistant.",
                provider="fake",
                model="fake",
                latency_ms=1,
            )

    rt.llm = FakeLLM()  # type: ignore[method-assign]
    agent = UnifiedChatAgent(rt)
    response = agent.respond("session_1", "who are you?", [])

    assert isinstance(response, ChatResponse)
    assert "Aegus" in response.narrative
    assert "trading" in response.narrative.lower()
    assert len(response.tool_calls) == 0


def test_unified_chat_agent_declines_non_trading(rt):
    """Non-trading queries are declined by the LLM."""
    from backend.ignite.llm.client import LLMResult

    class FakeLLM:
        def complete(self, messages, tools=None, tool_choice="auto", **kwargs):
            return LLMResult(
                text="I can only help with trading-related questions.",
                provider="fake",
                model="fake",
                latency_ms=1,
            )

    rt.llm = FakeLLM()  # type: ignore[method-assign]
    agent = UnifiedChatAgent(rt)
    response = agent.respond("session_1", "write me a python script to scrape a website", [])

    assert isinstance(response, ChatResponse)
    assert "trading" in response.narrative.lower()
    assert len(response.tool_calls) == 0


def test_no_outbound_search_tool(rt):
    """Local only (PRD Invariant 8): the only outbound call is the LLM provider."""
    agent = UnifiedChatAgent(rt)
    assert "web_search" not in [t.name for t in agent._get_tools()]


def test_desk_state_names_exact_symbols_and_modes(rt):
    """The LLM gets the broker's exact symbol names and the live gates every turn."""
    rt.store._conn.execute("DELETE FROM symbols")
    rt.store.add_symbol({
        "symbol": "XAUUSDm", "digits": 3, "point": 0.001, "contract_size": 100.0,
        "tick_value": 0.0, "volume_min": 0.01, "volume_max": 200.0,
        "volume_step": 0.01, "stops_level": 0,
    })
    state = UnifiedChatAgent(rt)._desk_state()
    assert "XAUUSDm" in state
    assert "execution mode" in state and "kill switch" in state
    assert "session:" in state

