"""Process-wide runtime: one MCP session, one store, one event bus.

Sync by design. FastAPI runs handlers in a thread pool, and the analysis job
runs in its own thread, so everything here must be thread-safe but must not
touch the event loop directly (the bus handles the hop).
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import httpx
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from backend.ignite.agent.config import AgentConfig
from backend.ignite.analysis.risk import RiskConfig, SymbolSpec
from backend.ignite.config import Settings
from backend.ignite.forecasting.client import ForecastClient
from backend.ignite.knowledge.loader import sync_cards
from backend.ignite.llm.client import LLMClient
from backend.ignite.market import bars as bar_mod
from backend.ignite.market.symbols import (
    add_to_watchlist,
    get_spec,
    quote,
    resolve_symbol,
    spread_points,
)
from backend.ignite.market.time import Clock
from backend.ignite.mcp.client import MCPClient, MCPError
from backend.ignite.services.broker import BrokerError
from backend.ignite.services.config_service import ConfigService
from backend.ignite.agent.tools import ToolRegistry
from backend.ignite.services.events import EventBus
from backend.ignite.services.gateway import AgentExecutionGateway
from backend.ignite.services.ledger import Ledger
from backend.ignite.services.news import NewsService
from backend.ignite.services.session_clock import NEW_YORK, session_state
from backend.ignite.store.db import Store, utc_now

CLOCK_TTL_S = 900
SPEC_TTL_S = 3600


@dataclass
class Job:
    id: str
    symbol: str
    timeframe: str
    status: str = "queued"
    step: str = "queued"
    message: str = ""
    pct: int = 0
    analysis_id: str | None = None
    error: str | None = None
    cached: bool = False
    created_at: str = field(default_factory=utc_now)
    progress: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.id,
            "status": self.status,
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "step": self.step,
            "message": self.message,
            "pct": self.pct,
            "analysis_id": self.analysis_id,
            "error": self.error,
            "cached": self.cached,
            "created_at": self.created_at,
            "progress": list(self.progress),
        }


class Runtime:
    def __init__(
        self,
        settings: Settings,
        mcp_client: MCPClient | Any | None = None,
        forecast_client: ForecastClient | Any | None = None,
        llm_client: LLMClient | Any | None = None,
    ) -> None:
        self.settings = settings
        self.store = Store(settings.db_path)
        self.events = EventBus()
        self.mcp = mcp_client or MCPClient(
            settings.mcp.url, settings.mcp.headers, settings.mcp.timeout_s
        )
        self.forecast = forecast_client or ForecastClient(settings.kronos_worker_url)
        self.llm = llm_client or LLMClient(settings.llm)

        self.knowledge = None
        try:
            self.knowledge = sync_cards(self.store, settings.knowledge_dir)
        except Exception as exc:  # noqa: BLE001 - health reports the failure
            self.knowledge = exc

        self.jobs: dict[str, Job] = {}
        # Re-entrant: execute_draft holds it around gateway.place, which
        # takes it again so direct callers are serialised too.
        self.execution_lock = threading.RLock()

        self._jobs_lock = threading.Lock()
        self._mcp_lock = threading.Lock()
        self._mcp_ready = False
        self._clock: Clock | None = None
        self._clock_ts = 0.0
        self._specs: dict[str, tuple[float, SymbolSpec]] = {}
        self._atr_cache: dict[tuple[str, str], tuple[float, float]] = {}
        self._realised_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._snapshot_ts = 0.0
        self._tokens: dict[str, tuple[str, float]] = {}
        self._tokens_lock = threading.Lock()

        self.news = NewsService(
            self.mcp,
            self.clock,
            pre_minutes=settings.news_pre_minutes,
            post_minutes=settings.news_post_minutes,
            currencies=tuple(
                code.strip().upper()
                for code in settings.news_currencies.split(",")
                if code.strip()
            ),
        )

        self._seed_config = AgentConfig.from_env()
        self.config_service = ConfigService(self.store, self._seed_config, self.events)
        self.ledger = Ledger(self)
        self.gateway = AgentExecutionGateway(self)
        self.tool_registry = ToolRegistry()

        # Scheduler (single trading process)
        self.scheduler = BackgroundScheduler(timezone=timezone.utc)
        self._shutdown = threading.Event()
        self._cycle_lock = threading.Lock()
        self._cycle_running = False

    # ----------------------------------------------------------------- lifecycle

    @property
    def agent_config(self) -> AgentConfig:
        """Backwards-compatible view of the single persisted config."""
        return self.config_service.get()

    def config(self) -> AgentConfig:
        return self.config_service.get()

    def next_cycle_at(self) -> datetime | None:
        """When the scheduler will really run the next cycle (None if it will not)."""
        if not self.config().enabled or not self.scheduler.running:
            return None
        runs = [
            job.next_run_time
            for job in (self.scheduler.get_job("session_open"), self.scheduler.get_job("interval"))
            if job is not None and job.next_run_time is not None
        ]
        return min(runs) if runs else None

    def start(self) -> None:
        """Start the trading scheduler (cycle + supervision + expiry)."""
        if self.scheduler.running:
            return
        config = self.config()
        self.store.set_setting("agent_worker_started", utc_now())

        # Cycle job: session open (New York time, follows US daylight saving) + interval
        start_hour, start_minute = (int(v) for v in config.entry_start_ny.split(":"))
        self.scheduler.add_job(
            self._run_cycle_job,
            CronTrigger(
                day_of_week="mon-fri", hour=start_hour, minute=start_minute,
                timezone=NEW_YORK,
            ),
            id="session_open",
            max_instances=1,
            coalesce=True,
            misfire_grace_time=300,
        )
        self.scheduler.add_job(
            self._run_cycle_job,
            IntervalTrigger(minutes=config.cycle_interval_min, timezone="UTC"),
            id="interval",
            max_instances=1,
            coalesce=True,
            misfire_grace_time=300,
        )

        # Position supervision job
        self.scheduler.add_job(
            self._manage_positions_job,
            IntervalTrigger(seconds=config.position_check_interval_sec, timezone="UTC"),
            id="position_manager",
            max_instances=1,
            coalesce=True,
            misfire_grace_time=60,
        )

        # Day-trading guard: flatten everything outside the session. Its own job
        # so it runs with the agent disabled and the kill switch on.
        self.scheduler.add_job(
            self._session_flatten_job,
            IntervalTrigger(seconds=config.position_check_interval_sec, timezone="UTC"),
            id="session_flatten",
            max_instances=1,
            coalesce=True,
            misfire_grace_time=60,
        )

        # Watches: wake one early cycle for a symbol whose watched level the
        # price crossed (agent/watch.py).
        self.scheduler.add_job(
            self._watch_job,
            IntervalTrigger(seconds=config.position_check_interval_sec, timezone="UTC"),
            id="watches",
            max_instances=1,
            coalesce=True,
            misfire_grace_time=60,
        )

        # Draft expiry job (every 60s)
        self.scheduler.add_job(
            self._expire_stale_drafts,
            IntervalTrigger(seconds=60, timezone="UTC"),
            id="expire_drafts",
            max_instances=1,
            coalesce=True,
            misfire_grace_time=120,
        )

        # Daily evaluation job (Goal 5): baseline comparison after session close
        self.scheduler.add_job(
            self._evaluation_job,
            # 17:30 New York: inside gold's daily break, after every flat-by.
            CronTrigger(day_of_week="mon-fri", hour=17, minute=30, timezone=NEW_YORK),
            id="daily_evaluation",
            max_instances=1,
            coalesce=True,
            misfire_grace_time=600,
        )

        self.scheduler.start()

    def stop(self) -> None:
        """Stop the trading scheduler gracefully."""
        self._shutdown.set()
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)

    def shutdown(self) -> None:
        self.stop()
        try:
            self.mcp.close()
        finally:
            try:
                self.forecast.close()
            finally:
                try:
                    close = getattr(self.llm, "close", None)
                    if close is not None:
                        close()
                finally:
                    self.store.close()

    def _run_cycle_job(self) -> None:
        """Wrapper for cycle execution with single-flight lock."""
        self.store.set_setting("agent_worker_heartbeat", utc_now())
        if not self._cycle_lock.acquire(blocking=False):
            return
        try:
            self._cycle_running = True
            if not self._cycle_useful():
                return
            if not self._shutdown.is_set():
                from backend.ignite.agent.engine import AgentEngine

                engine = AgentEngine(self, self.config())
                engine.run_cycle()
        except Exception as exc:  # noqa: BLE001
            logging.getLogger("ignite.runtime").exception("Cycle failed: %s", exc)
        finally:
            self._cycle_running = False
            self._cycle_lock.release()

    def _cycle_useful(self) -> bool:
        """False when a cycle could do nothing: no entries allowed, nothing to manage."""
        session = session_state(self.now_utc(), self.config())
        return session.entries_open or (
            not session.must_be_flat and bool(self.store.agent_positions())
        )

    def _watch_job(self) -> None:
        """Wake a cycle for crossed watches. Watches lapse once no cycle could act."""
        from backend.ignite.agent import watch as watches

        try:
            config = self.config()
            if not watches.watches(self):
                return
            if not self._cycle_useful():
                watches.clear_all(self)
                return
            if not config.enabled or self.kill_switch():
                return  # kept: it may still fire once the desk is back on
            fired = watches.due(self, self.now_utc())
            if not fired or not self._cycle_lock.acquire(blocking=False):
                return
            try:
                for symbol, _ in fired:
                    watches.pop(self, symbol)
                from backend.ignite.agent.engine import AgentEngine

                AgentEngine(self, config).run_cycle(wakes=dict(fired))
            finally:
                self._cycle_lock.release()
        except Exception as exc:  # noqa: BLE001
            logging.getLogger("ignite.runtime").exception("Watch check failed: %s", exc)

    def _manage_positions_job(self) -> None:
        """Wrapper for position management with lock."""
        self.store.set_setting("agent_worker_heartbeat", utc_now())
        if not self._cycle_lock.acquire(blocking=False):
            return
        try:
            if not self._shutdown.is_set():
                from backend.ignite.agent.position_manager import PositionManager

                mgr = PositionManager(self, self.config())
                mgr.manage_all()
        except Exception as exc:  # noqa: BLE001
            logging.getLogger("ignite.runtime").exception("Position management failed: %s", exc)
        finally:
            self._cycle_lock.release()

    def _session_flatten_job(self) -> None:
        if not self._shutdown.is_set():
            try:
                self.flatten_if_out_of_session()
            except Exception as exc:  # noqa: BLE001
                logging.getLogger("ignite.runtime").exception("Session flatten failed: %s", exc)

    def flatten_if_out_of_session(self) -> list[str]:
        """Close every desk position ("ignite " comment) outside the trading day.

        A guard, not an LLM choice: it ignores the agent's enabled flag and the
        kill switch (closing only reduces risk), and it re-checks every interval
        until the book is flat, so a failed close is retried, never forgotten.
        Returns the tickets it asked to close.
        """
        session = session_state(self.now_utc(), self.config())
        if not session.must_be_flat:
            return []
        from backend.ignite.agent.position_manager import record_close

        closed = []
        for position in self.positions():
            if not str(position.get("comment") or "").startswith("ignite "):
                continue
            ticket = str(position["ticket"])
            result = self.gateway.close(ticket, "SESSION_END")
            if result.ok:
                closed.append(ticket)
                record_close(self, ticket, "SESSION_END")
            else:
                self.store.append_agent_event(
                    "session.flatten_failed",
                    severity="critical",
                    symbol=position.get("symbol"),
                    payload={"ticket": ticket, "code": result.code, "detail": result.detail},
                )
        return closed

    def _expire_stale_drafts(self) -> None:
        """Expire drafts past their expires_at (TTL is applied at draft creation)."""
        try:
            if not self._shutdown.is_set():
                self.store.expire_stale_drafts(utc_now())
        except Exception as exc:  # noqa: BLE001
            logging.getLogger("ignite.runtime").exception("Draft expiry failed: %s", exc)

    def _evaluation_job(self) -> None:
        """Goal 5 daily evaluation: baseline comparison for every watched symbol.

        Runs each day after session close so the autonomy ladder's evidence
        trail grows daily (the desk trades every day; evaluation is not a
        one-off tool run). Failures are audited, never raised into the
        scheduler.
        """
        from backend.ignite.agent.baselines import baseline_report

        if self._shutdown.is_set():
            return
        config = self.config()
        for row in self.store.list_symbols():
            symbol = row["symbol"]
            try:
                report = baseline_report(self, symbol, timeframe=config.timeframe)
                logging.getLogger("ignite.runtime").info(
                    "Baseline report %s: agent %+.2fR, kronos %+.2fR, random %+.2fR",
                    symbol,
                    report["agent"]["sum_r"],
                    report["kronos"]["sum_r"],
                    report["random"]["sum_r"],
                )
                self.store.audit(
                    "agent",
                    "baseline_report",
                    {"symbol": symbol, "timeframe": config.timeframe, "report": report},
                    "ok",
                )
            except Exception as exc:  # noqa: BLE001 - evaluation must not break the desk
                logging.getLogger("ignite.runtime").exception(
                    "Baseline report failed for %s: %s", symbol, exc
                )
                self.store.audit(
                    "agent",
                    "baseline_report_failed",
                    {"symbol": symbol},
                    str(exc),
                )

    # ------------------------------------------------------------------- mode promotion

    def promote_mode(self, target: str, confirm: bool, account_number: str | None = None) -> dict[str, Any]:
        """Promote execution mode to next level (shadow→demo→live)."""
        if not confirm:
            return {"ok": False, "error": "confirmation required"}

        config = self.config()
        current = config.execution_mode

        # Validate operating mode
        if config.operating_mode != "autonomous":
            return {"ok": False, "error": "autonomous operating mode required"}

        # Validate promotion path
        if current == "shadow" and target == "demo":
            pass
        elif current == "demo" and target == "live":
            if not account_number:
                return {"ok": False, "error": "account_number required for live promotion"}
        else:
            return {"ok": False, "error": f"invalid promotion from {current} to {target}"}

        # Goal 5 "earned autonomy": promotion requires measured evidence that
        # meets the pre-committed thresholds (PROMOTION_THRESHOLDS_V1). The
        # operator confirms, but the numbers gate — fail closed without them.
        from backend.ignite.agent.evaluation import promotion_eligibility

        eligibility = promotion_eligibility(
            self.store.agent_position_outcomes(limit=500), current
        )
        if not eligibility["eligible"]:
            unmet = [c["criterion"] for c in eligibility["checks"] if not c["met"]]
            self.store.audit(
                "api",
                "mode_promotion_blocked",
                {"from": current, "to": target, "unmet": unmet},
                "insufficient_evidence",
            )
            return {
                "ok": False,
                "error": "promotion thresholds not met",
                "unmet": unmet,
                "eligibility": eligibility,
            }

        # Update config
        new_config = self.config_service.update({"execution_mode": target})

        # Audit log
        self.store.audit(
            "api",
            "mode_promoted",
            {"from": current, "to": target, "account": account_number, "operator": "api"},
            "ok",
        )
        self.events.publish("mode.promoted", {"from": current, "to": target, "account": account_number})

        return {"ok": True, "mode": target}

    def demote_mode(self, confirm: bool) -> dict[str, Any]:
        """Demote execution mode to shadow."""
        if not confirm:
            return {"ok": False, "error": "confirmation required"}

        config = self.config()
        current = config.execution_mode

        if current == "shadow":
            return {"ok": False, "error": "already in shadow mode"}

        # Update config
        new_config = self.config_service.update({"execution_mode": "shadow"})

        # Audit log
        self.store.audit(
            "api",
            "mode_demoted",
            {"from": current, "to": "shadow", "operator": "api"},
            "ok",
        )
        self.events.publish("mode.demoted", {"from": current, "to": "shadow"})

        return {"ok": True, "mode": "shadow"}

    # Goal 5 autonomy ladder, low end first: demotion steps down one level.
    _MODE_LADDER = ("shadow", "demo", "live")

    def auto_demote(self, reason: str, to_shadow: bool = False) -> dict[str, Any]:
        """Step the execution mode down on measured degradation.

        PRD Goal 5: autonomy is withdrawn automatically on drawdown or loss
        streak, and a model/prompt/tool change resets evaluation to shadow.
        Automatic because it only reduces risk — the PRD requires operator
        confirmation for promotion, never for demotion. Promotion back stays
        manual (``promote_mode``).
        """
        current = self.config().execution_mode
        if current not in self._MODE_LADDER:
            return {"ok": False, "error": f"unknown execution mode {current}"}
        if current == "shadow":
            return {"ok": False, "error": "already in shadow mode"}
        if to_shadow:
            target = "shadow"
        else:
            target = self._MODE_LADDER[self._MODE_LADDER.index(current) - 1]

        self.config_service.update({"execution_mode": target})
        self.store.audit(
            "agent",
            "mode_auto_demoted",
            {"from": current, "to": target, "reason": reason},
            "ok",
        )
        self.events.publish(
            "mode.demoted", {"from": current, "to": target, "reason": reason}
        )
        return {"ok": True, "mode": target, "reason": reason}

    def seed_symbols(self) -> None:
        if self.store.list_symbols():
            return
        try:
            self._ensure_mcp()
            # Gold under this broker's exact name (XAUUSD, XAUUSDm, ...).
            spec = add_to_watchlist(self.mcp, resolve_symbol(self.mcp, "XAUUSD"))
            self.store.add_symbol(spec.__dict__)
        except Exception:  # noqa: BLE001 - health reports the real problem
            pass

    # ----------------------------------------------------------------------- MCP

    def _ensure_mcp(self) -> None:
        if self._mcp_ready:
            return
        with self._mcp_lock:
            if self._mcp_ready:
                return
            try:
                self.mcp.initialize()
            except httpx.HTTPError as exc:
                raise BrokerError(f"MT5 terminal unreachable: {exc}") from exc
            except MCPError as exc:
                raise BrokerError(f"MT5 MCP handshake failed: {exc}") from exc
            self._mcp_ready = True

    def _call(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
        self._ensure_mcp()
        try:
            return self.mcp.call_tool(name, arguments or {})
        except httpx.HTTPError as exc:
            self._mcp_ready = False
            raise BrokerError(f"MT5 terminal unreachable: {exc}") from exc
        except MCPError as exc:
            raise BrokerError(f"{name}: {exc}") from exc

    def clock(self, force: bool = False) -> Clock:
        now = time.monotonic()
        if not force and self._clock and now - self._clock_ts < CLOCK_TTL_S:
            return self._clock
        self._ensure_mcp()
        try:
            clock = Clock.from_mcp(self.mcp)
        except (MCPError, httpx.HTTPError) as exc:
            raise BrokerError(f"could not read broker clock: {exc}") from exc
        self._clock = clock
        self._clock_ts = now
        return clock

    def spec(self, symbol: str) -> SymbolSpec:
        cached = self._specs.get(symbol)
        if cached and time.monotonic() - cached[0] < SPEC_TTL_S:
            return cached[1]
        self._ensure_mcp()
        try:
            spec = get_spec(self.mcp, symbol)
        except Exception:  # noqa: BLE001 - fall back to the stored row
            row = next(
                (s for s in self.store.list_symbols() if s["symbol"] == symbol), None
            )
            if row is None:
                raise
            spec = SymbolSpec(
                symbol=row["symbol"],
                digits=int(row["digits"]),
                point=float(row["point"]),
                contract_size=float(row["contract_size"]),
                tick_value=float(row["tick_value"]),
                volume_min=float(row["volume_min"]),
                volume_max=float(row["volume_max"]),
                volume_step=float(row["volume_step"]),
                stops_level=int(row["stops_level"]),
            )
        self._specs[symbol] = (time.monotonic(), spec)
        return spec

    def quote(self, symbol: str) -> tuple[float, float]:
        self._ensure_mcp()
        try:
            return quote(self.mcp, symbol)
        except Exception as exc:  # noqa: BLE001
            raise BrokerError(f"no quote for {symbol}: {exc}") from exc

    def spread(self, symbol: str) -> float:
        bid, ask = self.quote(symbol)
        return spread_points(bid, ask, self.spec(symbol).point)

    def atr(self, symbol: str, timeframe: str = "M15") -> float:
        key = (symbol, timeframe)
        cached = self._atr_cache.get(key)
        if cached and time.monotonic() - cached[0] < 60:
            return cached[1]
        from backend.ignite.analysis import features as feat

        bars = bar_mod.fetch_bars(self.mcp, self.clock(), symbol, timeframe, 128)
        value = feat.compute(bars).atr
        self._atr_cache[key] = (time.monotonic(), value)
        return value

    # ------------------------------------------------------------------- account

    def account(self) -> dict[str, Any]:
        return self._call("get_trading_account_info").get("account", {})

    def account_payload(self) -> dict[str, Any]:
        from backend.ignite.services import broker

        payload = broker.account(self.mcp)
        self.snapshot_equity(payload)
        return payload

    def snapshot_equity(self, payload: dict[str, Any], force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._snapshot_ts < 60:
            return
        try:
            self.store.snapshot_equity(
                float(payload.get("balance") or 0.0),
                float(payload.get("equity") or 0.0),
                float(payload.get("margin") or 0.0),
                float(payload.get("margin_free") or 0.0),
            )
            self._snapshot_ts = now
        except Exception:  # noqa: BLE001 - a missing snapshot must not break the page
            pass

    def positions(self, symbol: str | None = None) -> list[dict[str, Any]]:
        from backend.ignite.services import broker

        return broker.positions(self.mcp, self.clock(), symbol)

    def realised_today(self) -> dict[str, Any]:
        """Closed P/L since local midnight, converted back to UTC for MT5."""
        start_local = datetime.now().astimezone().replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        start_utc = start_local.astimezone(timezone.utc)
        key = start_utc.isoformat()
        now = time.monotonic()
        cached = self._realised_cache.get(key)
        if cached and now - cached[0] < 30:
            return cached[1]

        from backend.ignite.services import broker

        try:
            trades = broker.closed_trades(
                self.mcp, self.clock(), start_utc, self.now_utc()
            )
        except Exception:  # noqa: BLE001 - the account page must still render
            return {
                "local_day_start_utc": start_utc.isoformat(),
                "realised_usd": None,
                "trades": None,
                "wins": None,
            }
        payload = {
            "local_day_start_utc": start_utc.isoformat(),
            "realised_usd": round(sum(float(t["net"]) for t in trades), 2),
            "trades": len(trades),
            "wins": sum(1 for t in trades if float(t["net"]) > 0),
        }
        self._realised_cache[key] = (now, payload)
        return payload

    # ---------------------------------------------------------------------- risk

    def risk_config(self) -> RiskConfig:
        return self.config().to_risk_config(max_drift_atr=self.settings.max_drift_atr)

    def kill_switch(self) -> bool:
        return self.store.kill_switch()

    def set_kill_switch(self, enabled: bool) -> None:
        self.store.set_kill_switch(enabled)
        self.events.publish("kill_switch", {"enabled": enabled})

    # --------------------------------------------------------------------- jobs

    def job(self, job_id: str) -> Job | None:
        with self._jobs_lock:
            return self.jobs.get(job_id)

    def register_job(self, job: Job) -> None:
        with self._jobs_lock:
            self.jobs[job.id] = job
            if len(self.jobs) > 50:
                oldest = sorted(self.jobs.values(), key=lambda j: j.created_at)[:-50]
                for stale in oldest:
                    self.jobs.pop(stale.id, None)

    def job_progress(self, job: Job, step: str, message: str, pct: int) -> None:
        job.step = step
        job.message = message
        job.pct = pct
        job.progress.append({"step": step, "message": message, "pct": pct, "ts": utc_now()})
        self.events.publish(
            "analysis.progress",
            {
                "job_id": job.id,
                "symbol": job.symbol,
                "timeframe": job.timeframe,
                "step": step,
                "message": message,
                "pct": pct,
            },
        )

    def jobs_snapshot(self) -> list[Job]:
        """Return a copy of all jobs for health monitoring."""
        with self._jobs_lock:
            return list(self.jobs.values())

    # --------------------------------------------------------------- confirm token

    def issue_token(self, draft_id: str, expires_at: str) -> str:
        token = uuid.uuid4().hex + uuid.uuid4().hex
        expiry_wall = datetime.fromisoformat(expires_at).timestamp()
        # Use monotonic clock for expiry to avoid wall-clock drift
        now_wall = time.time()
        try:
            remaining = max(0.0, expiry_wall - now_wall)
        except Exception:
            remaining = 0.0
        expiry_mono = time.monotonic() + remaining
        with self._tokens_lock:
            self._tokens[token] = (draft_id, expiry_mono)
            self._sweep_tokens()
        return token

    def consume_token(self, token: str | None, draft_id: str) -> bool:
        if not token:
            return False
        with self._tokens_lock:
            entry = self._tokens.pop(token, None)
        if entry is None:
            return False
        bound_to, expiry_mono = entry
        return bound_to == draft_id and time.monotonic() <= expiry_mono

    def _sweep_tokens(self) -> None:
        now_mono = time.monotonic()
        for token in [t for t, (_, exp) in self._tokens.items() if exp < now_mono]:
            self._tokens.pop(token, None)

    # -------------------------------------------------------------------- timestamps

    def now_utc(self) -> datetime:
        return datetime.now(timezone.utc)

    def local_zone(self) -> str:
        if self.settings.timezone != "local":
            return self.settings.timezone
        return datetime.now().astimezone().tzname() or "local"

    # ------------------------------------------------------------------ knowledge

    def knowledge_stats(self) -> dict[str, Any]:
        cards = self.store.knowledge_cards()
        status = self.knowledge
        payload: dict[str, Any] = (
            status.as_dict()
            if hasattr(status, "as_dict")
            else {"ok": False, "error": str(status)}
        )
        payload["cards"] = len(cards)
        payload["reviewed"] = sum(1 for card in cards if card["status"] == "reviewed")
        payload["by_scope"] = {
            scope: sum(1 for card in cards if card["scope"] == scope)
            for scope in sorted({card["scope"] for card in cards})
        }
        payload["directory"] = str(self.settings.knowledge_dir)
        return payload
