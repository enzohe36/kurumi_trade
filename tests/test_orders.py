import time
from decimal import Decimal

import pytest

from kurumi_trade import orders
from test_session import connect, make

FILLED = {  # shape of a real filled order (GET /accounts/{a}/orders/{id}), trimmed
    "id": 7, "received-at": "2026-12-07T08:27:36.213+00:00", "order-type": "Limit", "time-in-force": "Day",
    "price": "11.96", "price-effect": "Debit", "size": 3, "status": "Filled", "cancellable": False,
    "legs": [{"symbol": "F", "action": "Buy to Open", "quantity": 3, "remaining-quantity": 0,
              "fills": [{"fill-price": "11.95", "quantity": 1}, {"fill-price": "11.96", "quantity": 2}]}]}


def test_build_open_close_and_prices():
    b = orders.build("F", "buy", "3", "Limit", "Day", price="11.96")
    assert b["legs"][0] == {"instrument-type": "Equity", "symbol": "F", "quantity": 3, "action": "Buy to Open"}
    assert (b["price"], b["price-effect"]) == ("11.96", "Debit") and "stop-trigger" not in b
    assert orders.build("F", "sell", 3, "Market", "Day", held=3)["legs"][0]["action"] == "Sell to Close"
    assert orders.build("F", "sell", 1, "Market", "Day")["legs"][0]["action"] == "Sell to Open"
    assert orders.build("F", "buy", 1, "Market", "Day", held=-2)["legs"][0]["action"] == "Buy to Close"
    s = orders.build("F", "sell", 1, "Stop Limit", "GTC", price="11", stop="11.5", held=1)
    assert (s["price"], s["price-effect"], s["stop-trigger"]) == ("11", "Credit", "11.5")
    assert "price" not in orders.build("F", "buy", 1, "Stop", "Day", stop="12")


@pytest.mark.parametrize("kw, msg", [
    ({"quantity": "0"}, "quantity"), ({"quantity": "1.5"}, "whole"), ({"price": ""}, "price"),
    ({"side": "hold"}, "side"), ({"type": "Pegged"}, "type"), ({"tif": "Week"}, "tif"),
    ({"side": "sell", "held": 2, "quantity": 3}, "at most 2"),
])
def test_build_rejects(kw, msg):
    args = {"inst": "F", "side": "buy", "quantity": 1, "type": "Limit", "tif": "Day", "price": "1", **kw}
    with pytest.raises(ValueError, match=msg):
        orders.build(**args)


def test_summary_uses_fills_not_limit_price():
    s = orders.summary(FILLED)
    assert (s["side"], s["filled"], s["quantity"], s["price"]) == ("buy", "3", 3, "11.96")
    assert s["fill_price"] == "11.9567"  # (11.95 + 2 * 11.96) / 3, to 4 decimals


def test_feed_orders_working_first_and_pushes_changes():
    working = {**FILLED, "id": 8, "status": "Live", "cancellable": True,
               "received-at": "2026-12-07T08:00:00+00:00", "legs": [{**FILLED["legs"][0], "fills": []}]}
    old_done = {**FILLED, "id": 6, "received-at": "2026-12-07T07:00:00+00:00"}
    api = [old_done, FILLED, working]
    seen = []
    feed = orders.OrderFeed(seen.append, fetch=lambda: api)
    feed.refresh()
    assert [o["order_id"] for o in seen[-1]] == [8, 7, 6]  # working, then newest finished
    feed.refresh()
    assert len(seen) == 1  # unchanged: no push
    api[2] = {**working, "status": "Cancelled", "cancellable": False}
    feed.refresh()
    assert [o["order_id"] for o in seen[-1]] == [7, 8, 6]  # finished now: sorted among the others
    assert seen[-1][1]["status"] == "Cancelled"
    feed.fetch = lambda: 1 / 0
    feed.refresh()  # errors keep the last list
    assert feed.list() == seen[-1]


