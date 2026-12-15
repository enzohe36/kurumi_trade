from decimal import Decimal

import pytest

from kurumi_trade import orders
from kurumi_trade.widgets import orders as orders_widget


def test_build_bracket_closes_and_keeps_each_sides_condition(lookups):
    up = orders.condition("QQQ", "gte", "700")
    dn = orders.condition("QQQ", "lte", "600")
    b = orders.build_bracket("/ES", "sell", 1, "Day", "7300", "7000", held=2, cond=up, stop_cond=dn)
    lim, stp = b["orders"]
    assert b["type"] == "OCO"
    assert lim["order-type"] == "Limit" and lim["price"] == "7300" and lim["legs"][0]["action"] == "Sell to Close"
    assert stp["order-type"] == "Stop" and stp["stop-trigger"] == "7000" and "price" not in stp
    assert lim["rules"]["conditions"] == [up] and stp["rules"]["conditions"] == [dn]
    plain = orders.build_bracket("/ES", "buy", 1, "Day", "7000", "7300", held=-1)  # closing a short
    assert all("rules" not in o for o in plain["orders"])
    with pytest.raises(ValueError, match="closes a position"):
        orders.build_bracket("/ES", "sell", 1, "Day", "7300", "7000", held=0)      # nothing to close
    with pytest.raises(ValueError, match="closes a position"):
        orders.build_bracket("/ES", "buy", 1, "Day", "7000", "7300", held=2)       # buying adds to a long
    with pytest.raises(ValueError, match="above"):
        orders.build_bracket("/ES", "sell", 1, "Day", "7000", "7300", held=2)      # limit and stop mixed up
    with pytest.raises(ValueError, match="at most"):
        orders.build_bracket("/ES", "sell", 3, "Day", "7300", "7000", held=2)      # more than held


def test_session_bracket_sides_follow_the_gain(tmp_path, monkeypatch, lookups):
    from test_session import make
    s, _ = make(tmp_path, monkeypatch)
    held = [Decimal(2)]
    monkeypatch.setattr(orders, "position", lambda inst: (held[0], None))
    monkeypatch.setattr(orders, "last_price", lambda sym, kind: Decimal("7100"))
    sent = []
    monkeypatch.setattr(orders, "preview_complex", lambda b: sent.append(b) or {"complex-order": {"orders": []}})
    base = {"op": "order", "symbol": "/ES", "quantity": 1, "type": "Bracket", "tif": "Day", "price": "7300",
            "stop": "7000", "if_symbol": "/ES", "if_gte": "7250", "if_lte": "7050", "dry_run": True}
    # long /ES: it gains as /ES rises, so ≥ is the limit's (take profit) and ≤ the stop's
    r = s.handle(None, {**base, "side": "sell"})
    assert r["ok"] and r["dry_run"]
    lim, stp = sent[-1]["orders"]
    assert lim["order-type"] == "Limit" and lim["rules"]["conditions"][0]["comparator"] == "gte"
    assert lim["rules"]["conditions"][0]["threshold"] == "7250"
    assert stp["order-type"] == "Stop" and stp["rules"]["conditions"][0]["comparator"] == "lte"
    # short /ES: it gains as /ES falls, so ≤ goes to the limit
    held[0] = Decimal(-2)
    r = s.handle(None, {**base, "side": "buy", "price": "7000", "stop": "7300"})
    lim, stp = sent[-1]["orders"]
    assert r["ok"] and lim["rules"]["conditions"][0]["comparator"] == "lte"
    assert lim["rules"]["conditions"][0]["threshold"] == "7050" and stp["rules"]["conditions"][0]["threshold"] == "7250"
    # a trigger unrelated to the position: which side gains can't be told
    n = len(sent)
    r = s.handle(None, {**base, "side": "buy", "if_symbol": "QQQ"})
    assert not r["ok"] and "gain side" in r["error"] and len(sent) == n
    # no position: refused too
    held[0] = Decimal(0)
    r = s.handle(None, {**base, "side": "sell"})
    assert not r["ok"] and "no /ESZ6 position" in r["error"]
    # a side already met
    held[0] = Decimal(2)
    r = s.handle(None, {**base, "side": "sell", "if_gte": "7000"})
    assert not r["ok"] and "already met" in r["error"]


