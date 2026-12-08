"""UnifiedChatAgent: LLM-first conversational agent with full MCP tool access.

The LLM (NVIDIA NIM) is the only decision maker. It receives the user's
message with the complete tool set (market data, Kronos forecast, risk
guards, plan replay, MT5 execution) as OpenAI functions
and decides which tools to call, in what order, and how to synthesize the
results into plain English.

There is no deterministic router, no regex intent detection, and no
canned-response fallback. If the model cannot be reached the agent says so
honestly instead of inventing a market read.

The LLM invocation loop itself lives in ``LLMHarness`` so that chat messages
and scheduler ticks route through the identical harness with the identical
tool set and context budget.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from backend.ignite.agent.decision import Decision, Entry, Links, Risk
from backend.ignite.agent.engine import act_on_decision
from backend.ignite.agent.llm_harness import HarnessResult, LLMHarness
from backend.ignite.agent.tools import (
    ToolRegistry,
    ToolSpec,
    permission_allowed,
    _sanitize_for_json,
)
from backend.ignite.llm.client import LLMError, LLMUnavailable, ToolCall
from backend.ignite.services.runtime import Runtime
from backend.ignite.services.session_clock import session_line

UNREACHABLE_NARRATIVE = (
    "I can't reach the language model right now, so I can't analyse the market "
    "or give you a real answer. I won't guess without it. Check the NVIDIA NIM "
    "provider configuration (or the backup provider) and try again."
)

# Custom (non-registry) tools the chat agent offers the model.
_CUSTOM_TOOL_NAMES = {"trade_decide"}


@dataclass(frozen=True)
class ChatResponse:
    """Outcome of one chat turn."""

    narrative: str
    tool_calls: list[dict[str, Any]]
    structured: dict[str, Any]
    provider: str | None = None
    model: str | None = None


SYSTEM_PROMPT = """You are Aegus, the trader on this desk. The operator talks to you here; the same harness runs your scheduled trading cycle.

Rules:
1. Numbers come from tools. Call tools for prices, positions, account, news and forecasts; never invent or recall them.
2. Use the exact broker symbol names from the desk state below (e.g. XAUUSDm, not XAUUSD). MT5 symbol names are case-sensitive. To see every open position, call account_positions without a symbol.
3. Day trading only: nothing is held past flat-by, and entries happen only while the session line says entries are open.
4. Kronos (forecast_run / analysis_run) gives probabilities, not a verdict. plan_replay gives the odds of a draft's target vs stop by flat-by; setup_check reads opening-range and level setups on closed bars.
5. You only get the tools the current mode and autonomy allow. If one is missing, say what would have to change. To enter, run plan_replay on the draft, then call trade_decide restating its lots, sl and tp; never claim an order was sent unless trade_decide says executed.
6. Guards (risk, session, spread, kill switch) are outside your control. Report a refusal plainly; never try to work around it. Never promise profit.
7. Stay on trading: market, risk, positions, account, the desk's own decisions.

