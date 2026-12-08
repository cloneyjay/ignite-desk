"""Agent endpoints: narrative commentary, run log, knowledge inspection, chat.

The narrative endpoint has no execution path. It cannot change a signal, a
draft, or a guard; it only explains a stored analysis.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from backend.ignite.agent import day_plan
from backend.ignite.agent import watch as watches
from backend.ignite.agent.chat_agent import UnifiedChatAgent
from backend.ignite.agent.config import AgentConfig, AgentConfigPatch, ConfigError
from backend.ignite.agent.runner import AgentError, AgentOutput, run_skill
from backend.ignite.agent.tools import _sanitize_for_json
from backend.ignite.api.deps import get_rt
from backend.ignite.api.errors import ApiError
from backend.ignite.services.runtime import Runtime
from backend.ignite.services.session_clock import session_state
from backend.ignite.services.broker import BrokerError
from backend.ignite.store.db import utc_now


router = APIRouter(prefix="/api", tags=["agent"])

NARRATIVE = "analysis_narrative"



def _analysis_or_404(rt: Runtime, analysis_id: str) -> dict[str, Any]:
    row = rt.store.get_analysis(analysis_id)
    if row is None:
        raise ApiError(404, "analysis_not_found", f"no analysis {analysis_id}")
    return row


@router.get("/analyses/{analysis_id}/narrative")
def get_narrative(
    analysis_id: str, rt: Runtime = Depends(get_rt)
) -> dict[str, Any]:
    _analysis_or_404(rt, analysis_id)
    row = rt.store.latest_agent_run(NARRATIVE, analysis_id)
    if row is None:
        return {
            "run_id": None,
            "skill": NARRATIVE,
            "subject": analysis_id,
            "analysis_id": analysis_id,
            "narrative": None,
            "provider": None,
            "model": None,
            "status": "not_generated",
            "fallback": False,
            "created_at": None,
            "latency_ms": None,
            "cards": [],
            "checks": {},
            "error": "no commentary has been generated for this analysis yet",
        }
    return AgentOutput.from_run(row).payload()


class NarrativeRequest(BaseModel):
    refresh: bool = False


@router.post("/analyses/{analysis_id}/narrative")
def create_narrative(
    analysis_id: str,
    body: NarrativeRequest | None = None,
    rt: Runtime = Depends(get_rt),
) -> dict[str, Any]:
    _analysis_or_404(rt, analysis_id)
    try:
        output = run_skill(
            rt,
            NARRATIVE,
            analysis_id,
            refresh=bool(body and body.refresh),
        )
    except AgentError as exc:
        raise ApiError(400, "agent_error", str(exc)) from exc
    return output.payload()


@router.get("/agent/runs")
def recent_runs(
    limit: int = Query(50, ge=1, le=200), rt: Runtime = Depends(get_rt)
) -> dict[str, Any]:
    runs = rt.store.recent_agent_runs(limit)
    summary = [
        {
            "id": run["id"],
            "created_at": run["created_at"],
            "skill": run["skill"],
            "subject": run["subject"],
            "provider": run["provider"],
            "model": run["model"],
            "status": run["status"],
            "fallback": run["fallback"],
            "latency_ms": run["latency_ms"],
            "cards": [card["id"] for card in run.get("cards") or []],
            "checks": {
                "ok": (run.get("checks") or {}).get("ok"),
                "numbers_checked": (run.get("checks") or {}).get("numbers_checked"),
                "violations": (run.get("checks") or {}).get("violations"),
            },
            "narrative": run.get("narrative"),
            "error": run.get("error"),
        }
        for run in runs
    ]
    return {"runs": summary, "count": len(summary)}


@router.get("/agent/runs/{run_id}")
def get_run(run_id: str, rt: Runtime = Depends(get_rt)) -> dict[str, Any]:
    run = rt.store.agent_run(run_id)
    if run is None:
        raise ApiError(404, "run_not_found", f"no agent run {run_id}")
    return {"run": run}


@router.get("/knowledge/status")
def knowledge_status(rt: Runtime = Depends(get_rt)) -> dict[str, Any]:
    return rt.knowledge_stats()


@router.get("/knowledge/cards")
def knowledge_cards(
    scope: str | None = Query(None),
    q: str | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
    rt: Runtime = Depends(get_rt),
) -> dict[str, Any]:
    if q:
        cards = rt.store.search_knowledge(q, limit)
        if scope:
            cards = [card for card in cards if card["scope"] == scope]
    else:
        rows = rt.store.knowledge_cards(scope=scope)
        cards = rows[:limit]
    return {
        "cards": [
            {
                "id": card["id"],
                "title": card["title"],
                "scope": card["scope"],
                "layer": card["layer"],
                "version": card["version"],
                "status": card["status"],
                "priority": card["priority"],
                "tags": card["tags"],
                "applies_to": card["applies_to"],
                "source_path": card["source_path"],
                "body": card["body"],
            }
            for card in cards
        ],
        "count": len(cards),
    }


@router.get("/knowledge/cards/{card_id}")
def knowledge_card(card_id: str, rt: Runtime = Depends(get_rt)) -> dict[str, Any]:
    card = rt.store.knowledge_card(card_id)
    if card is None:
        raise ApiError(404, "card_not_found", f"no knowledge card {card_id}")
    return {"card": card}


class SessionRequest(BaseModel):
    title: str = "New agent conversation"


@router.get("/agent/sessions")
def agent_sessions(rt: Runtime = Depends(get_rt)) -> dict[str, Any]:
    sessions = rt.store.agent_sessions()
    return {"sessions": sessions, "count": len(sessions)}


@router.post("/agent/sessions")
def create_agent_session(
    body: SessionRequest | None = None, rt: Runtime = Depends(get_rt)
) -> dict[str, Any]:
    title = (body.title if body else "New agent conversation").strip()
    if not title:
        title = "New agent conversation"
    return {"session": rt.store.create_agent_session(uuid.uuid4().hex, title[:120])}


@router.get("/agent/sessions/{session_id}/messages")
def agent_session_messages(
    session_id: str,
    before: str | None = None,
    limit: int = 200,
    rt: Runtime = Depends(get_rt)
) -> dict[str, Any]:
    if rt.store.agent_session(session_id) is None:
        raise ApiError(404, "session_not_found", f"no agent session {session_id}")
    messages = rt.store.agent_messages(session_id, limit=limit, before=before)
    has_more = len(messages) == limit
    cursor = None
    if has_more and messages:
        last_msg = messages[-1]
        cursor = f"{last_msg['created_at']}|{last_msg['id']}"
    return {
        "messages": messages,
        "count": len(messages),
        "hasMore": has_more,
        "cursor": cursor,
    }


class ChatRequest(BaseModel):
    text: str
    session_id: str | None = None


def _chat_session(rt: Runtime, session_id: str | None, text: str) -> dict[str, Any]:
    if session_id:
        session = rt.store.agent_session(session_id)
        if session is None:
            raise ApiError(404, "session_not_found", f"no agent session {session_id}")
        return session
    return rt.store.create_agent_session(uuid.uuid4().hex, text[:80] or "New agent conversation")


def _record_tool(
    rt: Runtime,
    decision_id: str,
    name: str,
    *,
    status: str = "completed",
    symbol: str | None = None,
    preview: Any = None,
    latency_ms: int | None = None,
) -> None:
    """Append one real tool step. The UI trace is projected from these rows."""
    if not decision_id:
        return
    rt.store.append_agent_event(
        "tool.call",
        severity="error" if status == "failed" else "info",
        symbol=symbol,
        decision_id=decision_id,
        payload={
            "name": name,
            "status": status,
            "latency_ms": latency_ms,
            "result_preview": None if preview is None else str(preview)[:240],
        },
    )


def _save_chat_message(
    rt: Runtime,
    session_id: str,
    role: str,
    content: str,
    *,
    status: str = "ok",
    tool: dict[str, Any] | None = None,
) -> None:
    rt.store.add_agent_message(
        {
            "id": uuid.uuid4().hex,
            "session_id": session_id,
            "created_at": utc_now(),
            "role": role,
            "content": content,
            "status": status,
            "tool_name": tool.get("name") if tool else None,
            "tool_args_json": (
                json.dumps(_sanitize_for_json(tool.get("args")), default=str)
                if tool
                else None
            ),
            "tool_result_json": (
                json.dumps(_sanitize_for_json(tool.get("result")), default=str)
                if tool
                else None
            ),
            "latency_ms": tool.get("latency_ms") if tool else None,
            "links_json": (
                json.dumps(_sanitize_for_json(tool.get("links")), default=str)
                if tool
                else None
            ),
        }
    )


@router.post("/agent/chat")
def agent_chat(
    body: ChatRequest, rt: Runtime = Depends(get_rt)
) -> dict[str, Any]:
    """Route a natural-language request through the desk router."""
    text = body.text.strip()
    if not text:
        raise ApiError(400, "empty_message", "message cannot be empty")
    session = _chat_session(rt, body.session_id, text)
    _save_chat_message(rt, session["id"], "user", text)
    decision_id = uuid.uuid4().hex

    history = rt.store.agent_messages(session["id"])[-13:]
    # The turn just saved is already in `history`; pass it separately.
    if history and history[-1].get("role") == "user" and history[-1].get("content") == text:
        history = history[:-1]

    try:
        response = UnifiedChatAgent(rt).respond(session["id"], text, history)
    except Exception as exc:  # noqa: BLE001
        raise ApiError(
            502, "agent_failed", f"the agent turn failed: {exc}"
        ) from exc

    # Save tool call messages (the real trace of what the model asked for)
    for tool in response.tool_calls:
        tool["decision_id"] = decision_id
        _record_tool(
            rt,
            decision_id,
            tool.get("name", "unknown"),
            status="completed",
            preview=str(tool.get("result", ""))[:240],
        )
        _save_chat_message(
            rt,
            session["id"],
            "tool",
            json.dumps(_sanitize_for_json(tool.get("result", "")), default=str),
            tool=tool,
        )
        # Sanitize results so FastAPI's JSON encoder never chokes on
        # pandas Timestamps, numpy types, etc. leaking from tool handlers.
        tool["result"] = _sanitize_for_json(tool.get("result", ""))

    # Save agent response
    _save_chat_message(
        rt,
        session["id"],
        "agent",
        response.narrative,
    )

    kind = str(response.structured.get("kind") or "chat")
    output = {
        "run_id": decision_id,
        "skill": "llm_agent",
        "subject": None,
        "narrative": response.narrative,
        "provider": response.provider or "llm",
        "model": response.model,
        "status": "error" if kind in {"llm_unavailable", "llm_error"} else "ok",
        "fallback": False,
        "created_at": utc_now(),
        "latency_ms": 0,
        "cards": [],
        "checks": {"ok": kind not in {"llm_unavailable", "llm_error"}},
        "structured": response.structured,
    }

    return _sanitize_for_json({
        # Kept for API compatibility with older clients.
        "route": {"skill": "llm_agent", "args": {}, "confidence": 1.0},
        "output": output,
        "session_id": session["id"],
        "decision_id": decision_id,
        "tool_calls": response.tool_calls,
    })


# =============================================================================
# Agent Status, Toggle, Positions, Config
# =============================================================================


class ToggleRequest(BaseModel):
    enabled: bool


@router.get("/agent/status")
def agent_status(rt: Runtime = Depends(get_rt)) -> dict[str, Any]:
    config = rt.config()
    today = datetime.now(timezone.utc).date().isoformat()
    decisions = rt.store.agent_decisions(limit=1000)
    decisions_today = len([d for d in decisions if d["created_at"].startswith(today)])
    executed_today = len([d for d in decisions if d.get("executed") and d["created_at"].startswith(today)])
    positions = rt.store.agent_positions()

    # Daily PnL from ledger (realised + floating)
    pnl = rt.ledger.daily()

    now = datetime.now(timezone.utc)
    next_cycle = rt.next_cycle_at()

    return {
        "enabled": config.enabled,
        "operating_mode": config.operating_mode,
        "execution_mode": config.execution_mode,
        "last_cycle": rt.store.setting("agent_last_cycle"),
        "last_guard": rt.store.setting("agent_last_guard"),
        "worker_started": rt.store.setting("agent_worker_started"),
        "worker_heartbeat": rt.store.setting("agent_worker_heartbeat"),
        "next_cycle": next_cycle.isoformat() if next_cycle else None,
        "decisions_today": decisions_today,
        "executed_today": executed_today,
        "positions_open": len(positions),
        "daily_pnl": pnl.total_usd,
        "daily_loss_limit": config.daily_loss_limit_pct,
        # The ledger's own numbers: what the gateway blocks on.
        "daily_loss_limit_usd": pnl.loss_limit_usd,
        "daily_loss_blocked": pnl.blocked,
        "watches": watches.watches(rt),
        "plans": day_plan.plans(rt, now),
        "session": session_state(now, config).as_dict(),
    }


@router.get("/agent/overview")
def agent_overview(rt: Runtime = Depends(get_rt)) -> dict[str, Any]:
    """Return one authoritative snapshot for the agent-first console."""
    status = agent_status(rt)
    account: dict[str, Any] | None = None
    account_error: str | None = None
    try:
        rt._ensure_mcp()
        account_payload = rt.account_payload()
        account = {
            "equity": account_payload.get("equity"),
            "profit": account_payload.get("profit"),
            "server": account_payload.get("server"),
            "currency": account_payload.get("currency"),
            "margin_free": account_payload.get("margin_free"),
            "mode": "demo" if account_payload.get("type") == "demo" else "live",
        }
    except BrokerError as exc:
        account_error = str(exc)

    decisions = rt.store.agent_decisions(limit=20)
    drafts = rt.store.pending_drafts(limit=20)

    # Risk snapshot from ledger
    ledger_daily = rt.ledger.daily()
    open_risk = rt.ledger.open_risk_usd()
    equity = account["equity"] if account else 0.0
    risk = {
        "open_risk_usd": round(open_risk, 2),
        "open_risk_pct": round(open_risk / equity, 6) if equity > 0 else 0.0,
        "cap_pct": rt.config().portfolio_risk_cap_pct,
        "daily_pnl": ledger_daily.total_usd,
        "daily_loss_limit_pct": rt.config().daily_loss_limit_pct,
    }

    return {
        "status": status,
        "account": account,
        "account_error": account_error,
        "positions": rt.store.agent_positions(),
        "decisions": decisions,
        "drafts": drafts,
        "risk": risk,
        "last_run": (rt.store.recent_agent_runs(1) or [None])[0],
        "guardrails": {
            "kill_switch": rt.kill_switch(),
            "risk": rt.risk_config().__dict__,
            "autonomous_enabled": status["enabled"],
        },
        "generated_at": utc_now(),
    }



@router.post("/agent/toggle")
def agent_toggle(body: ToggleRequest, rt: Runtime = Depends(get_rt)) -> dict[str, Any]:
    enabled = body.enabled
    rt.config_service.set_enabled(enabled)
    return {"enabled": enabled}


@router.get("/agent/positions")
def agent_positions(rt: Runtime = Depends(get_rt)) -> dict[str, Any]:
    return {"positions": rt.store.agent_positions()}


@router.get("/agent/positions/{ticket}")
def agent_position(ticket: str, rt: Runtime = Depends(get_rt)) -> dict[str, Any]:
    pos = rt.store.agent_position(ticket)
    if not pos:
        raise ApiError(404, "not_found", f"no agent position {ticket}")
    return {"position": pos}


@router.post("/agent/positions/{ticket}/close")
def close_agent_position(ticket: str, rt: Runtime = Depends(get_rt)) -> dict[str, Any]:
    pos = rt.store.agent_position(ticket)
    if not pos:
        raise ApiError(404, "not_found", f"no agent position {ticket}")
    result = rt.gateway.close(str(ticket), "MANUAL")
    if result.ok:
        from backend.ignite.agent.position_manager import record_close

        record_close(rt, str(ticket), "MANUAL")
    return {"ok": result.ok, "result": {"code": result.code, "detail": result.detail}}


@router.get("/agent/config")
def agent_config_get(rt: Runtime = Depends(get_rt)) -> dict[str, Any]:
    return rt.config().__dict__


@router.get("/agent/evaluation/baseline")
def agent_baseline_report(
    rt: Runtime = Depends(get_rt),
    symbol: str = Query("XAUUSD"),
    lookback_days: int = Query(30, ge=1, le=180),
) -> dict[str, Any]:
    """Goal 5 daily baseline comparison: agent vs no-trade/Kronos/random.

    Runs the conservative replay now (the scheduler also runs it daily after
    session close and caches a compact summary for the LLM's context pack).
    """
    from backend.ignite.agent.baselines import baseline_report

    try:
        return baseline_report(rt, symbol, lookback_days=lookback_days)
    except Exception as exc:  # noqa: BLE001 - surfaced as 502 to the dashboard
        raise HTTPException(status_code=502, detail=f"baseline report failed: {exc}") from exc


@router.put("/agent/config")
def agent_config_put(body: AgentConfigPatch, rt: Runtime = Depends(get_rt)) -> dict[str, Any]:
    if "execution_mode" in body.model_fields_set:
        # The autonomy ladder moves only through the evidence-gated
        # POST /api/mode/promote and POST /api/mode/demote (PRD Goal 5).
        raise ApiError(
            400,
            "execution_mode_readonly",
            "execution_mode changes only via /api/mode/promote or /api/mode/demote",
        )
    try:
        config = rt.config_service.update(
            body.model_dump(exclude_unset=True, exclude_none=True)
        )
    except ConfigError as exc:
        raise ApiError(400, "config_invalid", str(exc)) from exc
    return config.__dict__


@router.get("/agent/evaluation/promotion")
def agent_promotion_eligibility(rt: Runtime = Depends(get_rt)) -> dict[str, Any]:
    """Goal 5 earned autonomy: desk measured against pre-set promotion thresholds.

    Read-only report; ``POST /api/mode/promote`` enforces the same gate.
    """
    from backend.ignite.agent.evaluation import promotion_eligibility

    return promotion_eligibility(
        rt.store.agent_position_outcomes(limit=500),
        rt.config().execution_mode,
    )


@router.get("/agent/harness")
def agent_harness_info(rt: Runtime = Depends(get_rt)) -> dict[str, Any]:
    fingerprint = rt.store.setting("agent_eval_fingerprint")
    # Find last harness change via audit log
    last_change = None
    try:
        audits = rt.store.get_audit_log(limit=500)
        for entry in audits:
            if entry.get("action") != "mode_auto_demoted":
                continue
            payload = entry.get("payload") or {}
            reason = payload.get("reason") or ""
            if "harness change" in str(reason).lower():
                last_change = entry.get("ts")
                break
    except Exception:
        last_change = None
    return {
        "fingerprint": fingerprint,
        "last_change": last_change,
    }


@router.get("/agent/auto_demotions")
def agent_auto_demotions(rt: Runtime = Depends(get_rt), limit: int = 20) -> dict[str, Any]:
    audits = rt.store.get_audit_log(limit=limit * 2)
    demotions = []
    for entry in audits:
        if entry.get("actor") != "agent" or entry.get("action") != "mode_auto_demoted":
            continue
        demotions.append({
            "ts": entry.get("ts"),
            "from": (entry.get("payload") or {}).get("from"),
            "to": (entry.get("payload") or {}).get("to"),
            "reason": (entry.get("payload") or {}).get("reason"),
        })
        if len(demotions) >= limit:
            break
    return {"demotions": demotions, "count": len(demotions)}

