"""Position lifecycle manager for agent-managed positions."""

from __future__ import annotations

import json
from dataclasses import dataclass, fields
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from backend.ignite.agent.config import AgentConfig
from backend.ignite.services.runtime import Runtime


HISTORY_LOOKBACK = timedelta(days=7)


def _initial_risk(rt: Runtime, position: dict[str, Any]) -> tuple[float | None, float | None]:
    """Risk at entry, from the actual fill and the stop it was opened with.

    1R for this position. Unknown (None) when the position has no stop or the
    symbol spec is unavailable: R is then unknown too, never guessed.
    """
    sl = position.get("sl")
    entry = position.get("price_open")
    if not sl or not entry:
        return None, None
    try:
        contract = float(rt.spec(position["symbol"]).contract_size)
    except Exception:  # noqa: BLE001 - unknown spec means unknown risk
        return float(sl), None
    risk = abs(float(entry) - float(sl)) * float(position["lots"]) * contract
    return float(sl), (round(risk, 2) if risk > 0 else None)


def record_close(rt: Runtime, ticket: str, reason: str) -> None:
    """Close the stored position with its real outcome (Goal 5).

    P/L comes from broker deal history; R = net / initial risk. When the
    trade cannot be found or 1R is unknown, the outcome is recorded as
    unknown (NULL) so it never counts as a fabricated 0R loss.
    """
    from backend.ignite.services.broker import closed_trades

    row = rt.store.agent_position(ticket) or {}
    net: float | None = None
    try:
        now = datetime.now(timezone.utc)
        trades = closed_trades(
            rt.mcp, rt.clock(), now - HISTORY_LOOKBACK, now, row.get("symbol")
        )
        match = next((t for t in trades if str(t.get("ticket")) == str(ticket)), None)
        if match is not None:
            net = float(match["net"])
    except Exception:  # noqa: BLE001 - history unavailable: outcome unknown
        net = None
    initial_risk = row.get("initial_risk_usd")
    r_multiple = (
        round(net / float(initial_risk), 4)
        if net is not None and initial_risk and float(initial_risk) > 0
        else None
    )
    rt.store.close_agent_position(ticket, reason, net, r_multiple)


@dataclass
class AgentPosition:
    ticket: str
    symbol: str
    side: str
    entry_price: float
    volume: float
    sl: float | None
    tp: float | None
    trail_sl: float | None
    scale_in_count: int
    scale_out_count: int
    max_favourable_atr: float | None
    max_adverse_atr: float | None
    opened_at: str
    closed_at: str | None
    close_reason: str | None
    realised_pnl: float | None
    r_multiple: float | None
    managed_by_agent: int = 1
    last_managed_at: str | None = None
    status: str = "open"

    @classmethod
    def from_record(cls, record: dict[str, object]) -> "AgentPosition":
        names = {field.name for field in fields(cls)}
        return cls(**{name: record[name] for name in names if name in record})


@dataclass
class PositionAction:
    type: Literal["CLOSE"]
    ticket: str
    reason: str | None = None