def test_cancelling_a_bracket_side_cancels_the_bracket(tmp_path, monkeypatch):
    from test_session import make
    s, _ = make(tmp_path, monkeypatch)
    # cancelling either side cancels the bracket
    s.feed.orders = [{"order_id": 11, "complex_id": 5}, {"order_id": 12, "complex_id": 5}, {"order_id": 13, "complex_id": None}]
    monkeypatch.setattr(s.feed, "refresh", lambda: None)
    calls = []
    monkeypatch.setattr(orders, "cancel_complex", lambda cid: calls.append(("complex", cid)) or {})
    monkeypatch.setattr(orders, "cancel", lambda oid: calls.append(("order", oid)) or {})
    assert s.handle(None, {"op": "cancel", "order_id": 12})["ok"]
    assert s.handle(None, {"op": "cancel", "order_id": 13})["ok"]
    assert calls == [("complex", 5), ("order", 13)]


def test_orders_row_of_a_bracket_fills_the_bracket_form():
    c1 = {"symbol": "QQQ", "instrument-type": "Equity", "comparator": "gte", "threshold": "700", "action": "route"}
    c2 = {**c1, "comparator": "lte", "threshold": "600"}
    lim = {"order_id": 1, "complex_id": 9, "type": "Limit", "quantity": 1, "tif": "Day", "price": "7300",
           "stop": None, "condition": c1}
    stp = {"order_id": 2, "complex_id": 9, "type": "Stop", "quantity": 1, "tif": "Day", "price": None,
           "stop": "7000", "condition": c2}
    other = {"order_id": 3, "complex_id": None, "type": "Limit", "quantity": 2, "tif": "GTC", "price": "1",
             "stop": None, "condition": None}
    items = [lim, stp, other]
    want = {"quantity": 1, "type": "Bracket", "tif": "Day", "price": "7300", "stop": "7000",
            "condition": c1, "stop_condition": c2}
    assert orders_widget.form_of(stp, items) == orders_widget.form_of(lim, items) == want
    assert orders_widget.form_of(other, items)["type"] == "Limit"


def test_gain_side():
    I = orders.Instrument
    stock, fut = I("Equity", "QQQ"), I("Future", "/NNQZ6")
    call, put = I("Equity Option", "QQQ   261210C00639000"), I("Equity Option", "QQQ   261210P00639000")
    call.underlying = put.underlying = "QQQ"
    fput = I("Future Option", "./ESZ6 EW2Z6 261211P6040")
    fput.underlying = "/ES"
    assert orders.gain_side(stock, 5, "QQQ") == "gte" and orders.gain_side(stock, -5, "QQQ") == "lte"
    assert orders.gain_side(fut, 2, "/NNQH7") == "gte"            # the same product, another month
    assert orders.gain_side(call, 1, "QQQ") == "gte" and orders.gain_side(put, 1, "QQQ") == "lte"
    assert orders.gain_side(call, -1, "QQQ") == "lte" and orders.gain_side(put, -1, "QQQ") == "gte"
    assert orders.gain_side(fput, 1, "/ESZ6") == "lte"
    assert orders.gain_side(put, 1, "QQQ   261210P00639000") == "gte"  # the option itself
    assert orders.gain_side(put, 1, "SPY") is None and orders.gain_side(stock, 0, "QQQ") is None


def test_bracket_times_go_on_both_sides(lookups):
    from datetime import datetime
    from kurumi_trade.market import NY
    after = datetime(2026, 12, 11, 9, 45, tzinfo=NY)
    b = orders.build_bracket("/ES", "sell", 1, "Day", "7300", "7000", held=2, after=after)
    for o in b["orders"]:
        assert o["rules"] == {"route-after": "2026-12-11T14:45:00.000Z"}
