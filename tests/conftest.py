"""Tests are offline: nothing may reach tastytrade. A test that forgot to fake a call must fail, not act on the real account (urlopen refuses, and the attempt fails the test even if the code under test swallowed the error)."""
import urllib.request
from decimal import Decimal

import pytest


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    tried = []

    def refuse(req, *a, **k):
        tried.append(getattr(req, "full_url", req))
        raise OSError("tests are offline")
    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    from kurumi_trade import api, orders
    monkeypatch.setattr(api, "ask", None)  # (a window's Link sets it)
    orders.clear_caches()
    yield
    assert not tried, f"a test reached the network: {tried}"


@pytest.fixture
def lookups(monkeypatch):
    """Offline symbol lookups: stocks, /ES (a futures contract), VIX (an index), ZZZZQ (unknown)."""
    from kurumi_trade import orders
    def instrument(s):
        s = str(s).upper()
        if s == "VIX":
            raise LookupError("VIX: an index, can't be traded")
        if s == "/ES":
            return orders.Instrument("Future", "/ESZ6", Decimal("0.25"))
        if s == "ZZZZQ":
            raise LookupError("unknown symbol ZZZZQ")
        return orders.Instrument("Equity", s)
    monkeypatch.setattr(orders, "instrument", instrument)
    monkeypatch.setattr(orders, "symbol_kind", lambda s, a: "index" if s == "VIX" else "equity")
    monkeypatch.setattr(orders, "access_token", lambda: "t")
    monkeypatch.setattr(orders, "sessions", lambda inst: None)