class PositionManager:
    """Keeps the record of ignite positions true, and applies the one hard exit.

    Trade management (moving a stop, taking profit early, closing on a changed
    view) belongs to the LLM: its cycles and watches act through the gated
    execute tools, where a stop never widens. This class only syncs positions,
    tracks excursion, records closes with real P/L and R, and closes everything
    when the daily loss limit is hit.
    """

    def __init__(self, rt: Runtime, config: AgentConfig) -> None:
        self.rt = rt
        self.config = config

    def manage_all(self) -> list["PositionAction"]:
        # Bookkeeping runs whatever the switches say: outcomes must be recorded.
        self._sync_positions()
        positions = self.rt.store.agent_positions()
        for row in positions:
            self._update_excursion(AgentPosition.from_record(row))
        if not positions or not self._is_enabled() or self.rt.kill_switch():
            return []
        if not self.rt.ledger.daily().blocked:
            return []
        actions = [
            PositionAction(type="CLOSE", ticket=row["ticket"], reason="DAILY_LOSS_LIMIT")
            for row in positions
        ]
        for action in actions:
            self._apply_action(action)
        return actions

    def _is_enabled(self) -> bool:
        config = self.rt.store.agent_config()
        return bool(config and config.get("enabled"))

    def _sync_positions(self) -> None:
        live = self.rt.positions()
        live_tickets = {str(position["ticket"]) for position in live}
        for position in live:
            if not str(position.get("comment") or "").startswith("ignite "):
                continue
            ticket = str(position["ticket"])
            existing = self.rt.store.agent_position(ticket) or {}
            initial_sl, initial_risk = _initial_risk(self.rt, position)
            self.rt.store.upsert_agent_position(
                {
                    "ticket": ticket,
                    "symbol": position["symbol"],
                    "side": position["side"],
                    "entry_price": position["price_open"],
                    "volume": position["lots"],
                    "sl": position.get("sl"),
                    "tp": position.get("tp"),
                    "opened_at": position["open_time"] or datetime.now(timezone.utc).isoformat(),
                    "managed_by_agent": 1,
                    "trail_sl": existing.get("trail_sl"),
                    "scale_in_count": existing.get("scale_in_count", 0),
                    "scale_out_count": existing.get("scale_out_count", 0),
                    "max_favourable_atr": existing.get("max_favourable_atr"),
                    "max_adverse_atr": existing.get("max_adverse_atr"),
                    "last_managed_at": datetime.now(timezone.utc).isoformat(),
                    # Goal 5 linkage: bind the position to the decision that
                    # created it, resolved once from the orders table on first
                    # sight. First write wins; later syncs preserve it.
                    "decision_id": existing.get("decision_id")
                    or self.rt.store.decision_id_for_ticket(ticket),
                    # First sight only (the store keeps the first value).
                    "initial_sl": initial_sl,
                    "initial_risk_usd": initial_risk,
                }
            )
        for position in self.rt.store.agent_positions():
            if position["ticket"] not in live_tickets:
                record_close(self.rt, position["ticket"], "BROKER_CLOSED")

    def _apply_action(self, action: "PositionAction") -> None:
        """Close through the gateway: the only management write path.

        PRD Invariant #3: agent code never calls broker MCP tools directly.
        """
        try:
            result = self.rt.gateway.close(action.ticket, action.reason or "AGENT_EXIT")
            if not result.ok:
                raise RuntimeError(f"{result.code}: {result.detail}")
            record_close(self.rt, action.ticket, action.reason or "AGENT_EXIT")
            self.rt.store.audit(
                "agent", "position_close", {"ticket": action.ticket, "reason": action.reason}, "ok"
            )
        except Exception as exc:  # noqa: BLE001 - preserve broker failure in audit
            self.rt.store.audit(
                "agent",
                "position_close_failed",
                {"ticket": action.ticket, "reason": action.reason},
                str(exc),
            )

    def _update_excursion(self, pos: AgentPosition) -> None:
        """Update maximum favorable/adverse excursion in ATR terms."""
        atr = self._get_atr(pos.symbol)
        if atr is None or atr == 0:
            return
        
        current_price = self._get_current_price(pos.symbol)
        if current_price is None:
            return
        
        if pos.side.upper() == "BUY":
            move = current_price - pos.entry_price
        else:
            move = pos.entry_price - current_price
        
        move_atr = move / atr
        
        # Update max favourable/adverse
        max_fav = max(0.0, move_atr)
        max_adv = max(0.0, -move_atr)
        
        # Get current values from store
        stored = self.rt.store.agent_position(pos.ticket)
        if stored:
            current_fav = float(stored.get("max_favourable_atr") or 0.0)
            current_adv = float(stored.get("max_adverse_atr") or 0.0)
            
            new_fav = max(current_fav, max_fav)
            new_adv = max(current_adv, max_adv)
            
            if new_fav > current_fav or new_adv > current_adv:
                self.rt.store.upsert_agent_position({
                    "ticket": pos.ticket,
                    "symbol": pos.symbol,
                    "side": pos.side,
                    "entry_price": pos.entry_price,
                    "volume": pos.volume,
                    "sl": pos.sl,
                    "tp": pos.tp,
                    "opened_at": pos.opened_at,
                    "managed_by_agent": pos.managed_by_agent,
                    "trail_sl": pos.trail_sl,
                    "scale_in_count": pos.scale_in_count,
                    "scale_out_count": pos.scale_out_count,
                    "max_favourable_atr": new_fav,
                    "max_adverse_atr": new_adv,
                    "last_managed_at": datetime.now(timezone.utc).isoformat(),
                })

    def _get_atr(self, symbol: str) -> float | None:
        try:
            row = self.rt.store.latest_analysis(symbol, self.config.timeframe)
            if row:
                features = row.get("features")
                if not isinstance(features, dict):
                    features = json.loads(row.get("features_json") or "{}")
                atr = features.get("atr")
                return float(atr) if atr is not None else None
        except Exception:
            pass
        return None

    def _get_current_price(self, symbol: str) -> float | None:
        try:
            bid, ask = self.rt.quote(symbol)
            return (bid + ask) / 2
        except Exception:
            return None
