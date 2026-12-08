"""Day-trading clock for gold, anchored to New York wall-clock time.

Spot gold and COMEX trade Sunday 18:00 to Friday 17:00 New York time, with a
daily break from 17:00 to 18:00: the rollover, when liquidity is thinnest,
spreads widen several times and overnight swap is charged. In UTC the break
moves by an hour with US daylight saving (21:00 in summer, 22:00 in winter),
so every boundary here is New York time, never a fixed UTC hour.

Day trading means flat before the rollover. Entries are allowed in
[entry_start, last_entry) on weekdays; outside [entry_start, flat_by) any open
position must be closed. Exchange holidays are not modelled: the broker's own
"market closed" state still blocks entries on those days.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

NEW_YORK = ZoneInfo("America/New_York")


@dataclass(frozen=True)
class SessionState:
    ny_time: str
    trading_day: str
    entries_open: bool
    must_be_flat: bool
    minutes_to_last_entry: int | None
    minutes_to_flat: int | None
    reason: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "ny_time": self.ny_time,
            "trading_day": self.trading_day,
            "entries_open": self.entries_open,
            "must_be_flat": self.must_be_flat,
            "minutes_to_last_entry": self.minutes_to_last_entry,
            "minutes_to_flat": self.minutes_to_flat,
            "reason": self.reason,
        }


def hhmm(value: str) -> time:
    hours, minutes = value.split(":")
    return time(int(hours), int(minutes))


def _minutes_until(ny: datetime, boundary: time) -> int:
    target = datetime.combine(ny.date(), boundary, NEW_YORK)
    return max(0, int((target - ny).total_seconds() // 60))


def session_state(now_utc: datetime, config: Any) -> SessionState:
    ny = now_utc.astimezone(NEW_YORK)
    start = hhmm(config.entry_start_ny)
    last = hhmm(config.last_entry_ny)
    flat = hhmm(config.flat_by_ny)
    clock = ny.time()
    weekday = ny.weekday() < 5

    in_day = weekday and start <= clock < flat
    entries_open = weekday and start <= clock < last
    if not weekday:
        reason = "weekend"
    elif clock < start:
        reason = f"before entry window ({config.entry_start_ny} New York)"
    elif clock >= flat:
        reason = f"past flat-by ({config.flat_by_ny} New York)"
    elif clock >= last:
        reason = f"past last entry ({config.last_entry_ny} New York); exits only"
    else:
        reason = "entries open"
    return SessionState(
        ny_time=ny.isoformat(timespec="minutes"),
        trading_day=ny.date().isoformat(),
        entries_open=entries_open,
        must_be_flat=not in_day,
        minutes_to_last_entry=_minutes_until(ny, last) if entries_open else None,
        minutes_to_flat=_minutes_until(ny, flat) if in_day else None,
        reason=reason,
    )


def trading_day_start_utc(now_utc: datetime, config: Any) -> datetime:
    """UTC instant of today's entry_start in New York: the per-day counter reset."""
    ny = now_utc.astimezone(NEW_YORK)
    start = datetime.combine(ny.date(), hhmm(config.entry_start_ny), NEW_YORK)
    if ny < start:
        start -= timedelta(days=1)
    return start.astimezone(timezone.utc)


def session_line(now_utc: datetime, config: Any) -> str:
    """One line the LLM reads every turn: where the day stands and the entry floors."""
    state = session_state(now_utc, config)
    return (
        f"session: {state.reason}; New York {state.ny_time}; "
        f"minutes to last entry {state.minutes_to_last_entry}, "
        f"to flat-by {state.minutes_to_flat}; "
        f"min reward:risk {config.min_reward_risk:g}, "
        f"max {config.max_trades_per_day} entries per day"
    )
