"""resolve_symbol: MT5 lookups are case-sensitive and brokers add suffixes."""

from __future__ import annotations

import pytest

from backend.ignite.market.symbols import SymbolError, resolve_symbol


class CatalogMCP:
    def __init__(self, visible: list[str], catalog: list[str]) -> None:
        self.visible, self.catalog = visible, catalog

    def call_tool(self, name: str, args: dict) -> dict:
        assert name == "get_marketwatch_symbols"
        if args.get("include_hidden"):
            return {"symbols": [{"symbol": s} for s in self.catalog]}
        return {"symbols": [{"symbol": s} for s in self.visible if s == args["symbol"]]}


@pytest.mark.parametrize(
    "visible, catalog, asked, expected",
    [
        (["XAUUSD"], ["XAUUSD"], "XAUUSD", "XAUUSD"),  # exact
        ([], ["XAUUSDm", "XAGUSDm"], "XAUUSD", "XAUUSDm"),  # Exness suffix
        ([], ["XAUUSDm"], "xauusdm", "XAUUSDm"),  # operator typed lower case
        ([], ["XAUUSD.r", "XAUUSDm.x1"], "XAUUSD", "XAUUSD.r"),  # one short suffix only
    ],
)
def test_resolves_the_broker_name(visible, catalog, asked, expected):
    assert resolve_symbol(CatalogMCP(visible, catalog), asked) == expected


def test_ambiguous_and_missing_are_errors():
    with pytest.raises(SymbolError, match="ambiguous"):
        resolve_symbol(CatalogMCP([], ["XAUUSDm", "XAUUSD.r"]), "XAUUSD")
    with pytest.raises(SymbolError, match="not offered"):
        resolve_symbol(CatalogMCP([], ["EURUSDm"]), "XAUUSD")
