"""Symbol spec, desk risk limits, and the lot-size calculator. Pure, no I/O.

Nothing here picks a side or a level: the LLM does. ``size_lots`` only turns
the LLM's stop into the lot size the configured risk allows.
"""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class SymbolSpec:
    symbol: str
    digits: int
    point: float
    contract_size: float
    tick_value: float
    volume_min: float
    volume_max: float
    volume_step: float
    stops_level: int


@dataclass(frozen=True)
class RiskConfig:
    version: str = "risk.v1"
    risk_pct: float = 0.005
    max_risk_pct: float = 0.010
    sl_atr: float = 1.5
    tp_atr: float = 3.0
    min_rr: float = 2.0
    # Spread as a fraction of ATR: the same cap whatever digits the broker quotes
    # (2-digit XAUUSD and 3-digit XAUUSDm). Provisional default.
    max_spread_atr: float = 0.15
    max_drift_atr: float = 0.30


def size_lots(risk_usd: float, sl_distance: float, spec: SymbolSpec) -> float:
    """Largest lot size, on the broker's volume step, that risks at most ``risk_usd``.

    0.0 when even the broker minimum would risk more: never rounded up.
    """
    if risk_usd <= 0 or sl_distance <= 0 or spec.contract_size <= 0:
        return 0.0
    raw = risk_usd / (sl_distance * spec.contract_size)
    step = spec.volume_step if spec.volume_step > 0 else spec.volume_min
    lots = math.floor(raw / step + 1e-9) * step if step > 0 else raw
    lots = round(min(lots, spec.volume_max), 8)
    return lots if lots >= spec.volume_min - 1e-12 else 0.0
