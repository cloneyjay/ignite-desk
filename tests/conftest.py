"""Shared runtime/client fixtures for the agent API and gateway suites."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from backend.ignite.api.app import create_app
from backend.ignite.config import MCPSettings, Settings
from backend.ignite.services.runtime import Runtime
from tests.fakes import FakeForecast, FakeMCP


# Tuesday 10:00 New York: inside the default entry window. Guards read the
# session from Runtime.now_utc, so pinning it keeps the suite independent of
# the wall clock; session tests set their own times.
SESSION_OPEN_UTC = datetime(2026, 1, 6, 15, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _pin_session_clock(monkeypatch):
    monkeypatch.setattr(Runtime, "now_utc", lambda self: SESSION_OPEN_UTC)


def build_runtime(tmp_path) -> Runtime:
    settings = Settings(
        mcp=MCPSettings(url="http://fake", token="test-token"),
        db_path=tmp_path / "ignite.db",
        bind_host="127.0.0.1",
        bind_port=8000,
        kronos_worker_url="http://fake",
        kronos_model="fake",
        timezone="local",
    )
    return Runtime(settings, mcp_client=FakeMCP(), forecast_client=FakeForecast())


@pytest.fixture()
def runtime(tmp_path):
    rt = build_runtime(tmp_path)
    rt.realised_override = None
    original = rt.realised_today

    def realised_today():
        if rt.realised_override is not None:
            return {"realised_usd": rt.realised_override}
        return original()

    rt.realised_today = realised_today  # type: ignore[method-assign]
    rt.seed_symbols()
    rt.config_service.update({"operating_mode": "autonomous", "execution_mode": "live"})
    yield rt


@pytest.fixture()
def rt(runtime):
    return runtime


@pytest.fixture()
def client(runtime):
    app = create_app(runtime=runtime)
    with TestClient(app) as test_client:
        yield test_client
