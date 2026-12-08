"""Setup state on closed bars: opening-range breakouts and level crosses.

Rules adapted from trader-entry in github.com/Jakeschincariol/day-trader-skill
(MIT): only a bar that has closed counts; a wick through a level is not a
trigger; the first close beyond the level is the trigger and later closes do
not reset it; a trigger more than one bar old is a late entry, a different
trade. This module reports state; the LLM decides what to do with it.

Bars arrive in UTC; time of day is New York (``utc + ny_offset``).
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

import pandas as pd


def _ny_frame(bars: pd.DataFrame, ny_offset: timedelta) -> pd.DataFrame:
    frame = bars.copy()
    frame["ny"] = pd.to_datetime(frame["time"]) + ny_offset
    return frame


def _first_close_beyond(rows: pd.DataFrame, level: float, above: bool, bar: timedelta):
    hits = rows[rows["close"] > level] if above else rows[rows["close"] < level]
    if hits.empty:
        return None
    first = hits.iloc[0]
    closed_after = int((rows["ny"] > first["ny"]).sum())
    return {
        "time_ny": (first["ny"] + bar).isoformat(timespec="minutes"),
        "close": round(float(first["close"]), 2),
        "bars_ago": closed_after,
        "late": closed_after > 1,
    }


def opening_range(
    bars: pd.DataFrame,
    *,
    ny_offset: timedelta,
    now_ny: datetime,
    range_start: time,
    range_minutes: int,
    bar_minutes: int,
) -> dict:
    frame = _ny_frame(bars, ny_offset)
    bar = timedelta(minutes=bar_minutes)
    day: date = now_ny.date()
    start = datetime.combine(day, range_start)
    end = start + timedelta(minutes=range_minutes)
    today = frame[frame["ny"].dt.date == day]
    in_range = today[(today["ny"] >= start) & (today["ny"] < end)]
    expected = range_minutes // bar_minutes
    base = {"range_start_ny": start.isoformat(timespec="minutes"), "range_minutes": range_minutes}
    if now_ny < end or len(in_range) < expected:
        state = "not_started" if now_ny < start else "forming"
        return {**base, "state": state, "range_bars": f"{len(in_range)} of {expected}"}
    high, low = float(in_range["high"].max()), float(in_range["low"].min())
    after = today[today["ny"] >= end]
    up = _first_close_beyond(after, high, True, bar)
    down = _first_close_beyond(after, low, False, bar)
    last = float(today["close"].iloc[-1]) if not today.empty else None
    if up and down:
        state = "triggered_both"
    elif up:
        state = "triggered_up"
    elif down:
        state = "triggered_down"
    else:
        state = "waiting"
    return {
        **base,
        "state": state,
        "range_high": round(high, 2),
        "range_low": round(low, 2),
        "last_close": None if last is None else round(last, 2),
        "distance_to_high": None if last is None else round(high - last, 2),
        "distance_to_low": None if last is None else round(last - low, 2),
        "up": up,
        "down": down,
    }


def level_cross(
    bars: pd.DataFrame,
    *,
    ny_offset: timedelta,
    now_ny: datetime,
    level: float,
    direction: str,
    since: time,
    bar_minutes: int,
) -> dict:
    if direction not in ("above", "below"):
        raise ValueError("direction must be above or below")
    frame = _ny_frame(bars, ny_offset)
    start = datetime.combine(now_ny.date(), since)
    rows = frame[frame["ny"] >= start]
    hit = _first_close_beyond(rows, level, direction == "above", timedelta(minutes=bar_minutes))
    last = float(rows["close"].iloc[-1]) if not rows.empty else None
    return {
        "level": level,
        "direction": direction,
        "since_ny": start.isoformat(timespec="minutes"),
        "state": "triggered" if hit else "waiting",
        "trigger": hit,
        "last_close": None if last is None else round(last, 2),
        "distance": None if last is None else round(level - last, 2),
    }
