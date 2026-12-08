"""setup_check: opening-range and level states on closed bars only."""

from __future__ import annotations

from datetime import datetime, time, timedelta

import pandas as pd
import pytest

from backend.ignite.analysis.setups import level_cross, opening_range

NY = timedelta(hours=-5)
DAY = datetime(2026, 1, 6)


def _bars(closes: dict[str, float], highs: dict[str, float] | None = None) -> pd.DataFrame:
    """M5 bars keyed by New York HH:MM; open = previous close; wicks 0.5 unless given."""
    rows, prev = [], None
    for hhmm, close in closes.items():
        ny = datetime.combine(DAY, time.fromisoformat(hhmm))
        open_ = prev if prev is not None else close
        high = (highs or {}).get(hhmm, max(open_, close) + 0.5)
        rows.append({"time": ny - NY, "open": open_, "high": high,
                     "low": min(open_, close) - 0.5, "close": close})
        prev = close
    return pd.DataFrame(rows)


RANGE = {"03:00": 100.0, "03:05": 101.0, "03:10": 100.5}  # high 101.5, low 99.5


def _or(bars, now: str):
    return opening_range(bars, ny_offset=NY, now_ny=datetime.combine(DAY, time.fromisoformat(now)),
                         range_start=time(3, 0), range_minutes=15, bar_minutes=5)


def test_range_forming_until_its_last_bar_closes():
    assert _or(_bars({"03:00": 100.0, "03:05": 101.0}), "03:12")["state"] == "forming"
    assert _or(_bars({"02:25": 100.0}), "02:31")["state"] == "not_started"


def test_wick_through_the_high_is_not_a_trigger():
    bars = _bars({**RANGE, "03:15": 101.2}, highs={"03:15": 103.0})
    out = _or(bars, "03:21")
    assert out["state"] == "waiting"
    assert (out["range_high"], out["range_low"]) == (101.5, 99.5)


def test_first_close_above_triggers_and_later_bars_make_it_late():
    bars = _bars({**RANGE, "03:15": 101.2, "03:20": 102.0, "03:25": 102.4, "03:30": 102.8})
    out = _or(bars, "03:36")
    assert out["state"] == "triggered_up"
    assert out["up"] == {"time_ny": "2026-01-06T03:25", "close": 102.0, "bars_ago": 2, "late": True}
    fresh = _or(bars.iloc[:5], "03:26")
    assert fresh["up"]["late"] is False and fresh["up"]["bars_ago"] == 0


def test_break_below_the_low():
    out = _or(_bars({**RANGE, "03:15": 99.0}), "03:21")
    assert out["state"] == "triggered_down" and out["down"]["close"] == 99.0


def test_level_cross_waits_then_triggers():
    bars = _bars({"09:00": 100.0, "09:05": 100.8, "09:10": 101.3})
    now = datetime.combine(DAY, time(9, 16))
    waiting = level_cross(bars.iloc[:2], ny_offset=NY, now_ny=now, level=101.0,
                          direction="above", since=time(3, 0), bar_minutes=5)
    assert waiting["state"] == "waiting" and waiting["distance"] == pytest.approx(0.2)
    hit = level_cross(bars, ny_offset=NY, now_ny=now, level=101.0,
                      direction="above", since=time(3, 0), bar_minutes=5)
    assert hit["state"] == "triggered" and hit["trigger"]["time_ny"] == "2026-01-06T09:15"


def test_tool_reads_closed_bars(rt, monkeypatch):
    import asyncio

    from backend.ignite.market import bars as bar_mod

    bars = _bars({**RANGE, "03:15": 102.0})
    monkeypatch.setattr(bar_mod, "fetch_bars", lambda *a, **k: bars)
    monkeypatch.setattr(type(rt), "now_utc", lambda self: (datetime.combine(DAY, time(3, 21)) - NY)
                        .replace(tzinfo=__import__("datetime").timezone.utc))
    out = asyncio.run(rt.tool_registry.get("setup_check").handler(
        rt, {"symbol": "XAUUSD", "kind": "opening_range"}))
    assert out["state"] == "triggered_up"
