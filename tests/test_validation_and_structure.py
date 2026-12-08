"""Tests for market structure and the Kronos forecast statistics."""

from __future__ import annotations

import numpy as np
import pandas as pd

from backend.ignite.analysis.forecast import desk_notes, forecast_stats
from backend.ignite.market.structure import compute_structure


def test_structure_reading_contains_levels_and_vwap():
    rows = []
    for index in range(60):
        close = 1900.0 + index * 0.2
        rows.append(
            {
                "time": pd.Timestamp("2026-01-01", tz="UTC") + pd.Timedelta(minutes=15 * index),
                "open": close - 0.1,
                "high": close + 0.3,
                "low": close - 0.3,
                "close": close,
                "volume": 100 + index,
                "spread": 10,
            }
        )
    frame = pd.DataFrame(rows)
    structure = compute_structure(frame)
    assert structure["atr"] > 0
    assert structure["vwap"] > 0
    assert "swing_highs" in structure and "swing_lows" in structure


def test_forecast_stats_and_notes_measure_without_a_verdict():
    """Kronos output is evidence: numbers and plain notes, never a side."""
    paths = np.array([[100.0, 104.0], [100.0, 102.0], [100.0, 97.0], [100.0, 105.0]])
    stats = forecast_stats(paths, last_close=100.0, atr=4.0)
    assert stats.p_up == 0.75
    assert stats.edge == 2.0 and stats.edge_atr == 0.5
    assert not hasattr(stats, "side")

    notes = desk_notes(
        stats,
        trend="down",
        last_close=100.0,
        atr=4.0,
        realtime_price=98.0,
        calendar_events=[
            {"name": "NFP", "impact": "high", "actual": 250, "forecast": 180},
            {"name": "minor", "impact": "low", "actual": 1, "forecast": 2},
        ],
    )
    assert notes[1] == "EMA trend: down"
    assert "-0.50 ATR" in notes[2]
    assert notes[3] == "NFP: actual above forecast"
    assert len(notes) == 4
    assert not any(word in " ".join(notes).lower() for word in ("buy", "sell", "long", "short"))
