"""Price watches: how the agent asks to be woken before its next cycle.

A cycle decision may leave one watch per symbol: a price above and/or below.
A job checks quotes every position-check interval and wakes one cycle for that
symbol when the price crosses. A watch cannot trade: the woken cycle passes
every guard like any other. It fires once, is replaced by the symbol's next
decision, and lapses once no cycle could act (entries closed and nothing to
manage, or flat-by).
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

from backend.ignite.agent.decision import Watch

SETTING = "agent_watches"
# A crossing wakes a symbol at most this often, so a level the price hovers on
# cannot turn into a cycle a minute. Provisional default.
WAKE_COOLDOWN = timedelta(minutes=10)


def watches(rt: Any) -> dict[str, dict[str, Any]]:
    try:
        rows = json.loads(rt.store.setting(SETTING) or "{}")
    except (TypeError, ValueError):  # unreadable: no watches, never a failed cycle
        return {}
    return rows if isinstance(rows, dict) else {}


def _save(rt: Any, rows: dict[str, dict[str, Any]]) -> None:
    rt.store.set_setting(SETTING, json.dumps(rows))


def clear_all(rt: Any) -> None:
    if watches(rt):
        _save(rt, {})


def set_watch(rt: Any, symbol: str, watch: Watch | None, now: datetime) -> str | None:
    """Replace the symbol's watch. Returns why a level was dropped, if one was.

    A level the price is already past would fire at once, so it is dropped.
    """
    rows = watches(rt)
    rows.pop(symbol, None)
    dropped = None
    if watch is not None and (watch.above is not None or watch.below is not None):
        bid, ask = rt.quote(symbol)
        above, below = watch.above, watch.below
        if above is not None and bid >= above:
            dropped, above = f"above {above:g} already crossed (bid {bid:g})", None
        if below is not None and ask <= below:
            dropped, below = f"below {below:g} already crossed (ask {ask:g})", None
        if above is not None or below is not None:
            rows[symbol] = {
                "above": above,
                "below": below,
                "note": watch.note[:200],
                "set_at": now.isoformat(),
            }
    _save(rt, rows)
    return dropped


def due(rt: Any, now: datetime) -> list[tuple[str, str]]:
    """Symbols whose watch the price has crossed: (symbol, reason).

    Removes nothing: the caller pops a watch only once its cycle can run.
    """
    fired = []
    for symbol, row in watches(rt).items():
        last = rt.store.agent_decisions(limit=1, symbol=symbol)
        if last and now - datetime.fromisoformat(last[0]["created_at"]) < WAKE_COOLDOWN:
            continue
        try:
            bid, ask = rt.quote(symbol)
        except Exception:  # noqa: BLE001 - no quote, try next check
            continue
        if row.get("above") is not None and bid >= row["above"]:
            fired.append((symbol, f"bid {bid:g} crossed above {row['above']:g}"))
        elif row.get("below") is not None and ask <= row["below"]:
            fired.append((symbol, f"ask {ask:g} crossed below {row['below']:g}"))
    return fired


def pop(rt: Any, symbol: str) -> dict[str, Any] | None:
    rows = watches(rt)
    row = rows.pop(symbol, None)
    _save(rt, rows)
    return row


def describe(row: dict[str, Any] | None) -> str:
    if not row:
        return "none"
    parts = []
    if row.get("above") is not None:
        parts.append(f"above {row['above']:g}")
    if row.get("below") is not None:
        parts.append(f"below {row['below']:g}")
    note = f" ({row['note']})" if row.get("note") else ""
    return " / ".join(parts) + note
