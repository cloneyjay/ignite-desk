"""Every guard must reject and persist a reason when its input is unavailable."""

from __future__ import annotations

from backend.ignite.services.ledger import Ledger
from backend.ignite.store.db import Store


class FakeRt:
    def __init__(self, tmp_path, realised, equity=10000.0, floating=0.0, fail=False):
        self.store = Store(tmp_path / "guard.db")
        self._realised = realised
        self._equity = equity
        self._floating = floating
        self._fail = fail

    def realised_today(self):
        if self._fail:
            raise RuntimeError("broker down")
        return {"realised_usd": self._realised}

    def account(self):
        return {"equity": self._equity, "profit": self._floating}

    def positions(self):
        return []

    def config(self):
        from backend.ignite.agent.config import AgentConfig

        return AgentConfig(daily_loss_limit_pct=0.06)


def test_daily_loss_blocks_entries(tmp_path):
    pnl = Ledger(FakeRt(tmp_path, realised=-700.0)).daily()
    assert pnl.total_usd == -700.0
    assert pnl.blocked is True


def test_daily_loss_below_limit_allows(tmp_path):
    pnl = Ledger(FakeRt(tmp_path, realised=-200.0)).daily()
    assert pnl.blocked is False


def test_floating_loss_counts_towards_the_limit(tmp_path):
    pnl = Ledger(FakeRt(tmp_path, realised=-200.0, floating=-450.0)).daily()
    assert pnl.total_usd == -650.0
    assert pnl.blocked is True


def test_missing_pnl_source_fails_closed(tmp_path):
    rt = FakeRt(tmp_path, realised=0.0, fail=True)
    pnl = Ledger(rt).daily()
    assert pnl.available is False
    assert pnl.blocked is True
    assert rt.store.agent_events()[-1]["kind"] == "guard.daily_loss_unavailable"
