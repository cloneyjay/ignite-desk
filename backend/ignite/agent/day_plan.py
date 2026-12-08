"""Day plan: the agent's own plan for a symbol, kept across cycles for one day.

A cycle decision may write ``plan`` (bias, levels, what would make it act). The
next cycles read it back and keep or revise it; a decision without ``plan``
keeps the current one. It belongs to one New York trading day and is gone the
next: the plan never grows into long-term memory. It is text for the LLM, not
a rule: every entry still needs a draft, a replay and every guard.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from backend.ignite.services.session_clock import NEW_YORK, session_state

SETTING = "agent_day_plans"
MAX_CHARS = 600


def _day(rt: Any, now: datetime) -> str:
    return session_state(now, rt.config()).trading_day


def plans(rt: Any, now: datetime) -> dict[str, dict[str, Any]]:
    """Today's plans by symbol; plans from earlier days are not returned."""
    try:
        rows = json.loads(rt.store.setting(SETTING) or "{}")
    except (TypeError, ValueError):  # unreadable: no plans, never a failed cycle
        return {}
    if not isinstance(rows, dict):
        return {}
    today = _day(rt, now)
    return {s: row for s, row in rows.items() if row.get("day") == today}


def set_plan(rt: Any, symbol: str, text: str | None, now: datetime) -> None:
    """Write the symbol's plan for today. ``None`` keeps the current one."""
    if text is None:
        return
    rows = plans(rt, now)  # drops other days' plans as it rewrites
    text = text.strip()[:MAX_CHARS]
    if text:
        rows[symbol] = {"day": _day(rt, now), "text": text, "updated_at": now.isoformat()}
    else:
        rows.pop(symbol, None)
    rt.store.set_setting(SETTING, json.dumps(rows))


def describe(row: dict[str, Any] | None) -> str:
    if not row:
        return "none yet today: write one in \"plan\"."
    at = datetime.fromisoformat(row["updated_at"]).astimezone(NEW_YORK).strftime("%H:%M")
    return f"(written {at} New York) {row['text']}"
