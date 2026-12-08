"""Plan replay: honest odds for one trade plan before it is sent.

Method adapted from the Time Machine in github.com/Jakeschincariol/day-trader-skill
(MIT): rebuild the rest of the session many times from the symbol's own recent
bars, plus re-run the same plan geometry on every past session.

For gold day trading:
- The pool is every complete past New York session: M5 bars from
  ``entry_start`` to ``flat_by``. Each bar becomes four ratios to the previous
  close (open, high, low, close).
- One replay walks from the entry to flat-by. Each step draws a past bar from
  the same time of day (plus or minus ``window`` bars) of a random past session
  and scales it to the current price. Stop is checked before target, so a bar
  touching both counts as a loss. A gap through the stop still counts as -1R;
  a real fill can be worse.
- History: the same entry time and the same stop/target distances (as a
  fraction of price) applied to every past session's real bars.

Bar times are UTC converted with the broker's current server offset. Time of
day is taken as ``utc + ny_offset`` with the *current* New York offset, which
is exact when the broker's server clock follows New York daylight saving
(the common UTC+2/UTC+3 setup) and off by one hour for older bars otherwise.

This is a simulation from recent history, not a prediction.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta

import numpy as np
import pandas as pd

BAR_MINUTES = 5
MIN_SESSIONS = 20


class ReplayError(ValueError):
    """The plan or the data cannot support a fair replay."""


@dataclass(frozen=True)
class Plan:
    side: str  # "long" | "short"
    entry: float
    sl: float
    tp: float

    @property
    def risk(self) -> float:
        return abs(self.entry - self.sl)

    @property
    def reward_r(self) -> float:
        return abs(self.tp - self.entry) / self.risk


def _minutes(value: time) -> int:
    return value.hour * 60 + value.minute


def _sessions(bars: pd.DataFrame, ny_offset: timedelta, start: time, flat: time):
    """Complete weekday sessions as ratio arrays [S, K, 4] and closes [S, K+1]."""
    first = _minutes(start) // BAR_MINUTES
    last = _minutes(flat) // BAR_MINUTES  # exclusive: the bar ending at flat-by is last - 1
    slots = last - first
    ny = pd.to_datetime(bars["time"]) + ny_offset
    frame = pd.DataFrame(
        {
            "date": ny.dt.date,
            "slot": (ny.dt.hour * 60 + ny.dt.minute) // BAR_MINUTES,
            "weekday": ny.dt.day_of_week,
            "open": bars["open"].astype(float).to_numpy(),
            "high": bars["high"].astype(float).to_numpy(),
            "low": bars["low"].astype(float).to_numpy(),
            "close": bars["close"].astype(float).to_numpy(),
        }
    )
    ratios, closes, dates = [], [], []
    for date, day in frame[frame["weekday"] < 5].groupby("date"):
        day = day.set_index("slot")
        needed = range(first - 1, last)  # the bar before the session gives the first previous close
        if not all(slot in day.index for slot in needed):
            continue
        rows = day.loc[list(needed)]
        prev = rows["close"].to_numpy()[:-1]
        body = rows.iloc[1:]
        ratios.append(np.stack([body[c].to_numpy() / prev for c in ("open", "high", "low", "close")], axis=1))
        closes.append(rows["close"].to_numpy())
        dates.append(date)
    if not ratios:
        return np.empty((0, slots, 4)), np.empty((0, slots + 1)), [], first
    return np.stack(ratios), np.stack(closes), dates, first


def _walk(plan: Plan, opens, highs, lows, closes) -> np.ndarray:
    """R outcome per path; inputs are [N, T] price arrays from the entry onward."""
    long = plan.side == "long"
    stop_hit = lows <= plan.sl if long else highs >= plan.sl
    target_hit = highs >= plan.tp if long else lows <= plan.tp
    steps = stop_hit.shape[1]
    first_stop = np.where(stop_hit.any(axis=1), stop_hit.argmax(axis=1), steps)
    first_target = np.where(target_hit.any(axis=1), target_hit.argmax(axis=1), steps)
    final = closes[:, -1]
    open_r = ((final - plan.entry) if long else (plan.entry - final)) / plan.risk
    return np.where(
        first_stop <= first_target,
        np.where(first_stop < steps, -1.0, open_r),
        plan.reward_r,
    )


def _verdict(target: float, stop: float, reward_r: float) -> str:
    """Judge the decided replays by expectancy in R: share x (1 + R) - 1.

    At 1R the thresholds match "points from break-even" (0.1R = 5 points,
    0.3R = 15 points); unlike points, they stay honest for large targets.
    """
    hit = target + stop
    if hit < 0.05:
        return "Almost every replay was still open at flat-by: the close decides this trade, not the stop or target."
    share = target / hit
    breakeven = 1.0 / (1.0 + reward_r)
    edge = share * (1.0 + reward_r) - 1.0
    detail = (
        f"target first in {share:.0%} of decided replays; a {reward_r:.2f}R target "
        f"breaks even at {breakeven:.0%} ({edge:+.2f}R per decided trade)."
    )
    if abs(edge) < 0.1:
        verdict = f"Close to break-even: {detail}"
    else:
        side = "target" if edge > 0 else "stop"
        strength = "Leans" if abs(edge) < 0.3 else "Strongly"
        verdict = f"{strength} toward the {side}: {detail}"
    if 1.0 - hit > 0.4:
        verdict += f" {1.0 - hit:.0%} of replays hit neither; the price at flat-by decides those."
    return verdict


def replay_plan(
    bars: pd.DataFrame,
    plan: Plan,
    *,
    entry_utc: datetime,
    ny_offset: timedelta,
    entry_start: time,
    flat_by: time,
    replays: int = 10_000,
    seed: int = 19,
    window: int = 2,
) -> dict:
    if plan.side not in ("long", "short"):
        raise ReplayError(f"side must be long or short, got {plan.side!r}")
    if plan.risk <= 0:
        raise ReplayError("stop equals entry")
    if plan.side == "long" and not (plan.sl < plan.entry < plan.tp):
        raise ReplayError("a long needs stop < entry < target")
    if plan.side == "short" and not (plan.tp < plan.entry < plan.sl):
        raise ReplayError("a short needs target < entry < stop")

    ratios, real_closes, dates, first = _sessions(bars, ny_offset, entry_start, flat_by)
    sessions, slots = ratios.shape[0], ratios.shape[1]
    if sessions < MIN_SESSIONS:
        raise ReplayError(f"only {sessions} complete past sessions, need {MIN_SESSIONS}")

    entry_ny = entry_utc.replace(tzinfo=None) + ny_offset
    k0 = -(-(_minutes(entry_ny.time()) - _minutes(entry_start)) // BAR_MINUTES)  # ceil
    if k0 < 0 or k0 >= slots:
        raise ReplayError("the entry time is outside the session window")
    today = entry_ny.date()
    keep = [i for i, d in enumerate(dates) if d < today]
    if len(keep) < MIN_SESSIONS:
        raise ReplayError(f"only {len(keep)} complete sessions before today, need {MIN_SESSIONS}")
    ratios, real_closes = ratios[keep], real_closes[keep]
    sessions = len(keep)

    # ---- Monte Carlo: same-time-of-day bootstrap
    rng = np.random.default_rng(seed)
    steps = slots - k0
    pick_session = rng.integers(0, sessions, size=(replays, steps))
    pick_slot = np.clip(
        np.arange(k0, slots)[None, :] + rng.integers(-window, window + 1, size=(replays, steps)),
        0,
        slots - 1,
    )
    drawn = ratios[pick_session, pick_slot]  # [N, T, 4]
    growth = np.cumprod(drawn[:, :, 3], axis=1)
    prev = plan.entry * np.concatenate([np.ones((replays, 1)), growth[:, :-1]], axis=1)
    opens, highs, lows, closes = (prev * drawn[:, :, i] for i in range(4))
    r = _walk(plan, opens, highs, lows, closes)
    target = float(np.mean(r == plan.reward_r))
    stop = float(np.mean(r == -1.0))
    final = closes[:, -1]

    # ---- History: same geometry on each real past session
    scale_sl, scale_tp = plan.sl / plan.entry, plan.tp / plan.entry
    hist_r = []
    for s in range(sessions):
        entry_s = real_closes[s, k0]  # close of the bar before the first replayed slot
        session_plan = Plan(plan.side, entry_s, entry_s * scale_sl, entry_s * scale_tp)
        prev_s = real_closes[s, k0:slots]
        bars_s = ratios[s, k0:slots] * prev_s[:, None]
        hist_r.append(_walk(session_plan, *(bars_s[None, :, i] for i in range(4)))[0])
    hist_r = np.array(hist_r)

    return {
        "replays": replays,
        "seed": seed,
        "sessions_in_pool": sessions,
        "steps_to_flat_by": steps,
        "reward_r": round(plan.reward_r, 3),
        "target_first": round(target, 4),
        "stop_first": round(stop, 4),
        "neither_by_flat_by": round(1 - target - stop, 4),
        "average_r": round(float(r.mean()), 3),
        "price_at_flat_by": {
            "p5": round(float(np.percentile(final, 5)), 2),
            "median": round(float(np.median(final)), 2),
            "p95": round(float(np.percentile(final, 95)), 2),
        },
        "history": {
            "sessions": sessions,
            "target": int(np.sum(hist_r == plan.reward_r)),
            "stop": int(np.sum(hist_r == -1.0)),
            "neither": int(np.sum((hist_r != plan.reward_r) & (hist_r != -1.0))),
            "average_r": round(float(hist_r.mean()), 3),
        },
        "verdict": _verdict(target, stop, plan.reward_r),
        "note": "Simulation from recent sessions, not a prediction. News, gaps and "
        "regime changes can do what these sessions never did. Costs not included.",
    }
