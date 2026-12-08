"""Day-trading guards: New York session window, flat-by, entry quality floors."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from backend.ignite.agent.config import AgentConfig, ConfigError
from backend.ignite.services.gateway import OrderRequest
from backend.ignite.services.runtime import Runtime
from backend.ignite.services.session_clock import session_state, trading_day_start_utc


def _at(monkeypatch, *args):
    moment = datetime(*args, tzinfo=timezone.utc)
    monkeypatch.setattr(Runtime, "now_utc", lambda self: moment)
    return moment


def _position(rt, ticket="12345", comment="ignite agent"):
    rt.mcp.positions.append({
        "position_id": ticket, "symbol": "XAUUSD", "action": "buy", "volume": 0.01,
        "price_open": 3930.0, "price_last": 3930.0, "sl": 3920.0, "tp": 3950.0,
        "comment": comment, "create_time": "2026-01-06T15:00:00",
        "update_time": "2026-01-06T15:00:00",
    })


def _buy(sl=3920.0, tp=3950.0):
    # Fake quote: bid 3930.00 / ask 3930.13 -> stop 10.13, target 19.87 (1.96R).
    return OrderRequest("XAUUSD", "buy", 0.01, sl, tp, "d1")


# ------------------------------------------------------------------ the clock

def test_flat_by_follows_new_york_daylight_saving():
    cfg = AgentConfig()  # flat_by 16:30 New York
    # 20:45 UTC: 15:45 New York in winter (still in the day), 16:45 in summer (flat).
    winter = session_state(datetime(2026, 1, 6, 20, 45, tzinfo=timezone.utc), cfg)
    summer = session_state(datetime(2026, 7, 7, 20, 45, tzinfo=timezone.utc), cfg)
    assert winter.must_be_flat is False and winter.entries_open is False
    assert winter.minutes_to_flat == 45
    assert summer.must_be_flat is True


def test_session_states_through_the_day():
    cfg = AgentConfig()
    before = session_state(datetime(2026, 1, 6, 7, 30, tzinfo=timezone.utc), cfg)  # 02:30 NY
    open_ = session_state(datetime(2026, 1, 6, 15, 0, tzinfo=timezone.utc), cfg)   # 10:00 NY
    weekend = session_state(datetime(2026, 1, 10, 15, 0, tzinfo=timezone.utc), cfg)
    assert (before.entries_open, before.must_be_flat) == (False, True)
    assert (open_.entries_open, open_.must_be_flat) == (True, False)
    assert open_.minutes_to_last_entry == 300 and open_.minutes_to_flat == 390
    assert (weekend.entries_open, weekend.must_be_flat) == (False, True)


def test_trading_day_starts_at_entry_start_new_york():
    cfg = AgentConfig()
    # 02:00 New York belongs to the previous trading day (started 03:00 the day before).
    early = trading_day_start_utc(datetime(2026, 1, 7, 7, 0, tzinfo=timezone.utc), cfg)
    assert early == datetime(2026, 1, 6, 8, 0, tzinfo=timezone.utc)


# ------------------------------------------------------------------ entry guards

def test_entry_outside_window_is_rejected(rt, monkeypatch):
    _at(monkeypatch, 2026, 1, 6, 20, 30)  # 15:30 New York: past last entry
    assert rt.gateway.validate(_buy()).code == "SESSION"
    _at(monkeypatch, 2026, 1, 10, 15, 0)  # Saturday
    assert rt.gateway.validate(_buy()).code == "SESSION"


def test_entry_inside_window_passes(rt):
    assert rt.gateway.validate(_buy()).ok is True


def test_trades_per_day_cap(rt):
    rt.config_service.update({"max_trades_per_day": 2})
    for n in range(2):
        rt.store.begin_order(f"o{n}", "XAUUSD", "buy", 0.01, 3920.0, 3950.0)
    assert rt.gateway.validate(_buy()).code == "TRADES_PER_DAY"


def test_failed_send_does_not_use_a_trade(rt):
    rt.config_service.update({"max_trades_per_day": 1})
    rt.store.begin_order("o1", "XAUUSD", "buy", 0.01, 3920.0, 3950.0)
    rt.store.update_order("o1", state="failed", error="rejected")
    assert rt.gateway.validate(_buy()).ok is True


def test_reward_risk_floor(rt):
    assert rt.gateway.validate(_buy(tp=3935.0)).code == "REWARD_RISK"  # 0.48R


def test_stop_must_be_several_spreads_wide(rt):
    # Stop 0.23 away, spread 0.13: under the 3x floor.
    assert rt.gateway.validate(_buy(sl=3929.9, tp=3931.0)).code == "STOP_TOO_TIGHT"


# ------------------------------------------------------------------ flat-by

def test_flatten_closes_desk_positions_after_flat_by_with_kill_switch_on(rt, monkeypatch):
    _position(rt, "12345")
    _position(rt, "777", comment="manual trade")
    rt.store.set_kill_switch(True)
    rt.config_service.update({"enabled": False})
    _at(monkeypatch, 2026, 1, 6, 21, 45)  # 16:45 New York
    assert rt.flatten_if_out_of_session() == ["12345"]
    assert [p["position_id"] for p in rt.mcp.positions] == ["777"]


def test_flatten_after_midnight_still_closes(rt, monkeypatch):
    # The old rule (UTC hour >= 21) let a position survive past midnight.
    _position(rt, "12345")
    _at(monkeypatch, 2026, 1, 7, 5, 30)  # 00:30 New York
    assert rt.flatten_if_out_of_session() == ["12345"]


def test_no_flatten_inside_the_day(rt):
    _position(rt, "12345")
    assert rt.flatten_if_out_of_session() == []


def test_cycle_skipped_when_no_entries_and_nothing_open(rt, monkeypatch):
    from backend.ignite.agent import engine

    calls = []
    monkeypatch.setattr(engine.AgentEngine, "run_cycle", lambda self: calls.append(1))
    _at(monkeypatch, 2026, 1, 10, 15, 0)  # Saturday
    rt._run_cycle_job()
    assert calls == []


# ------------------------------------------------------------------ config

@pytest.mark.parametrize(
    "patch",
    [
        {"last_entry_ny": "17:00"},  # after flat-by
        {"flat_by_ny": "17:10"},     # inside the rollover break
        {"entry_start_ny": "9:00"},  # not HH:MM
    ],
)
def test_bad_session_config_is_refused(rt, patch):
    with pytest.raises(ConfigError):
        rt.config_service.update(patch)


def test_stored_config_with_retired_keys_still_loads():
    cfg = AgentConfig.from_dict({"session_open_hour": 3, "scale_in_atr": 1.5, "timeframe": "M5"})
    assert cfg.timeframe == "M5"
