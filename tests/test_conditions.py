from decimal import Decimal

import pytest

from kurumi_trade import orders


@pytest.fixture
def lookups(monkeypatch):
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


def test_condition_bodies(lookups):
    assert orders.condition("aapl", "lte", "300") == {
        "action": "route", "symbol": "AAPL", "instrument-type": "Equity", "indicator": "last",
        "comparator": "lte", "threshold": "300"}
    assert orders.trigger("VIX") == ("VIX", "Index") and orders.trigger("/ES") == ("/ESZ6", "Future")
    with pytest.raises(LookupError):
        orders.trigger("ZZZZQ")
    with pytest.raises(ValueError):
        orders.condition("AAPL", ">=", "300")
    with pytest.raises(ValueError):
        orders.condition("AAPL", "lte", "")
    body = orders.build("SPY", "buy", 1, "Limit", "Day", "100", cond=orders.condition("AAPL", "lte", "300"))
    assert body["rules"] == {"conditions": [orders.condition("AAPL", "lte", "300")]}
    assert "rules" not in orders.build("SPY", "buy", 1, "Limit", "Day", "100")


def test_condition_met_and_text():
    c = {"symbol": "AAPL", "comparator": "gte", "threshold": "300", "action": "route"}
    assert orders.condition_met(c, Decimal("300")) and not orders.condition_met(c, Decimal("299.99"))
    assert orders.condition_met({**c, "comparator": "lte"}, Decimal("299"))
    assert orders.condition_text(c) == "if AAPL ≥ 300"
    assert orders.condition_text({**c, "action": "cancel"}) == "cancel if AAPL ≥ 300"
    assert orders.condition_text({**c, "symbol": "SPY   261218C00700000"}) == "if .SPY261218C700 ≥ 300"


def test_summary_reads_the_order_rule():
    o = {"id": 1, "legs": [{"symbol": "SPY", "action": "Buy to Open", "quantity": 1}], "order-type": "Limit",
         "time-in-force": "Day", "status": "Contingent", "size": 1, "price": "100",
         "order-rule": {"order-conditions": [{"action": "route", "symbol": "AAPL", "instrument-type": "Equity",
                                              "comparator": "lte", "threshold": "300", "indicator": "last"}]}}
    assert orders.summary(o)["condition"] == {"symbol": "AAPL", "instrument-type": "Equity",
                                              "comparator": "lte", "threshold": "300", "action": "route"}
    del o["order-rule"]
    assert orders.summary(o)["condition"] is None


def test_session_refuses_a_condition_already_met_and_on_auto_mid(tmp_path, monkeypatch, lookups):
    from test_session import make
    s, _ = make(tmp_path, monkeypatch)
    monkeypatch.setattr(orders, "position", lambda inst: (Decimal(0), None))
    monkeypatch.setattr(orders, "last_price", lambda sym, kind: Decimal("352.86"))
    previewed = []
    monkeypatch.setattr(orders, "preview", lambda b: previewed.append(b) or {"order": {"status": "Contingent"}})
    base = {"op": "order", "symbol": "SPY", "side": "buy", "quantity": 1, "type": "Limit", "tif": "Day",
            "price": "100", "dry_run": True}
    r = s.handle(None, {**base, "if_symbol": "AAPL", "if_cmp": "gte", "if_price": "300"})
    assert not r["ok"] and "already met" in r["error"] and not previewed
    r = s.handle(None, {**base, "if_symbol": "AAPL", "if_cmp": "lte", "if_price": "300"})
    assert r["ok"] and previewed[0]["rules"]["conditions"][0]["threshold"] == "300"
    r = s.handle(None, {**base, "type": "Auto Mid", "if_symbol": "AAPL", "if_cmp": "lte", "if_price": "300"})
    assert not r["ok"] and "auto mid" in r["error"]
    monkeypatch.setattr(orders, "last_price", lambda sym, kind: None)
    r = s.handle(None, {**base, "if_symbol": "AAPL", "if_cmp": "lte", "if_price": "300"})
    assert not r["ok"] and "no last price" in r["error"]