def test_session_order_ops(tmp_path, monkeypatch):
    s, _ = make(tmp_path, monkeypatch)
    placed, previewed = [], []
    monkeypatch.setattr(orders, "instrument", lambda s: orders.Instrument("Equity", str(s).upper()))
    monkeypatch.setattr(orders, "position", lambda sym: (Decimal(3), Decimal("11.96")))
    monkeypatch.setattr(orders, "place", lambda b: placed.append(b) or {"order": FILLED, "warnings": []})
    monkeypatch.setattr(orders, "preview", lambda b: previewed.append(b) or {"order": {}, "warnings": []})
    monkeypatch.setattr(orders, "live", lambda: [FILLED] if placed else [])
    s.feed.refresh()  # (the first read: none)
    wid = s.open("orders")
    c = connect(s, wid)  # plain hello: no pushes wanted
    s.handle(c, {"op": "hello", "id": wid, "want": ["orders"]})
    assert c.sent[-1] == {"op": "orders", "orders": [], "ok": True}
    r = s.handle(None, {"op": "order", "symbol": "f", "side": "sell", "quantity": 3, "type": "Market", "dry_run": True})
    assert r["ok"] and r["dry_run"] and previewed[0]["legs"][0]["action"] == "Sell to Close" and not placed
    assert s.handle(c, {"op": "order", "ref": 5, "symbol": "F", "side": "buy", "quantity": 3, "price": "11.96"}) is None
    end = time.time() + 3
    while not (r := next((m for m in c.sent if m["op"] == "reply"), None)) and time.time() < end:
        time.sleep(0.005)  # (answered once tastytrade has: on a thread of its own)
    assert r["ref"] == 5 and r["ok"]
    assert placed[0]["legs"][0]["action"] == "Buy to Open"
    s.feed.publish()  # (run()'s thread does)
    assert [m["orders"][0]["order_id"] for m in c.sent if m["op"] == "orders" and m["orders"]][-1] == 7
    assert s.handle(None, {"op": "orders"})["orders"][0]["fill_price"] == "11.9567"
    assert s.wants("orders")
    bad = s.handle(None, {"op": "order", "symbol": "F", "side": "buy", "quantity": 0, "price": "1"})
    assert bad == {"ok": False, "error": "quantity must be > 0"}


def test_future_instrument():
    mes = orders.Instrument("Future", "/MESZ6", Decimal("0.25"), "/MESZ26:XCME")
    assert mes.to_tick("7294.875") == Decimal("7295.00")
    assert mes.to_tick("7294.1") == Decimal("7294.00")
    assert mes.decimals() == 2
    body = orders.build(mes, "buy", 1, "Limit", "GTC", "7000")
    assert body["legs"] == [{"instrument-type": "Future", "symbol": "/MESZ6", "quantity": 1, "action": "Buy to Open"}]
    assert orders.to_tick("0.12345") == Decimal("0.1235") and orders.to_tick("11.985") == Decimal("11.99")


def test_summary_carries_the_reject_reason():
    o = {"id": 7, "received-at": "2026-12-07T21:29:37+00:00", "order-type": "Limit", "time-in-force": "GTC",
         "price": "3.11", "status": "Rejected", "reject-reason": "Your account does not have sufficient buying power.  ",
         "legs": [{"symbol": "SPY   261208P00721000", "action": "Buy to Open", "quantity": 1, "fills": []}]}
    s = orders.summary(o)
    assert s["status"] == "Rejected" and s["error"] == "Your account does not have sufficient buying power."
    assert orders.summary({**o, "status": "Cancelled", "reject-reason": None})["error"] is None


def test_a_futures_contract_in_words(monkeypatch):
    """As an option: the root and the date, with its year; the date the last trading date (the symbol has none)."""
    from kurumi_trade import orders
    f = {"symbol": "/ESH7", "streamer-symbol": "/ESH27:XCME", "tick-size": "0.25", "expiration-date": "2027-03-19", "last-trade-date": "2027-03-18"}
    assert orders.future_label(f) == "/ES 03/18/2027"
    assert orders.future_label({"symbol": "/ESH7", "expiration-date": "2027-03-19"}) == "/ES 03/19/2027"  # (no last trading date listed)
    assert orders.future_label({"symbol": "/ESH7"}) is None
    monkeypatch.setattr(orders, "access_token", lambda: "t")
    monkeypatch.setattr(orders, "futures_contract", lambda sym, access: f)
    assert orders.spelled("/ESH7") == orders.spelled("/ESH27:XCME") == "/ES 03/18/2027"
    assert orders.spelled(".SPY281215C700") == "SPY 12/15/2028 call 700"  # (a far one says its year, as every one)
    assert orders.spelled("SPY") is None and orders.spelled("/ES") is None and orders.spelled("") is None
    monkeypatch.setattr(orders, "_instruments", {})
    assert orders._future(f).words == "/ES 03/18/2027" and orders.Instrument("Equity", "F").words is None

    def down(sym, access):
        raise OSError("offline")
    monkeypatch.setattr(orders, "futures_contract", down)
    assert orders.spelled("/ESH7") is None  # (the title is then the symbol)


