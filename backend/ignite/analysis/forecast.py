"""Kronos forecast statistics and desk notes. Measurement only: no side, no verdict.

The LLM reads these as evidence and decides. Nothing here picks a trade or
blocks one: the guards at send time do the blocking.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

VERSION = "forecast.v1"


@dataclass(frozen=True)
class ForecastStats:
    p_up: float  # share of sampled paths that end above the last close
    edge: float  # mean path end minus the last close, in price
    edge_atr: float
    dispersion: float  # standard deviation of path ends, in price
    target_close: float  # mean path end
    version: str = VERSION


class StatsError(RuntimeError):
    pass


def forecast_stats(paths: np.ndarray, last_close: float, atr: float) -> ForecastStats:
    """paths: shape (samples, horizon), forecast close values."""
    if paths.ndim != 2 or paths.shape[0] < 1:
        raise StatsError(f"expected (samples, horizon) paths, got {paths.shape}")
    if not np.isfinite(paths).all():
        raise StatsError("forecast contains non-finite values")
    if last_close <= 0 or atr <= 0:
        raise StatsError("last_close and atr must be positive")
    ends = paths[:, -1]
    target = float(ends.mean())
    edge = target - last_close
    return ForecastStats(
        p_up=float((ends > last_close).mean()),
        edge=edge,
        edge_atr=edge / atr,
        dispersion=float(ends.std(ddof=1)) if len(ends) > 1 else 0.0,
        target_close=target,
    )


def desk_notes(
    stats: ForecastStats,
    *,
    trend: str,
    last_close: float,
    atr: float,
    realtime_price: float | None = None,
    calendar_events: list[dict[str, object]] | None = None,
) -> tuple[str, ...]:
    """Plain facts beside the forecast, for the LLM to weigh. No conclusions."""
    notes = [
        f"Kronos: {stats.p_up:.0%} of paths end above the last close; "
        f"mean path {stats.edge_atr:+.2f} ATR; dispersion {stats.dispersion / atr:.2f} ATR",
        f"EMA trend: {trend}",
    ]
    if realtime_price is not None and atr > 0:
        notes.append(
            f"live price {(realtime_price - last_close) / atr:+.2f} ATR from the last closed bar"
        )
    surprises = []
    for event in calendar_events or []:
        if str(event.get("impact") or "").lower() != "high":
            continue
        try:
            surprise = float(event["actual"]) - float(event["forecast"])  # type: ignore[arg-type]
        except (KeyError, TypeError, ValueError):
            continue
        if surprise:
            surprises.append(
                f"{event.get('name', 'high-impact event')}: actual "
                f"{'above' if surprise > 0 else 'below'} forecast"
            )
    return tuple(notes + surprises[:2])
