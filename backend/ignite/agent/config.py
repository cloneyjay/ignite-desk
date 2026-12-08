"""Agent configuration: the immutable value object and its validation rules.

The persisted row is the single source of truth (see ``ConfigService``); this
module only defines the shape, defaults, env seeding and ceilings.
"""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass, fields
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from backend.ignite.analysis.risk import RiskConfig

OperatingMode = Literal["observe", "prepare", "autonomous"]
ExecutionMode = Literal["shadow", "demo", "live"]


class ConfigError(ValueError):
    """Raised when a config patch is unknown, malformed, or above its ceiling."""


# Absolute ceilings. The UI may not exceed these, whatever the operator types.
CEILINGS: dict[str, float] = {
    "risk_pct": 0.03,
    "max_risk_pct": 0.03,
    "daily_loss_limit_pct": 0.10,
    "max_concurrent_positions": 15,
    "max_positions_per_symbol": 3,
    "portfolio_risk_cap_pct": 0.20,
}


def _parse_csv(value: str | None) -> tuple[str, ...]:
    if not value:
        return ()
    return tuple(v.strip() for v in value.split(",") if v.strip())


@dataclass(frozen=True)
class AgentConfig:
    """Immutable agent configuration. Persisted as JSON by ``ConfigService``."""

    enabled: bool = False
    operating_mode: OperatingMode = "prepare"
    execution_mode: ExecutionMode = "shadow"
    autonomy_level: int = 0
    policy_path: str = ""
    symbols: tuple[str, ...] = ()
    timeframe: str = "M15"
    cycle_interval_min: int = 30
    # Day-trading session, New York wall-clock time (gold's day ends at the
    # 17:00 NY rollover). Entries only in [entry_start_ny, last_entry_ny);
    # every position is flattened from flat_by_ny until the next entry_start_ny.
    entry_start_ny: str = "03:00"
    last_entry_ny: str = "15:00"
    flat_by_ny: str = "16:30"
    max_concurrent_analyses: int = 3
    position_check_interval_sec: int = 60
    max_concurrent_positions: int = 10
    max_positions_per_symbol: int = 2
    portfolio_risk_cap_pct: float = 0.15
    risk_pct: float = 0.02
    max_risk_pct: float = 0.02
    daily_loss_limit_pct: float = 0.06
    trail_sl_atr: float = 1.5
    # Entry quality floors (guards, outside the LLM's reach).
    min_reward_risk: float = 1.0
    max_trades_per_day: int = 4
    min_stop_spread_mult: float = 3.0
    max_correlation: float = 0.7
    max_consecutive_losses: int = 3

    @classmethod
    def from_env(cls) -> "AgentConfig":
        """Seed values. Only used on first boot; the DB row wins afterwards."""
        return cls(
            enabled=os.getenv("IGNITE_AGENT_ENABLED", "false").lower() == "true",
            operating_mode=os.getenv("IGNITE_AGENT_MODE", "prepare").strip().lower(),  # type: ignore[arg-type]
            execution_mode=os.getenv("IGNITE_EXECUTION_MODE", "shadow").strip().lower(),  # type: ignore[arg-type]
            autonomy_level=int(os.getenv("IGNITE_AUTONOMY_LEVEL", "0")),
            policy_path=os.getenv("IGNITE_POLICY_PATH", ""),
            symbols=_parse_csv(os.getenv("IGNITE_AGENT_SYMBOLS")),
            timeframe=os.getenv("IGNITE_AGENT_TIMEFRAME", "M15"),
            cycle_interval_min=int(os.getenv("IGNITE_AGENT_CYCLE_INTERVAL_MIN", "30")),
            entry_start_ny=os.getenv("IGNITE_AGENT_ENTRY_START_NY", "03:00"),
            last_entry_ny=os.getenv("IGNITE_AGENT_LAST_ENTRY_NY", "15:00"),
            flat_by_ny=os.getenv("IGNITE_AGENT_FLAT_BY_NY", "16:30"),
            max_concurrent_analyses=int(os.getenv("IGNITE_AGENT_MAX_CONCURRENT", "3")),
            position_check_interval_sec=int(os.getenv("IGNITE_AGENT_POSITION_CHECK_SEC", "60")),
            max_concurrent_positions=int(
                os.getenv("IGNITE_AGENT_MAX_CONCURRENT_POSITIONS", "10")
            ),
            max_positions_per_symbol=int(
                os.getenv("IGNITE_AGENT_MAX_POSITIONS_PER_SYMBOL", "2")
            ),
            portfolio_risk_cap_pct=float(os.getenv("IGNITE_AGENT_PORTFOLIO_RISK_PCT", "0.15")),
            risk_pct=float(os.getenv("IGNITE_AGENT_RISK_PCT", "0.02")),
            max_risk_pct=float(os.getenv("IGNITE_AGENT_MAX_RISK_PCT", "0.02")),
            daily_loss_limit_pct=float(os.getenv("IGNITE_AGENT_DAILY_LOSS_PCT", "0.06")),
            trail_sl_atr=float(os.getenv("IGNITE_AGENT_TRAIL_SL_ATR", "1.5")),
            min_reward_risk=float(os.getenv("IGNITE_AGENT_MIN_REWARD_RISK", "1.0")),
            max_trades_per_day=int(os.getenv("IGNITE_AGENT_MAX_TRADES_PER_DAY", "4")),
            min_stop_spread_mult=float(os.getenv("IGNITE_AGENT_MIN_STOP_SPREAD_MULT", "3.0")),
            max_correlation=float(os.getenv("IGNITE_AGENT_MAX_CORRELATION", "0.7")),
            max_consecutive_losses=int(os.getenv("IGNITE_AGENT_MAX_CONSECUTIVE_LOSSES", "3")),
        )

    def to_risk_config(self, max_drift_atr: float = 0.30) -> RiskConfig:
        return RiskConfig(
            risk_pct=self.risk_pct,
            max_risk_pct=self.max_risk_pct,
            max_drift_atr=max_drift_atr,
        )

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "AgentConfig":
        # Keys from older versions (e.g. session_open_hour) are dropped, not fatal.
        known = {f.name for f in fields(cls)}
        data = {k: v for k, v in raw.items() if k in known}
        if isinstance(data.get("symbols"), list):
            data["symbols"] = tuple(data["symbols"])
        return cls(**data)


