"""Order execution: draft guards, confirmation token, then the gateway.

Nothing here sends without a single-use confirmation token: the UI dialog
issues one per trade, ``execute_draft_autonomous`` issues one for an enabled
autonomous agent. The broker send itself is ``gateway.place`` (one path).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from backend.ignite.analysis.risk import size_lots
from backend.ignite.services.broker import BrokerError, check_market_order
from backend.ignite.services.gateway import OrderRequest
from backend.ignite.services.runtime import Runtime
from backend.ignite.store.db import uuid_suffix


class ExecutionError(RuntimeError):
    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        detail: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.detail = detail or {}


def normalize_side(side: str) -> str:
    """The one side convention: drafts store long/short.

    The LLM's draft tool speaks buy/sell and the analysis pipeline speaks
    long/short; both are accepted here and nowhere else.
    """
    value = str(side or "").strip().lower()
    if value in ("long", "buy"):
        return "long"
    if value in ("short", "sell"):
        return "short"
    raise ExecutionError(409, "bad_side", f"cannot execute side {side!r}")


def _order_side(side: str) -> str:
    """Draft sides are long/short; MT5 order types are buy/sell."""
    return "buy" if normalize_side(side) == "long" else "sell"


def evaluate_draft(rt: Runtime, draft: dict[str, Any]) -> dict[str, Any]:
    """Live readiness of a draft. Pure inspection: never sends an order."""
    analysis = rt.store.get_analysis(draft["analysis_id"])
    if analysis is None:
        raise ExecutionError(409, "analysis_missing", "the source analysis is gone")

    checks: list[dict[str, Any]] = []

    def add(code: str, ok: bool, message: str) -> None:
        checks.append({"code": code, "ok": ok, "message": message})

    now = datetime.now(timezone.utc)
    expires_at = datetime.fromisoformat(draft["expires_at"])
    expires_in = max(0, int((expires_at - now).total_seconds()))

    side = normalize_side(draft["side"])
    atr = float(analysis["atr"] or 0.0)
    spec = rt.spec(draft.get("symbol") or analysis["symbol"])
    bid, ask = rt.quote(analysis["symbol"])
    live_reference = ask if side == "long" else bid
    drift_atr = (
        abs(live_reference - float(draft["reference_price"])) / atr if atr > 0 else 0.0
    )
    live_spread_atr = (ask - bid) / atr if atr > 0 else float("inf")
    live_spread = (ask - bid) / spec.point if spec.point > 0 else 0.0
    config = rt.risk_config()

    state = str(draft["state"])
    add(
        "not_blocked",
        not int(draft["blocked"]),
        str(draft["block_reason"] or "draft is not blocked"),
    )
    add("expired", expires_in > 0, f"draft expires in {expires_in}s")
    add("draft_state", state == "draft", f"draft state is {state}")
    add("kill_switch", not rt.kill_switch(), "kill switch is off")
    add(
        "price_drift",
        drift_atr <= config.max_drift_atr,
        f"drift {drift_atr:.2f} ATR (max {config.max_drift_atr:.2f})",
    )
    add(
        "spread",
        live_spread_atr <= config.max_spread_atr,
        f"spread {live_spread_atr:.2f} ATR (max {config.max_spread_atr:.2f})",
    )

    open_positions: list[dict[str, Any]] = []
    try:
        open_positions = rt.positions(analysis["symbol"])
    except BrokerError as exc:
        add("positions", False, f"could not read open positions: {exc}")
    else:
        add(
            "no_open_position",
            not open_positions,
            (
                "no open position on the symbol"
                if not open_positions
                else f"{len(open_positions)} position(s) already open on "
                f"{analysis['symbol']} ({open_positions[0]['ticket']})"
            ),
        )

    margin = draft.get("margin")
    worst_case = draft.get("worst_case_usd")
    free_margin = None
    try:
        account = rt.account()
        free_margin = float(account.get("margin_free") or 0.0)
        from backend.ignite.market.symbols import calc_margin, calc_profit

        margin = calc_margin(
            rt.mcp,
            analysis["symbol"],
            _order_side(side),
            float(draft["lots"]),
            live_reference,
        )
        worst_case = calc_profit(
            rt.mcp,
            analysis["symbol"],
            _order_side(side),
            float(draft["lots"]),
            live_reference,
            float(draft["sl"]),
        )
        add(
            "margin",
            margin <= free_margin,
            f"margin {margin:.2f} USD, free {free_margin:.2f} USD",
        )
    except Exception as exc:  # noqa: BLE001 - no margin answer means no trade
        add("margin", False, f"margin check failed: {exc}")

    blackout = None
    try:
        blackout = rt.news.blackout_at(now)
    except Exception as exc:  # noqa: BLE001
        add("news_guard", False, f"economic calendar unavailable: {exc}")
    else:
        add(
            "news_blackout",
            blackout is None,
            (
                "outside blackout windows"
                if blackout is None
                else f"inside blackout for {blackout['name']} ({blackout['currency']})"
            ),
        )

    return {
        "draft_id": draft["id"],
        "analysis_id": draft["analysis_id"],
        "executable": all(check["ok"] for check in checks),
        "checks": checks,
        "expires_in_s": expires_in,
        "live": {
            "bid": bid,
            "ask": ask,
            "reference": live_reference,
            "spread_points": round(live_spread, 1),
            "drift_atr": round(drift_atr, 3),
        },
        "margin": margin,
        "worst_case_usd": worst_case,
        "blackout": blackout,
        "open_positions": open_positions,
    }


def execute_draft(
    rt: Runtime,
    draft_id: str,
    *,
    confirm: bool,
    token: str | None,
    actor: str = "api",
    decision_id: str | None = None,
) -> dict[str, Any]:
    """Confirm-token handshake, then the one guarded send path (``gateway.place``).

    ``actor="agent"`` adds the autonomy checks (operating mode, execution
    mode); an operator's confirmed UI trade is their own decision and skips
    only those. Every desk risk guard applies to both.
    """
    if not confirm:
        raise ExecutionError(
            400, "confirm_required", "execution must be confirmed in the dialog"
        )
    draft = rt.store.get_draft(draft_id)
    if draft is None:
        raise ExecutionError(404, "draft_not_found", f"no draft {draft_id}")

    # Cheap state checks first, so the user sees *why* rather than "bad token".
    remaining = int(
        (
            datetime.fromisoformat(draft["expires_at"]) - datetime.now(timezone.utc)
        ).total_seconds()
    )
    if int(draft["blocked"]):
        raise ExecutionError(
            409, "not_blocked", str(draft["block_reason"] or "draft is blocked")
        )
    if remaining <= 0:
        if draft["state"] == "draft":
            rt.store.transition_draft(draft_id, "draft", "expired")
        raise ExecutionError(
            409, "expired", "this draft has expired; re-analyse and confirm again"
        )
    if draft["state"] != "draft":
        raise ExecutionError(
            409, "draft_state", f"this draft is already {draft['state']}"
        )

    if not rt.consume_token(token, draft_id):
        raise ExecutionError(
            403,
            "token_invalid",
            "confirmation token is missing, expired or already used",
        )

    analysis = rt.store.get_analysis(draft["analysis_id"])
    if analysis is None:
        raise ExecutionError(409, "analysis_missing", "the source analysis is gone")

    symbol = analysis["symbol"]
    side = normalize_side(draft["side"])
    order_side = _order_side(side)

    with rt.execution_lock:
        state = evaluate_draft(rt, draft)
        if not state["executable"]:
            failing = next(c for c in state["checks"] if not c["ok"])
            rt.store.audit(
                actor,
                "execute_rejected",
                {"draft_id": draft_id, "check": failing},
                "rejected",
            )
            raise ExecutionError(
                409,
                failing["code"],
                failing["message"],
                {"checks": state["checks"]},
            )

        reference = float(state["live"]["reference"])
        lots = float(draft["lots"])
        sl = float(draft["sl"])
        tp = float(draft["tp"])

        try:
            check = check_market_order(rt.mcp, symbol, order_side, lots, sl, tp)
        except BrokerError as exc:
            rt.store.audit(
                actor, "execute_check_failed", {"draft_id": draft_id}, str(exc)
            )
            raise ExecutionError(409, "broker_check_failed", str(exc)) from exc

        if not rt.store.transition_draft(draft_id, "draft", "executing"):
            raise ExecutionError(
                409, "draft_already_used", "this draft is no longer executable"
            )

        req = OrderRequest(
            symbol=symbol,
            side=order_side,
            lots=lots,
            sl=sl,
            tp=tp,
            # The orders row id: the decision for agent entries (Goal 5
            # linkage), the draft for operator trades.
            decision_id=decision_id or draft_id,
            comment=f"ignite {draft_id[:8]}",
            draft_id=draft_id,
            requested_price=reference,
        )
        result = rt.gateway.place(req, autonomous=(actor == "agent"))

        if not result.attempted:
            # A guard refused before anything reached the broker: the draft
            # stays as it was (the token is already burned).
            rt.store.transition_draft(draft_id, "executing", "draft")
            rt.store.audit(
                actor,
                "execute_rejected",
                {"draft_id": draft_id, "code": result.code, "detail": result.detail},
                "rejected",
            )
            raise ExecutionError(409, result.code.lower(), result.detail)

        if result.ok:
            final_state = "filled"
        elif result.code == "UNRESOLVED":
            final_state = "unconfirmed"
        else:
            final_state = "failed"
        rt.store.transition_draft(draft_id, "executing", final_state)
        rt.store.audit(
            actor,
            "execute",
            {"draft_id": draft_id, "lots": lots, "side": side, "price": reference},
            final_state if final_state != "failed" else f"failed: {result.detail}",
        )

    if final_state == "failed":
        rt.events.publish(
            "execution.failed",
            {"draft_id": draft_id, "symbol": symbol, "error": result.detail},
        )
        code = "protection_failed" if result.code == "PROTECTION_FAILED" else "order_rejected"
        raise ExecutionError(502, code, result.detail)

    position = result.position
    rt.events.publish(
        "execution.done",
        {
            "draft_id": draft_id,
            "symbol": symbol,
            "side": side,
            "lots": lots,
            "filled_price": result.fill_price,
            "state": final_state,
            "position": position,
        },
    )
    return {
        "ok": True,
        "state": final_state,
        "confirmed": position is not None,
        "draft": rt.store.get_draft(draft_id),
        "order": rt.store.order(req.decision_id),
        "position": position,
        "checks": state["checks"],
        "live": state["live"],
        "margin": state["margin"],
        "worst_case_usd": state["worst_case_usd"],
        "broker_check": check,
        "broker_response": result.broker_response,
    }


def execute_draft_autonomous(
    rt: Runtime, draft_id: str, decision_id: str | None = None
) -> dict[str, Any]:
    """Execute a draft for an enabled autonomous agent through shared guards."""
    draft = rt.store.get_draft(draft_id)
    if draft is None:
        raise ExecutionError(404, "draft_not_found", f"no draft {draft_id}")
    config = rt.store.agent_config()
    if not config or not bool(config.get("enabled")):
        raise ExecutionError(403, "agent_disabled", "autonomous agent is disabled")
    if rt.kill_switch():
        raise ExecutionError(409, "kill_switch", "kill switch is enabled")
    # Bypass-immune: live execution requires autonomy level >= 2
    agent_config = rt.config()
    if (
        agent_config.execution_mode == "live"
        and agent_config.autonomy_level < 2
    ):
        raise ExecutionError(
            403,
            "autonomy_insufficient",
            "live execution requires autonomy level >= 2",
        )
    token = rt.issue_token(draft_id, draft["expires_at"])
    return execute_draft(
        rt,
        draft_id,
        confirm=True,
        token=token,
        actor="agent",
        decision_id=decision_id,
    )


def create_draft(
    rt: Runtime,
    *,
    analysis_id: str,
    side: str,
    lots: float | None,
    reference_price: float,
    sl: float,
    tp: float,
    ttl_s: int | None = None,
) -> dict[str, Any]:
    """Create a time-limited order draft pending confirmation.

    ``lots=None`` sizes it to the desk's risk per trade from the stop distance
    (a calculation, not a decision: side, entry, stop and target are the LLM's).

    Fail-closed: the draft references an analysis row (foreign key), so a
    missing analysis means no draft and no trade. Risk figures are
    best-effort; the execution guard set re-validates everything at send time.
    """
    side = normalize_side(side)
    if ttl_s is None:
        ttl_s = rt.settings.draft_ttl_s
    now = datetime.now(timezone.utc)
    expires_at = (now + timedelta(seconds=ttl_s)).isoformat()
    draft_id = uuid.uuid4().hex

    analysis = rt.store.get_analysis(analysis_id) if analysis_id else None
    if analysis is None:
        raise ValueError(f"cannot create draft: analysis {analysis_id} not found")

    symbol = analysis["symbol"]
    if lots is None:
        equity = float((rt.account() or {}).get("equity") or 0.0)
        lots = size_lots(
            equity * rt.config().risk_pct, abs(float(reference_price) - float(sl)), rt.spec(symbol)
        )
        if lots <= 0:
            raise ValueError("even the broker's minimum size risks more than allowed with this stop")
    risk_usd = risk_pct = rr = None
    try:
        spec = rt.spec(symbol)
        risk_usd = round(float(lots) * float(spec.contract_size) * abs(float(reference_price) - float(sl)), 2)
        equity = float((rt.account() or {}).get("equity") or 0.0)
        if equity > 0:
            risk_pct = round(risk_usd / equity, 6)
        sl_distance = abs(float(reference_price) - float(sl))
        tp_distance = abs(float(tp) - float(reference_price))
        if sl_distance > 0:
            rr = round(tp_distance / sl_distance, 3)
    except Exception:  # noqa: BLE001 - risk figures are advisory, never blocking
        pass

    draft = {
        "id": draft_id,
        "analysis_id": analysis_id,
        "created_at": now.isoformat(),
        "expires_at": expires_at,
        "state": "draft",
        "side": side,
        "lots": lots,
        "reference_price": reference_price,
        "sl": sl,
        "tp": tp,
        "risk_usd": risk_usd,
        "risk_pct": risk_pct,
        "rr": rr,
        "margin": None,
        "worst_case_usd": None,
        "blocked": 0,
        "block_reason": None,
        "idempotency_key": f"{analysis_id}:{side}:{lots}:{uuid_suffix()}",
    }
    rt.store.insert_draft(draft)
    rt.store.audit(
        "agent",
        "draft_created",
        {"draft_id": draft_id, "analysis_id": analysis_id, "symbol": symbol, "side": side, "lots": lots},
    )
    return draft