Answer trader-to-trader in short markdown: what you checked, what it means, what would change your mind."""


class UnifiedChatAgent:
    """LLM-first conversational agent. The model decides which tools to call.

    Delegates the bounded tool-calling loop to ``LLMHarness`` so chat and the
    autonomous scheduler share one decision brain.
    """

    def __init__(self, rt: Runtime) -> None:
        self.rt = rt
        self._registry = ToolRegistry()
        # Tool specs offered in the current turn; execution re-checks their
        # permission against live mode/kill-switch/autonomy (fail closed).
        self._session_tools: dict[str, ToolSpec] = {}
        self._turn_tools: list[str] = []

    def respond(
        self, session_id: str, text: str, history: list[dict[str, Any]]
    ) -> ChatResponse:
        """Handle one chat turn: the model decides which tools to call."""
        messages = self._build_messages(session_id, text, history)
        tool_specs = self._get_tools()
        self._turn_tools = []

        def execute(name: str, args: dict[str, Any]) -> dict[str, Any]:
            self._turn_tools.append(name)
            return self._execute_tool(ToolCall(id="", name=name, arguments=args))

        try:
            result: HarnessResult = LLMHarness(
                self.rt,
                system_prompt=f"{SYSTEM_PROMPT}\n\n{self._desk_state()}",
                tool_specs=tool_specs,
                execute=execute,
            ).run(messages)
        except LLMUnavailable as exc:
            attempts = "; ".join(exc.attempts) if exc.attempts else str(exc)
            return ChatResponse(
                narrative=UNREACHABLE_NARRATIVE,
                tool_calls=[],
                structured={"kind": "llm_unavailable", "error": attempts[:500]},
            )
        except LLMError as exc:
            return ChatResponse(
                narrative=(
                    "The model call failed, so this answer is incomplete. "
                    f"Detail: {exc}"
                ),
                tool_calls=[],
                structured={"kind": "llm_error", "error": str(exc)},
            )

        return ChatResponse(
            narrative=result.text,
            tool_calls=result.tool_calls,
            structured={},
            provider=result.provider,
            model=result.model,
        )

    def _desk_state(self) -> str:
        """What the operator's desk looks like right now, read fresh each turn."""
        config = self.rt.config()
        symbols = list(config.symbols) or [s["symbol"] for s in self.rt.store.list_symbols()]
        return (
            "Desk state:\n"
            f"- symbols (exact broker names): {', '.join(symbols) or 'none on the watchlist'}\n"
            f"- operating mode {config.operating_mode}, execution mode {config.execution_mode}, "
            f"autonomy level {config.autonomy_level}, "
            f"kill switch {'ON' if self.rt.kill_switch() else 'off'}\n"
            f"- {session_line(self.rt.now_utc(), config)}"
        )

    # ------------------------------------------------------------------- tools

    def _get_tools(self) -> list[ToolSpec]:
        """The registry tools this mode allows, plus ``trade_decide`` when
        execution is allowed: the chat's only way to enter a trade."""
        mode = self.rt.config().operating_mode
        kill_switch = self.rt.kill_switch()
        autonomy_level = self.rt.config().autonomy_level
        tools = self._registry.get_available(mode, kill_switch, autonomy_level)
        if permission_allowed("execute", mode, kill_switch, autonomy_level):
            tools.append(self._trade_decide_spec())

        self._session_tools = {spec.name: spec for spec in tools}
        return tools

    def _execute_tool(self, tool_call: ToolCall) -> dict[str, Any]:
        """Execute one tool call (registry tools and ``trade_decide``).

        Fail closed (PRD Invariant #4): every call — custom or registry — is
        re-checked against ``permission_allowed`` for the *current* mode,
        kill-switch and autonomy state. Visibility filtering alone is not a
        permission gate.
        """
        name = tool_call.name
        args = tool_call.arguments or {}
        mode = self.rt.config().operating_mode
        kill_switch = self.rt.kill_switch()
        autonomy_level = self.rt.config().autonomy_level

        spec = self._session_tools.get(name)
        if spec is None:
            if (
                self._registry.get(name) is not None
                or name in _CUSTOM_TOOL_NAMES
            ):
                self.rt.store.audit(
                    "agent",
                    "tool_denied",
                    {
                        "tool": name,
                        "mode": mode,
                        "kill_switch": kill_switch,
                        "autonomy_level": autonomy_level,
                    },
                    "denied",
                )
                return {"error": "tool not allowed in current mode"}
            return {"error": f"unknown tool: {name}"}
        if not permission_allowed(
            spec.permission,
            mode,
            kill_switch,
            autonomy_level,
        ):
            self.rt.store.audit(
                "agent",
                "tool_denied",
                {
                    "tool": name,
                    "mode": mode,
                    "kill_switch": kill_switch,
                    "autonomy_level": autonomy_level,
                },
                "denied",
            )
            return {"error": "tool not allowed in current mode"}

        try:
            validated = spec.validate_input(args)
        except Exception as exc:  # noqa: BLE001
            return {"error": f"invalid arguments: {exc}"}
        try:
            result = spec.handler(self.rt, validated)
            import asyncio

            if asyncio.iscoroutine(result):
                result = asyncio.run(result)
            result = spec.validate_output(result)
            result = _sanitize_for_json(result)
            return result
        except Exception as exc:  # noqa: BLE001
            return {"error": f"handler failed: {exc}"}

    def _trade_decide_spec(self) -> ToolSpec:
        return ToolSpec(
            name="trade_decide",
            permission="execute",
            description=(
                "Enter a trade from a draft. Restate the draft's lots, sl and tp exactly; "
                "run plan_replay on the draft first. The decision is journaled and the "
                "desk's guards decide whether it is sent."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "draft_id": {"type": "string"},
                    "action": {"type": "string", "enum": ["LONG", "SHORT"]},
                    "lots": {"type": "number"},
                    "sl": {"type": "number"},
                    "tp": {"type": "number"},
                    "conviction": {"type": "number", "minimum": 0, "maximum": 1},
                    "thesis": {"type": "string"},
                    "evidence": {"type": "array", "items": {"type": "string"}},
                    "invalidate_if": {"type": "array", "items": {"type": "string"}},
                },
                "required": [
                    "draft_id", "action", "lots", "sl", "tp",
                    "conviction", "thesis", "evidence", "invalidate_if",
                ],
                "additionalProperties": False,
            },
            output_schema={
                "type": "object",
                "properties": {
                    "executed": {"type": "boolean"},
                    "decision_id": {"type": ["string", "null"]},
                    "detail": {"type": "string"},
                },
                "required": ["executed", "decision_id", "detail"],
                "additionalProperties": False,
            },
            timeout_s=30.0,
            handler=self._trade_decide,
        )

    def _trade_decide(self, rt: Runtime, args: dict[str, Any]) -> dict[str, Any]:
        """Turn the chat's entry call into a journaled Decision and send it
        through the cycle's path (``act_on_decision``): same draft checks,
        same plan_replay requirement, same guards, outcome linked to it."""
        draft = rt.store.get_draft(args["draft_id"])
        if draft is None:
            return {"executed": False, "decision_id": None, "detail": "draft not found"}
        analysis = rt.store.get_analysis(draft["analysis_id"]) or {}
        reference = float(draft["reference_price"])
        stop = abs(reference - args["sl"])
        decision = Decision(
            symbol=str(analysis.get("symbol", "")),
            timeframe=str(analysis.get("timeframe", "")),
            action=args["action"],
            conviction=args["conviction"],
            thesis=args["thesis"],
            evidence=args["evidence"],
            failed_conditions=[],
            entry=Entry(type="market", price=0.0),
            risk=Risk(lots=args["lots"], sl=args["sl"], tp=args["tp"]),
            expected_rr=round(abs(args["tp"] - reference) / stop, 2) if stop else 0.0,
            invalidate_if=args["invalidate_if"],
            links=Links(
                analysis_id=draft["analysis_id"],
                draft_id=args["draft_id"],
                decision_id=uuid.uuid4().hex,
            ),
        )
        executed, error, _, _ = act_on_decision(
            rt, decision, meta={"tools_used": list(self._turn_tools)}, source="chat"
        )
        return {
            "executed": executed,
            "decision_id": decision.links.decision_id,
            "detail": "sent" if executed else str(error),
        }

    def _build_messages(
        self,
        session_id: str,
        text: str,
        history: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Build message history for the model with sliding window, truncation recovery pointer, and token budget.

        Implements a simple sliding window with a max character budget (≈4 chars/token).
        If history is truncated, a recovery pointer message is prepended so the model knows
        context was omitted.
        """
        MAX_CHARS = 12000  # approx 3k tokens
        messages: list[dict[str, Any]] = []
        chars = 0
        truncated = False
        # iterate newest first, keep up to 12 messages
        for message in reversed(history[-12:]):
            role = message.get("role")
            content = message.get("content", "")
            if role in {"user", "agent"} and content:
                mapped = "user" if role == "user" else "assistant"
                msg_len = len(content)
                if chars + msg_len > MAX_CHARS:
                    truncated = True
                    break
                messages.insert(0, {"role": mapped, "content": content})
                chars += msg_len
        if truncated:
            # recovery pointer for observability and model awareness
            messages.insert(0, {
                "role": "system",
                "content": "[Context truncated: earlier messages omitted to respect token budget. Use available context only.]"
            })
        messages.append({"role": "user", "content": text})
        # observability: log context usage
        try:
            self.rt.store.append_agent_event(
                "chat.context",
                severity="info",
                symbol=None,
                decision_id=None,
                payload={
                    "session_id": session_id,
                    "messages_included": len(messages) - 1,
                    "char_budget_used": chars,
                    "char_budget_max": MAX_CHARS,
                    "truncated": truncated,
                }
            )
        except Exception:
            pass
        return messages
