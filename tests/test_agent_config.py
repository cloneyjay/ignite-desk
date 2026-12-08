"""Tests for agent configuration."""

from __future__ import annotations

import os
from unittest.mock import patch

import pytest

from backend.ignite.agent.config import AgentConfig


def test_agent_config_defaults():
    cfg = AgentConfig()
    assert cfg.enabled is False
    assert cfg.cycle_interval_min == 30
    assert cfg.entry_start_ny == "03:00"
    assert cfg.daily_loss_limit_pct == 0.06
    assert cfg.max_concurrent_positions == 10
    assert cfg.operating_mode == "prepare"
    assert cfg.execution_mode == "shadow"
    assert cfg.trail_sl_atr == 1.5
    assert cfg.min_reward_risk == 1.0
    assert cfg.max_trades_per_day == 4
    assert cfg.max_correlation == 0.7
    assert cfg.flat_by_ny == "16:30"


def test_agent_config_from_env(monkeypatch):
    monkeypatch.setenv("IGNITE_AGENT_ENABLED", "true")
    monkeypatch.setenv("IGNITE_AGENT_CYCLE_INTERVAL_MIN", "15")
    monkeypatch.setenv("IGNITE_AGENT_ENTRY_START_NY", "08:00")
    monkeypatch.setenv("IGNITE_AGENT_DAILY_LOSS_PCT", "0.05")
    monkeypatch.setenv("IGNITE_AGENT_TRAIL_SL_ATR", "2.0")
    monkeypatch.setenv("IGNITE_AGENT_MIN_REWARD_RISK", "1.5")
    monkeypatch.setenv("IGNITE_AGENT_MAX_TRADES_PER_DAY", "2")
    monkeypatch.setenv("IGNITE_AGENT_MAX_CORRELATION", "0.8")
    monkeypatch.setenv("IGNITE_AGENT_FLAT_BY_NY", "15:55")
    monkeypatch.setenv("IGNITE_AGENT_TIMEFRAME", "M5")
    monkeypatch.setenv("IGNITE_AGENT_SYMBOLS", "XAUUSD,EURUSD")
    monkeypatch.setenv("IGNITE_AGENT_MAX_CONCURRENT", "5")
    monkeypatch.setenv("IGNITE_AGENT_POSITION_CHECK_SEC", "30")

    cfg = AgentConfig.from_env()
    assert cfg.enabled is True
    assert cfg.cycle_interval_min == 15
    assert cfg.entry_start_ny == "08:00"
    assert cfg.daily_loss_limit_pct == 0.05
    assert cfg.trail_sl_atr == 2.0
    assert cfg.min_reward_risk == 1.5
    assert cfg.max_trades_per_day == 2
    assert cfg.max_correlation == 0.8
    assert cfg.flat_by_ny == "15:55"
    assert cfg.timeframe == "M5"
    assert cfg.symbols == ("XAUUSD", "EURUSD")
    assert cfg.max_concurrent_analyses == 5
    assert cfg.position_check_interval_sec == 30


def test_agent_config_from_env_partial(monkeypatch):
    """Test that unset env vars fall back to defaults."""
    monkeypatch.setenv("IGNITE_AGENT_ENABLED", "true")
    # Don't set others - should use defaults
    cfg = AgentConfig.from_env()
    assert cfg.enabled is True
    assert cfg.cycle_interval_min == 30
    assert cfg.entry_start_ny == "03:00"
    assert cfg.daily_loss_limit_pct == 0.06
    assert cfg.max_concurrent_positions == 10
    assert cfg.operating_mode == "prepare"
    assert cfg.execution_mode == "shadow"