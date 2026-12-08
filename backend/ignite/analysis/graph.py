"""The analysis graph: bars -> features -> Kronos forecast -> statistics and notes.

Measurement only. It does not pick a side or draft a trade: the LLM reads the
result as evidence and decides (a draft comes from its draft_create).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

import numpy as np
import pandas as pd

from backend.ignite.analysis import features as feat
from backend.ignite.analysis.forecast import ForecastStats, desk_notes, forecast_stats
from backend.ignite.forecasting.client import ForecastClient
from backend.ignite.market.bars import fetch_bars, future_timestamps
from backend.ignite.market.symbols import get_spec
from backend.ignite.market.time import Clock
from backend.ignite.mcp.client import MCPClient

DEFAULT_LOOKBACK = {"M5": 288, "M15": 288, "M30": 288, "H1": 512}
DEFAULT_HORIZON = {"M5": 12, "M15": 12, "M30": 8, "H1": 8}

Progress = Callable[[str, str, int], None]


def _tick(progress: Progress | None, step: str, message: str, pct: int) -> None:
    if progress is not None:
        progress(step, message, pct)


@dataclass
class AnalysisResult:
    analysis_id: str
    created_at: str
    symbol: str
    timeframe: str
    lookback: int
    horizon: int
    samples: int
    model_id: str
    infer_s: float
    last_bar_time: pd.Timestamp
    bars: pd.DataFrame
    features: feat.Features
    paths: np.ndarray
    future: list[pd.Timestamp]
    stats: ForecastStats
    notes: tuple[str, ...]


def run_analysis(
    mcp: MCPClient,
    clock: Clock,
    forecast_client: ForecastClient,
    symbol: str,
    timeframe: str,
    *,
    horizon: int | None = None,
    samples: int = 25,
    bars: pd.DataFrame | None = None,
    realtime_price: float | None = None,
    calendar_events: list[dict[str, object]] | None = None,
    progress: Progress | None = None,
) -> AnalysisResult:
    if timeframe not in DEFAULT_LOOKBACK:
        raise ValueError(f"unsupported timeframe {timeframe!r}")

    lookback = DEFAULT_LOOKBACK[timeframe]
    horizon = horizon or DEFAULT_HORIZON[timeframe]

    _tick(progress, "symbol", f"validating {symbol}", 5)
    get_spec(mcp, symbol)  # fails fast on an unknown symbol

    if bars is None:
        _tick(progress, "bars", f"fetching {lookback} closed {timeframe} bars", 10)
        bars = fetch_bars(mcp, clock, symbol, timeframe, lookback)
    _tick(progress, "features", "computing ATR, EMAs, realised volatility", 20)
    features = feat.compute(bars)
    future = future_timestamps(bars["time"].iloc[-1], timeframe, horizon)

    _tick(progress, "forecast", f"sampling {samples} Kronos paths", 30)
    paths, _stamps, meta = forecast_client.forecast(
        bars,
        future,
        samples=samples,
        lookback=lookback,
        on_progress=lambda done, total: _tick(
            progress,
            "forecast",
            f"forecast {done}/{total} paths",
            30 + int(55 * done / max(total, 1)),
        ),
    )

    _tick(progress, "stats", "summarising the forecast", 90)
    stats = forecast_stats(paths, features.last_close, features.atr)
    notes = desk_notes(
        stats,
        trend=features.trend,
        last_close=features.last_close,
        atr=features.atr,
        realtime_price=realtime_price,
        calendar_events=calendar_events,
    )

    _tick(progress, "done", "analysis complete", 100)

    return AnalysisResult(
        analysis_id=uuid.uuid4().hex,
        created_at=datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        symbol=symbol,
        timeframe=timeframe,
        lookback=lookback,
        horizon=horizon,
        samples=samples,
        model_id=meta["model_id"],
        infer_s=meta["infer_s"],
        last_bar_time=bars["time"].iloc[-1],
        bars=bars,
        features=features,
        paths=paths,
        future=future,
        stats=stats,
        notes=notes,
    )
