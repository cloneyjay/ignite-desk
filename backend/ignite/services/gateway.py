"""The only broker write path.

The agent authors the trade. This gateway validates the broker and desk
contract, sends the order, binds the fill to the returned ticket, and proves
the position is protected. It rejects; it never rewrites the agent's size.

Two write paths, nothing else (PRD Invariant #3):

- Entries: draft/guard chain -> ``place`` (``execute_draft_autonomous`` or the
  confirm->token->``execute_draft`` handshake).
- Position management (SL/TP modify, close — always risk-reducing):
  ``modify`` / ``close`` directly. These must NOT go through the entry draft
  path: news blackout, margin and drift guards are entry checks, and the kill
  switch must always allow closes (PRD Invariant #1/#5).

Agent and engine code must never call ``broker`` MCP write tools directly —
every write goes through this gateway so the guards and audit apply.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any

from backend.ignite.services import broker
from backend.ignite.services.broker import BrokerError
from backend.ignite.services.session_clock import session_state, trading_day_start_utc


@dataclass(frozen=True)
class OrderRequest:
    symbol: str
    side: str
    lots: float
    sl: float
    tp: float
    decision_id: str
    comment: str = "ignite agent"
    order_type: str = "market"
    draft_id: str | None = None
    requested_price: float | None = None


@dataclass(frozen=True)
class OrderResult:
    ok: bool
    code: str
    detail: str
    position_ticket: str | None = None
    fill_price: float | None = None
    unprotected: bool = False
    # True once the order may have reached the broker. A False result is a
    # guard refusal: nothing was sent, the caller may leave its draft as is.
    attempted: bool = False
    position: dict[str, Any] | None = None
    broker_response: Any = None


class AgentExecutionGateway:
    def __init__(self, rt: Any) -> None:
        self._rt = rt

    # ---------------------------------------------------------------- validation

    def validate(self, req: OrderRequest, autonomous: bool = True) -> OrderResult:
        """Every desk guard for an entry. Pure check: sends nothing.

        ``autonomous`` adds the autonomy ladder (operating mode, execution
        mode). It defaults to True so a caller that forgets is held to the
        stricter rule; only the operator's confirmed UI trade passes False.
        """
        rt = self._rt
        config = rt.config()

        if rt.kill_switch():
            return self._reject(req, "KILL_SWITCH", "kill switch is engaged")
        now = rt.now_utc()
        session = session_state(now, config)
        if not session.entries_open:
            return self._reject(req, "SESSION", session.reason)
        trades = rt.store.count_trades_since(
            trading_day_start_utc(now, config).isoformat()
        )
        if trades >= config.max_trades_per_day:
            return self._reject(
                req, "TRADES_PER_DAY", f"{trades} of {config.max_trades_per_day} entries used today"
            )
        if autonomous and config.operating_mode != "autonomous":
            return self._reject(
                req, "MODE", f"operating mode is {config.operating_mode}"
            )
        if autonomous and config.execution_mode == "shadow":
            return self._reject(req, "SHADOW_MODE", "execution mode is shadow; order not sent")

        watched = {row["symbol"] for row in rt.store.list_symbols()}
        if req.symbol not in watched:
            return self._reject(req, "NOT_WATCHED", f"{req.symbol} is not on the watchlist")

        try:
            spec = rt.spec(req.symbol)
        except Exception as exc:  # noqa: BLE001
            return self._reject(req, "SPEC", f"no symbol spec: {exc}")

        try:
            terminal = rt._call("terminal_get_info").get("terminal") or {}
            connection = (terminal.get("connection") or {}).get("state")
            if connection != "synchronized":
                return self._reject(
                    req, "MARKET_CLOSED", f"terminal state is {connection!r}"
                )
            if terminal.get("trade_allowed") is False:
                return self._reject(req, "MARKET_CLOSED", "trading is disabled")
        except BrokerError as exc:
            return self._reject(req, "MARKET_CLOSED", str(exc))

        try:
            bid, ask = rt.quote(req.symbol)
        except BrokerError as exc:
            return self._reject(req, "MARKET_CLOSED", str(exc))
        # Spread against the draft's ATR; an order without a draft still meets
        # the stop >= min_stop_spread_mult x spread rule below.
        atr = self._draft_atr(req)
        cap = config.to_risk_config().max_spread_atr
        if atr is not None and abs(ask - bid) > cap * atr:
            return self._reject(
                req, "SPREAD", f"spread {abs(ask - bid) / atr:.2f} ATR above ceiling {cap:.2f}"
            )

        try:
            blackout = rt.news.blackout_at(now)
        except Exception as exc:  # noqa: BLE001 - unknown news state blocks entries
            return self._reject(req, "NEWS_BLACKOUT", f"news state unavailable: {exc}")
        if blackout is not None:
            return self._reject(
                req, "NEWS_BLACKOUT", f"blackout until {blackout.get('end')}"
            )

        pnl = rt.ledger.daily()
        if not pnl.available:
            return self._reject(req, "DAILY_LOSS", "daily PnL source unavailable")
        if pnl.blocked:
            return self._reject(
                req, "DAILY_LOSS", f"daily loss {pnl.total_usd:.2f} beyond limit"
            )

        try:
            positions = rt.positions()
        except BrokerError as exc:
            return self._reject(req, "BROKER", str(exc))

        if len(positions) >= config.max_concurrent_positions:
            return self._reject(req, "MAX_POSITIONS", "max concurrent positions reached")
        same_symbol = [p for p in positions if p["symbol"] == req.symbol]
        if len(same_symbol) >= config.max_positions_per_symbol:
            return self._reject(
                req, "MAX_PER_SYMBOL", f"{req.symbol} already has {len(same_symbol)}"
            )

        reference = ask if req.side.lower() == "buy" else bid
        stop_distance = abs(float(reference) - float(req.sl))
        requested_risk = stop_distance * req.lots * spec.contract_size
        open_risk = rt.ledger.open_risk_usd(positions)
        equity = float((rt.account() or {}).get("equity") or 0.0)
        if equity <= 0:
            # Fail closed: no equity means no way to bound the risk.
            return self._reject(req, "EQUITY", "account equity unavailable")
        if requested_risk > equity * config.max_risk_pct + 1e-9:
            return self._reject(
                req,
                "RISK_PCT",
                f"trade risks {requested_risk:.2f} USD "
                f"({requested_risk / equity:.2%}), cap {config.max_risk_pct:.2%}",
            )
        if (open_risk + requested_risk) > equity * config.portfolio_risk_cap_pct:
            return self._reject(
                req,
                "PORTFOLIO_RISK",
                f"open risk {open_risk:.2f} + {requested_risk:.2f} above cap",
            )

        if not self._valid_lots(req.lots, spec):
            return self._reject(
                req,
                "LOTS",
                f"{req.lots} is not a multiple of {spec.volume_step} within "
                f"[{spec.volume_min}, {spec.volume_max}]",
            )

        if not self._valid_stops(req, spec, reference):
            return self._reject(
                req,
                "STOPS",
                f"SL/TP invalid for {req.side} at {reference} "
                f"(minimum {spec.stops_level} points)",
            )

        spread = abs(ask - bid)
        if stop_distance < config.min_stop_spread_mult * spread:
            return self._reject(
                req,
                "STOP_TOO_TIGHT",
                f"stop {stop_distance:.2f} is under {config.min_stop_spread_mult:g}x "
                f"the spread {spread:.2f}",
            )
        reward_risk = abs(float(req.tp) - float(reference)) / stop_distance
        if reward_risk < config.min_reward_risk - 1e-9:
            return self._reject(
                req,
                "REWARD_RISK",
                f"reward:risk {reward_risk:.2f} under minimum {config.min_reward_risk:g}",
            )

        try:
            margin = rt.mcp.call_tool(
                "trade_order_calc_margin",
                {"symbol": req.symbol, "type": req.side, "volume": req.lots},
            ).get("margin")
            free = float((rt.account() or {}).get("margin_free") or 0.0)
            if margin is None:
                return self._reject(req, "MARGIN", "margin requirement unavailable")
            if float(margin) > free:
                return self._reject(req, "MARGIN", f"need {margin}, free {free}")
        except BrokerError as exc:
            return self._reject(req, "MARGIN", f"margin check failed: {exc}")
        except Exception as exc:  # noqa: BLE001 - unknown margin blocks entries
            return self._reject(req, "MARGIN", f"margin check failed: {exc}")

        return OrderResult(True, "OK", "validated")

    # ------------------------------------------------------------------- writes

    def place(self, req: OrderRequest, autonomous: bool = True) -> OrderResult:
        """Validate, send, bind the fill to its ticket, prove it is protected."""
        rt = self._rt
        with rt.execution_lock:
            result = self.validate(req, autonomous=autonomous)
            if not result.ok:
                return result

            # Snapshot before sending, so a send error can be reconciled against
            # positions that are genuinely new. Unreadable: do not send.
            try:
                before = {str(p["ticket"]) for p in rt.positions(req.symbol)}
            except BrokerError as exc:
                return self._reject(req, "BROKER", f"cannot read positions: {exc}")

            if not rt.store.begin_order(
                req.decision_id,
                req.symbol,
                req.side,
                req.lots,
                req.sl,
                req.tp,
                req.comment,
                draft_id=req.draft_id,
                requested_price=req.requested_price,
            ):
                return self._reject(req, "DUPLICATE", "decision already submitted")

            position: dict[str, Any] | None = None
            try:
                sent: Any = broker.send_market_order(
                    rt.mcp,
                    req.symbol,
                    req.side,
                    req.lots,
                    req.sl,
                    req.tp,
                    req.comment,
                )
            except Exception as exc:  # noqa: BLE001 - record exactly what the broker said
                # A transport error can arrive after MT5 accepted the order:
                # look at the terminal before recording a failure.
                position = self._await_new_position(req.symbol, before, timeout_s=2.0)
                if position is None:
                    rt.store.update_order(
                        req.decision_id,
                        state="failed",
                        error=str(exc),
                        broker_json=json.dumps({"error": str(exc)}),
                    )
                    self._event("order.send_failed", req, {"error": str(exc)})
                    return OrderResult(False, "BROKER", str(exc), attempted=True)
                sent = {"reconciled_after_error": str(exc), "position_id": position["ticket"]}
                order_id, ticket = None, str(position["ticket"])
            else:
                order_id, position_id = broker.extract_order_ticket(sent)
                ticket = position_id or order_id
                if not ticket:
                    rt.store.update_order(
                        req.decision_id,
                        state="unconfirmed",
                        broker_json=json.dumps(sent, default=str),
                    )
                    return OrderResult(
                        False, "UNRESOLVED", "broker returned no ticket",
                        attempted=True, broker_response=sent,
                    )

            rt.store.update_order(
                req.decision_id,
                state="sent",
                ticket=order_id,
                position_id=ticket,
                broker_json=json.dumps(sent, default=str),
            )

            position = position or self._await_position_by_ticket(
                req.symbol, ticket, timeout_s=5.0
            )
            if position is None:
                rt.store.update_order(
                    req.decision_id,
                    state="unconfirmed",
                    error="no position matched the returned ticket",
                )
                return OrderResult(
                    False, "UNRESOLVED", "no position matched the returned ticket",
                    attempted=True, broker_response=sent,
                )

            if not self._is_protected(position, req, rt):
                # One repair attempt, then flatten rather than leave naked risk.
                try:
                    broker.modify_position_sl_tp(
                        rt.mcp, req.symbol, ticket, req.sl, req.tp
                    )
                except BrokerError as exc:
                    self._event("order.protection_retry_failed", req, {"error": str(exc)})
                refreshed = self._await_position_by_ticket(req.symbol, ticket, timeout_s=2.0)
                if refreshed is None or not self._is_protected(refreshed, req, rt):
                    try:
                        broker.close_position(rt.mcp, req.symbol, ticket)
                    except BrokerError as exc:
                        self._event("order.flatten_failed", req, {"error": str(exc)})
                    rt.store.update_order(
                        req.decision_id, state="failed", error="SL/TP missing; position closed"
                    )
                    self._event("order.protection_failed", req, {"ticket": ticket})
                    return OrderResult(
                        False,
                        "PROTECTION_FAILED",
                        "fill arrived without SL/TP; position closed",
                        position_ticket=ticket,
                        unprotected=True,
                        attempted=True,
                        broker_response=sent,
                    )
                position = refreshed

            fill_price = position.get("price_open")
            rt.store.update_order(req.decision_id, state="filled", filled_price=fill_price)
            self._event("order.filled", req, {"ticket": ticket, "price": fill_price})
            return OrderResult(
                True,
                "OK",
                "filled and protected",
                position_ticket=ticket,
                fill_price=fill_price,
                attempted=True,
                position=position,
                broker_response=sent,
            )

    def close(self, ticket: str, reason: str = "MANUAL") -> OrderResult:
        rt = self._rt
        try:
            position = next(
                (p for p in rt.positions() if str(p["ticket"]) == str(ticket)), None
            )
        except BrokerError as exc:
            return OrderResult(False, "BROKER", str(exc))
        if position is None:
            return OrderResult(False, "UNRESOLVED", f"no open position {ticket}")

        # Kill switch allows closes (reducing risk)
        # No kill switch check needed here - always allow close

        with rt.execution_lock:
            try:
                broker.close_position(rt.mcp, position["symbol"], str(ticket))
            except BrokerError as exc:
                return OrderResult(False, "BROKER", str(exc))
        rt.store.append_agent_event(
            "position.close_requested",
            symbol=position["symbol"],
            payload={"ticket": str(ticket), "reason": reason},
        )
        return OrderResult(True, "OK", "close sent", position_ticket=str(ticket))

    def _draft_atr(self, req: OrderRequest) -> float | None:
        if not req.draft_id:
            return None
        draft = self._rt.store.get_draft(req.draft_id)
        analysis = self._rt.store.get_analysis(draft["analysis_id"]) if draft else None
        atr = float((analysis or {}).get("atr") or 0.0)
        return atr if atr > 0 else None

    def modify(
        self, ticket: str, sl: float | None, tp: float | None
    ) -> OrderResult:
        rt = self._rt
        try:
            position = next(
                (p for p in rt.positions() if str(p["ticket"]) == str(ticket)), None
            )
        except BrokerError as exc:
            return OrderResult(False, "BROKER", str(exc))
        if position is None:
            return OrderResult(False, "UNRESOLVED", f"no open position {ticket}")

        side = str(position.get("side", "")).upper()
        current_sl = position.get("sl")
        current_tp = position.get("tp")
        # A stop never moves away from the entry once the trade is on: that is
        # adding risk to a trade after the fact. Applies always, not only under
        # the kill switch.
        if sl is not None and current_sl:
            if (side == "BUY" and sl < current_sl) or (side == "SELL" and sl > current_sl):
                return OrderResult(False, "SL_WIDEN", "a stop never moves away from the entry")

        # Kill switch: also refuse to push the target further out.
        if rt.kill_switch():
            if tp is not None and current_tp is not None:
                if side == "BUY" and tp < current_tp:
                    return OrderResult(False, "KILL_SWITCH", "modification widens TP (increases risk)")
                if side == "SELL" and tp > current_tp:
                    return OrderResult(False, "KILL_SWITCH", "modification widens TP (increases risk)")

        with rt.execution_lock:
            try:
                broker.modify_position_sl_tp(
                    rt.mcp, position["symbol"], str(ticket), sl, tp
                )
            except BrokerError as exc:
                return OrderResult(False, "BROKER", str(exc))
        return OrderResult(True, "OK", "modify sent", position_ticket=str(ticket))

    def _reject(self, req: OrderRequest, code: str, detail: str) -> OrderResult:
        self._event("order.rejected", req, {"code": code, "detail": detail})
        return OrderResult(False, code, detail)

    def _event(self, kind: str, req: OrderRequest, payload: dict[str, Any]) -> None:
        try:
            self._rt.store.append_agent_event(
                kind,
                severity="warning" if not kind.endswith("filled") else "info",
                symbol=req.symbol,
                decision_id=req.decision_id,
                payload=payload,
            )
        except Exception:  # noqa: BLE001 - audit must not break execution
            pass

    def _await_new_position(
        self, symbol: str, before: set[str], timeout_s: float
    ) -> dict[str, Any] | None:
        """A position on ``symbol`` that was not open before the send."""
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            try:
                for position in self._rt.positions(symbol):
                    if str(position["ticket"]) not in before:
                        return position
            except BrokerError:
                pass
            time.sleep(0.1)
        return None

    def _await_position_by_ticket(
        self, symbol: str, ticket: str, timeout_s: float
    ) -> dict[str, Any] | None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            try:
                for position in self._rt.positions(symbol):
                    if str(position["ticket"]) == str(ticket):
                        return position
            except BrokerError:
                pass
            time.sleep(0.1)
        return None

    @staticmethod
    def _valid_lots(lots: float, spec: Any) -> bool:
        if lots <= 0 or lots < spec.volume_min - 1e-12 or lots > spec.volume_max + 1e-12:
            return False
        step = spec.volume_step or 0.01
        steps = lots / step
        return abs(steps - round(steps)) < 1e-6

    @staticmethod
    def _valid_stops(req: OrderRequest, spec: Any, reference: float) -> bool:
        minimum = (spec.stops_level or 0) * spec.point
        buy = req.side.lower() == "buy"
        if buy:
            if not (req.sl < reference < req.tp):
                return False
        else:
            if not (req.tp < reference < req.sl):
                return False
        if minimum and abs(reference - req.sl) < minimum:
            return False
        if minimum and abs(req.tp - reference) < minimum:
            return False
        return True

    @staticmethod
    def _is_protected(position: dict[str, Any], req: OrderRequest, rt: Any) -> bool:
        point = float(rt.spec(req.symbol).point)
        tolerance = max(point, 1e-9)
        sl = position.get("sl")
        tp = position.get("tp")
        if sl is None or tp is None:
            return False
        return abs(float(sl) - req.sl) <= tolerance and abs(float(tp) - req.tp) <= tolerance