_HHMM = r"^([01]\d|2[0-3]):[0-5]\d$"


class AgentConfigPatch(BaseModel):
    """Validated partial update. Unknown fields are rejected, not ignored."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
    operating_mode: OperatingMode | None = None
    execution_mode: ExecutionMode | None = None
    # 0 read-only, 1 prepare, 2 execute (see ``permission_allowed``).
    autonomy_level: int | None = Field(default=None, ge=0, le=2)
    policy_path: str | None = None
    symbols: list[str] | None = None
    timeframe: str | None = None
    cycle_interval_min: int | None = None
    entry_start_ny: str | None = Field(default=None, pattern=_HHMM)
    last_entry_ny: str | None = Field(default=None, pattern=_HHMM)
    flat_by_ny: str | None = Field(default=None, pattern=_HHMM)
    max_concurrent_analyses: int | None = None
    position_check_interval_sec: int | None = None
    max_concurrent_positions: int | None = None
    max_positions_per_symbol: int | None = None
    portfolio_risk_cap_pct: float | None = None
    risk_pct: float | None = None
    max_risk_pct: float | None = None
    daily_loss_limit_pct: float | None = None
    trail_sl_atr: float | None = None
    min_reward_risk: float | None = Field(default=None, ge=0)
    max_trades_per_day: int | None = Field(default=None, ge=1)
    min_stop_spread_mult: float | None = Field(default=None, ge=0)
    max_correlation: float | None = None
    max_consecutive_losses: int | None = None


def validate_patch(patch: dict[str, Any]) -> dict[str, Any]:
    try:
        model = AgentConfigPatch(**patch)
    except ValidationError as exc:
        raise ConfigError(str(exc)) from exc
    return model.model_dump(exclude_unset=True, exclude_none=True)


# Gold's daily break starts at 17:00 New York; flat-by must leave room before it.
LATEST_FLAT_BY_NY = "16:55"


def check_session(values: dict[str, Any]) -> None:
    """entry_start < last_entry <= flat_by <= 16:55 New York (HH:MM sorts as time)."""
    start, last, flat = values["entry_start_ny"], values["last_entry_ny"], values["flat_by_ny"]
    if not (start < last <= flat <= LATEST_FLAT_BY_NY):
        raise ConfigError(
            f"session must satisfy entry_start < last_entry <= flat_by <= "
            f"{LATEST_FLAT_BY_NY} New York; got {start} / {last} / {flat}"
        )


def check_ceilings(values: dict[str, Any]) -> None:
    for key, ceiling in CEILINGS.items():
        if key not in values:
            continue
        try:
            numeric = float(values[key])
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"{key} must be numeric") from exc
        if numeric > ceiling + 1e-12:
            raise ConfigError(f"{key}={numeric} exceeds ceiling {ceiling}")