def test_option_label():
    from kurumi_trade.orders import option_label
    assert option_label(".SPY261208C730") == "SPY 12/08/2026 call 730"
    assert option_label("SPY   261208P00730500") == "SPY 12/08/2026 put 730.5"
    assert option_label(".SPXW261218P6000") == "SPXW 12/18/2026 put 6000"
    assert option_label("./ESZ6 EW2Z6 261211C6040") == "/ESZ6 12/11/2026 call 6040"
    assert option_label("SPY") is None and option_label("/ESZ6") is None


def test_short_symbol():
    from kurumi_trade.orders import short_symbol
    assert short_symbol("SPY   261218C00600000") == ".SPY261218C600"
    assert short_symbol("SPXW  261208P06850500") == ".SPXW261208P6850.5"
    assert short_symbol("./ESZ6 EW2Z6 261211C6040") == "./ESZ6 EW2Z6 261211C6040"
    assert short_symbol("AAPL") == "AAPL"


def test_futures_option_symbols_with_full_fields():
    # tastytrade pads the future and the option contract to 6 chars each: /MNQ, /MES fill both
    from kurumi_trade.orders import fut_option, option_label
    from kurumi_trade.market import future_product
    assert fut_option("./MNQZ6MN2BZ6261208C26600") == ("/MNQZ6", "/MNQ", "261208", "C", "26600")
    assert fut_option("./ESZ6 E2BZ6 261208C7045") == ("/ESZ6", "/ES", "261208", "C", "7045")
    assert fut_option("./6EH7 EUUF7 270108C1.13") == ("/6EH7", "/6E", "270108", "C", "1.13")
    assert fut_option("./CLF7 NL2Z6 261208P86.5")[1] == "/CL"
    assert fut_option("/MNQZ6") is None and fut_option("SPY   261218C00600000") is None
    assert option_label("./MNQZ6MN2BZ6261208C26600") == "/MNQZ6 12/08/2026 call 26600"
    assert future_product("./MNQZ6MN2BZ6261208C26600") == "MNQ"
    assert future_product("./ESZ6 E2BZ6 261208C7045") == "ES"


def test_tick_lookup_retries_only_when_unanswered(monkeypatch):
    """No answer (network, 5xx): asked again at the next poll; tastytrade's "no": not until a refresh."""
    from kurumi_trade.api import ApiError
    calls, fail = [], [OSError("down")]

    def typed(kind, sym):
        calls.append(sym)
        if fail:
            raise fail[0]
        return orders.Instrument("Future", sym, orders.Decimal("0.25"))
    monkeypatch.setattr(orders, "typed", typed)
    orders._no_ticks.clear()
    item = {"symbol": "/MESZ6", "itype": "Future"}
    assert orders.with_ticks([item])[0]["ticks"] is None
    fail[0] = ApiError(503, "unavailable")
    orders.with_ticks([item])
    fail.clear()
    assert orders.with_ticks([item])[0]["ticks"] == [[None, "0.25"]] and len(calls) == 3
    fail.append(LookupError("delisted"))
    item2 = {"symbol": "/MESH7", "itype": "Future"}
    orders.with_ticks([item2]), orders.with_ticks([item2])
    assert calls.count("/MESH7") == 1                     # "no": not asked again
    orders.clear_caches()
    orders.with_ticks([item2])
    assert calls.count("/MESH7") == 2                     # until a refresh
    orders._no_ticks.clear()


def test_with_ticks_looks_each_symbol_up_once(monkeypatch):
    from decimal import Decimal
    from kurumi_trade import orders
    looked = []

    def typed(kind, sym):
        looked.append(sym)
        if sym == "/BAD":
            raise LookupError("gone")
        return orders.Instrument("Future", sym, Decimal("0.25"))
    monkeypatch.setattr(orders, "typed", typed)
    monkeypatch.setattr(orders, "_no_ticks", set())
    items = [{"symbol": "F", "itype": "Equity"}, {"symbol": "/ESZ6", "itype": "Future"},
             {"symbol": "/BAD", "itype": "Future"}]
    out = orders.with_ticks(items)
    assert [o["ticks"] for o in out] == [None, [[None, "0.25"]], None]
    orders.with_ticks(items)
    assert looked == ["/ESZ6", "/BAD", "/ESZ6"]  # stocks never; a failed symbol isn't retried
