"""Analysis: Kronos measurement, and the dashboard's "Analyse" job.

``measure`` runs the Kronos analysis for the last closed bar (cached per bar)
and stores numbers only. The dashboard job measures, then asks the LLM for a
decision on the symbol in operator mode (read and prepare tools, never
execute): the operator confirms any order it proposes.
"""

from __future__ import annotations

import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from backend.ignite.analysis.graph import DEFAULT_HORIZON, DEFAULT_LOOKBACK, run_analysis
from backend.ignite.market.bars import fetch_bars
from backend.ignite.services.runtime import Job, Runtime


class AnalysisError(ValueError):
    pass


def measure(
    rt: Runtime,
    symbol: str,
    timeframe: str,
    *,
    horizon: int | None = None,
    samples: int = 25,
    progress: Callable[[str, str, int], None] | None = None,
) -> tuple[str, bool]:
    """Kronos analysis of the last closed bar. Returns (analysis_id, cached)."""
    if timeframe not in DEFAULT_LOOKBACK:
        raise AnalysisError(f"unsupported timeframe {timeframe!r}")
    lookback = DEFAULT_LOOKBACK[timeframe]
    if progress:
        progress("bars", f"fetching {lookback} closed {timeframe} bars", 8)
    bars = fetch_bars(rt.mcp, rt.clock(), symbol, timeframe, lookback)
    cached = rt.store.find_analysis_for_bar(symbol, timeframe, str(bars["time"].iloc[-1]))
    if cached is not None:
        return cached["id"], True

    bid, ask = rt.quote(symbol)
    calendar_events: list[dict[str, Any]] = []
    try:
        now = datetime.now(timezone.utc)
        calendar_events = rt.news.calendar(now - timedelta(hours=2), now + timedelta(hours=2))
    except Exception:  # noqa: BLE001 - the blackout guard still applies at send time
        calendar_events = []

    result = run_analysis(
        rt.mcp,
        rt.clock(),
        rt.forecast,
        symbol,
        timeframe,
        horizon=horizon or DEFAULT_HORIZON[timeframe],
        samples=samples,
        bars=bars,
        realtime_price=(bid + ask) / 2.0,
        calendar_events=calendar_events,
        progress=progress,
    )
    rt.store.save_analysis(result)
    return result.analysis_id, False


def start_analysis(
    rt: Runtime,
    symbol: str,
    timeframe: str,
    horizon: int | None = None,
    samples: int = 25,
) -> Job:
    if timeframe not in DEFAULT_LOOKBACK:
        raise AnalysisError(f"unsupported timeframe {timeframe!r}")
    if not 1 <= samples <= 100:
        raise AnalysisError("samples must be between 1 and 100")
    if horizon is not None and not 1 <= horizon <= 64:
        raise AnalysisError("horizon must be between 1 and 64")
    if not symbol:
        raise AnalysisError("symbol is required")

    job = Job(
        id=uuid.uuid4().hex,
        symbol=symbol,
        timeframe=timeframe,
        status="running",
        step="queued",
        message="queued",
        pct=1,
    )
    rt.register_job(job)
    rt.events.publish(
        "analysis.started",
        {"job_id": job.id, "symbol": symbol, "timeframe": timeframe},
    )
    thread = threading.Thread(
        target=_worker, args=(rt, job, horizon, samples), name=f"analysis-{job.id[:8]}"
    )
    thread.daemon = True
    thread.start()
    return job


def _worker(rt: Runtime, job: Job, horizon: int | None, samples: int) -> None:
    from backend.ignite.agent.engine import AgentEngine

    try:
        # Kronos fills the first 60%, the LLM's decision the rest.
        analysis_id, cached = measure(
            rt,
            job.symbol,
            job.timeframe,
            horizon=horizon,
            samples=samples,
            progress=lambda step, message, pct: rt.job_progress(job, step, message, pct * 6 // 10),
        )
        job.analysis_id = analysis_id
        job.cached = cached
        rt.job_progress(job, "agent", "the agent is weighing the evidence", 65)
        AgentEngine(rt, rt.config()).analyse_symbol(
            job.symbol, job.timeframe, operator_analysis_id=analysis_id
        )
        decision = rt.store.decision_for_analysis(analysis_id) or {}
        job.status = "done"
        job.step = "done"
        job.message = "the agent decided"
        job.pct = 100
        rt.events.publish(
            "analysis.done",
            {
                "job_id": job.id,
                "analysis_id": analysis_id,
                "cached": cached,
                "symbol": job.symbol,
                "timeframe": job.timeframe,
                "decision": decision.get("decision"),
            },
        )
    except Exception as exc:  # noqa: BLE001 - the job owns its failure
        job.status = "failed"
        job.error = str(exc)
        job.step = "failed"
        rt.events.publish(
            "analysis.failed",
            {
                "job_id": job.id,
                "symbol": job.symbol,
                "timeframe": job.timeframe,
                "error": str(exc),
            },
        )
