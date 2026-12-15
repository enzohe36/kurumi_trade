from decimal import Decimal

import pytest

from kurumi_trade import orders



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



def test_summary_reads_rules_conditions():
    # the shape tastytrade's /orders/live returns (seen on a Contingent order)
    o = {"id": 2, "legs": [{"symbol": "QQQ   261210P00635000", "action": "Buy to Open", "quantity": 1}],
         "order-type": "Limit", "time-in-force": "Day", "status": "Contingent", "size": 1, "price": "1.5",
         "rules": {"conditions": [{"id": 3, "action": "route", "comparator": "gte", "indicator": "last",
                                   "instrument-type": "Equity", "is-threshold-based-on-notional": False,
                                   "symbol": "QQQ", "threshold": "641.2", "price-components": []}]}}
    assert orders.summary(o)["condition"] == {"symbol": "QQQ", "instrument-type": "Equity",
                                              "comparator": "gte", "threshold": "641.2", "action": "route"}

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


def test_order_times(lookups):
    from datetime import datetime
    from kurumi_trade.market import NY
    now = datetime(2026, 12, 10, 12, 44, tzinfo=NY)
    assert orders.order_time("", now) is None
    assert orders.order_time("13:05", now) == datetime(2026, 12, 10, 13, 5, tzinfo=NY)
    assert orders.order_time("13:05:30", now).second == 30
    assert orders.order_time("12/11 09:45", now) == datetime(2026, 12, 11, 9, 45, tzinfo=NY)
    assert orders.order_time("01/02 09:45", now) == datetime(2027, 1, 2, 9, 45, tzinfo=NY)  # next year
    with pytest.raises(ValueError, match="passed"):
        orders.order_time("12/10 09:00", now)  # today, earlier
    for bad, why in (("12:00", "passed"), ("9.45", "HH:MM"), ("02/30 09:45", "no such")):
        with pytest.raises(ValueError, match=why):
            orders.order_time(bad, now)
    body = orders.build("F", "buy", 1, "Limit", "Day", "1.00", after=orders.order_time("13:05", now))
    assert body["rules"] == {"route-after": "2026-12-10T18:05:00.000Z"}
    assert orders.time_text("2026-12-10T18:05:00.000Z") == "12/10 13:05"
    o = {"id": 1, "legs": [{"symbol": "F", "action": "Buy to Open", "quantity": 1}], "order-type": "Limit",
         "time-in-force": "Day", "status": "Contingent", "size": 1, "price": "1.0",
         "rules": {"route-after": "2026-12-10T17:47:07.000Z", "conditions": []}}  # as tastytrade returned it
    assert orders.summary(o)["after"] == "2026-12-10T17:47:07.000Z" and orders.summary(o)["condition"] is None


def test_session_refuses_bad_times(tmp_path, monkeypatch, lookups):
    from test_session import make
    s, _ = make(tmp_path, monkeypatch)
    monkeypatch.setattr(orders, "position", lambda inst: (Decimal(0), None))
    sent = []
    monkeypatch.setattr(orders, "preview", lambda b: sent.append(b) or {"order": {}})
    base = {"op": "order", "symbol": "F", "side": "buy", "quantity": 1, "type": "Limit", "tif": "Day",
            "price": "1", "dry_run": True}
    assert not s.handle(None, {**base, "after": "00:00"})["ok"]                        # passed
    r = s.handle(None, {**base, "until": "12/31 15:00"})  # removed: refused, not ignored
    assert not r["ok"] and "until" in r["error"] and not sent
    r = s.handle(None, {**base, "type": "Auto Mid", "after": "12/31 10:00"})
    assert not r["ok"] and "auto mid" in r["error"]
    r = s.handle(None, {**base, "after": "12/31 10:00"})
    assert r["ok"] and set(sent[-1]["rules"]) == {"route-after"}


def test_empty_price_is_refused_by_name(lookups):
    with pytest.raises(ValueError, match="price: none entered"):
        orders.build("F", "buy", 1, "Limit", "Day", "")
    with pytest.raises(ValueError, match="stop: none entered"):
        orders.build("F", "sell", 1, "Stop", "Day", stop=" ")
