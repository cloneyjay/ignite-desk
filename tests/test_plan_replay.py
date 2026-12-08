"""plan_replay: deterministic odds from same-time-of-day bootstrap + history."""

from __future__ import annotations

import json
from datetime import datetime, time, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from backend.ignite.analysis.replay import Plan, ReplayError, replay_plan

NY_WINTER = timedelta(hours=-5)
START, FLAT = time(3, 0), time(16, 30)


def _bars(sessions: int = 30, seed: int = 7, drift: float = 0.0) -> pd.DataFrame:
    """Full weekday sessions of M5 bars (00:00-23:55 New York), UTC times."""
    rng = np.random.default_rng(seed)
    rows, price = [], 4000.0
    day = datetime(2026, 1, 5)  # Monday
    made = 0
    while made < sessions:
        if day.weekday() < 5:
            for slot in range(288):
                ny = day + timedelta(minutes=5 * slot)
                move = rng.normal(drift, 0.6)
                open_, close = price, price + move
                high = max(open_, close) + abs(rng.normal(0, 0.3))
                low = min(open_, close) - abs(rng.normal(0, 0.3))
                rows.append({"time": ny - NY_WINTER, "open": open_, "high": high, "low": low, "close": close})
                price = close
            made += 1
        day += timedelta(days=1)
    return pd.DataFrame(rows)


def _entry_utc(bars: pd.DataFrame, ny_hour: int = 10) -> datetime:
    last_day = (pd.to_datetime(bars["time"]).iloc[-1] + NY_WINTER).date()
    ny = datetime.combine(last_day + timedelta(days=1), time(ny_hour, 0))
    while ny.weekday() >= 5:
        ny += timedelta(days=1)
    return (ny - NY_WINTER).replace(tzinfo=timezone.utc)


def _run(bars, plan, **kw):
    return replay_plan(
        bars, plan, entry_utc=kw.pop("entry_utc", _entry_utc(bars)),
        entry_start=START, flat_by=FLAT, replays=kw.pop("replays", 2000), **kw,
    )


def test_same_seed_same_odds():
    bars = _bars()
    plan = Plan("long", 4000.0, 3995.0, 4010.0)
    assert _run(bars, plan) == _run(bars, plan)


def test_odds_add_up_and_history_covers_every_session():
    bars = _bars()
    out = _run(bars, Plan("long", 4000.0, 3995.0, 4010.0))
    assert out["target_first"] + out["stop_first"] + out["neither_by_flat_by"] == pytest.approx(1.0)
    h = out["history"]
    assert h["target"] + h["stop"] + h["neither"] == h["sessions"] == out["sessions_in_pool"] == 30
    assert out["steps_to_flat_by"] == (16 * 60 + 30 - 10 * 60) // 5


def test_close_target_beats_far_target():
    bars = _bars()
    near = _run(bars, Plan("long", 4000.0, 3990.0, 4001.0))
    far = _run(bars, Plan("long", 4000.0, 3999.0, 4050.0))
    assert near["target_first"] > 0.8
    assert far["stop_first"] > 0.8


def test_short_mirrors_long_in_an_up_drift():
    bars = _bars(drift=0.05)
    long = _run(bars, Plan("long", 4000.0, 3995.0, 4005.0))
    short = _run(bars, Plan("short", 4000.0, 4005.0, 3995.0))
    assert long["target_first"] > short["target_first"]
    assert long["average_r"] > short["average_r"]


def test_verdict_compares_against_break_even():
    bars = _bars()
    out = _run(bars, Plan("long", 4000.0, 3999.0, 4050.0))
    assert out["verdict"].startswith("Strongly toward the stop")


@pytest.mark.parametrize(
    "plan, kwargs, message",
    [
        (Plan("long", 4000.0, 4005.0, 4010.0), {}, "stop < entry < target"),
        (Plan("short", 4000.0, 3995.0, 3990.0), {}, "target < entry < stop"),
        (Plan("long", 4000.0, 3995.0, 4010.0), {"ny_hour": 17}, "outside the session"),
    ],
)
def test_bad_plans_are_refused(plan, kwargs, message):
    bars = _bars()
    with pytest.raises(ReplayError, match=message):
        _run(bars, plan, entry_utc=_entry_utc(bars, kwargs.get("ny_hour", 10)))


def test_too_few_sessions_is_refused():
    bars = _bars(sessions=10)
    with pytest.raises(ReplayError, match="complete past sessions"):
        _run(bars, Plan("long", 4000.0, 3995.0, 4010.0))


def test_incomplete_sessions_are_dropped():
    bars = _bars(sessions=25)
    ny = pd.to_datetime(bars["time"]) + NY_WINTER
    first_day = ny.dt.date.iloc[0]
    gap = (ny.dt.date == first_day) & (ny.dt.hour == 12)  # one hour missing on day one
    out = _run(bars[~gap].reset_index(drop=True), Plan("long", 4000.0, 3995.0, 4010.0))
    assert out["sessions_in_pool"] == 24


# ---------------------------------------------------------------- the tool + entry gate

def _draft(rt, side="long", ref=4000.0, sl=3995.0, tp=4010.0):
    from tests.test_execution import seed_draft

    _, draft_id = seed_draft(rt)
    rt.store._conn.execute(
        "UPDATE drafts SET side=?, reference_price=?, sl=?, tp=? WHERE id=?",
        (side, ref, sl, tp, draft_id),
    )
    return draft_id


def test_tool_replays_the_draft_and_stores_the_result(rt, monkeypatch):
    import asyncio

    from backend.ignite.market import bars as bar_mod

    bars = _bars()
    monkeypatch.setattr(bar_mod, "fetch_bars", lambda *a, **k: bars)
    monkeypatch.setattr(type(rt), "now_utc", lambda self: _entry_utc(bars))
    draft_id = _draft(rt)
    out = asyncio.run(rt.tool_registry.get("plan_replay").handler(rt, {"draft_id": draft_id}))
    assert out["draft_id"] == draft_id and out["side"] == "long"
    stored = json.loads(rt.store.get_draft(draft_id)["replay_json"])
    assert stored["target_first"] == out["target_first"]


def test_sessions_across_a_daylight_saving_change_all_count():
    """UTC bars on both sides of 1 Nov 2026 (EDT -> EST) map to the same NY session."""
    from zoneinfo import ZoneInfo

    ny_tz = ZoneInfo("America/New_York")
    rng = np.random.default_rng(3)
    rows, price, day, made = [], 4000.0, datetime(2026, 10, 12), 0
    while made < 30:
        if day.weekday() < 5:
            for slot in range(288):
                if 204 <= slot < 216:  # gold's 17:00-18:00 New York daily break
                    continue
                local = (day + timedelta(minutes=5 * slot)).replace(tzinfo=ny_tz)
                move = rng.normal(0, 0.6)
                rows.append({"time": local.astimezone(timezone.utc).replace(tzinfo=None),
                             "open": price, "high": max(price, price + move) + 0.2,
                             "low": min(price, price + move) - 0.2, "close": price + move})
                price += move
            made += 1
        day += timedelta(days=1)
    bars = pd.DataFrame(rows)
    entry = datetime(2026, 11, 23, 15, 0, tzinfo=timezone.utc)  # 10:00 New York (EST)
    out = replay_plan(bars, Plan("long", 4000.0, 3995.0, 4010.0), entry_utc=entry,
                      entry_start=START, flat_by=FLAT, replays=500)
    assert out["sessions_in_pool"] == 30
