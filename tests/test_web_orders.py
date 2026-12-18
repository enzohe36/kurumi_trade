"""The orders panel (panels/orders.py): its rows, the filter, cancels."""
from decimal import Decimal

from kurumi_trade import orders
from kurumi_trade.panels import orders as W
from kurumi_trade.panels.orders import cells, form_of, matches, price_text
from webhelp import order, panel


def test_price_column():
    base = {"symbol": "F", "fill_price": None, "stop": None}
    assert price_text({**base, "type": "Limit", "price": "11.9", "status": "Live"}) == "11.90"
    assert price_text({**base, "type": "Market", "price": None, "status": "Live"}) == ""
    assert price_text({**base, "type": "Stop", "price": None, "stop": "11", "status": "Live"}) == "11.00"
    assert price_text({**base, "type": "Limit", "price": "11.9", "status": "Filled", "fill_price": "11.895"}) == "11.90"
    assert price_text({**base, "type": "Auto Mid", "price": None, "status": "Live"}) == ""


def test_prices_round_to_the_instruments_tick():
    fut = {"symbol": "/ESZ6", "itype": "Future", "ticks": [[None, "0.25"]], "fill_price": None, "stop": None}
    assert price_text({**fut, "type": "Limit", "price": "7000.5", "status": "Live"}) == "7000.50"
    opt = {"symbol": "SPY   261218C00700000", "itype": "Equity Option", "ticks": [["3", "0.01"], [None, "0.05"]],
           "fill_price": None, "stop": None}
    assert price_text({**opt, "type": "Limit", "price": "2.5", "status": "Live"}) == "2.50"
    assert W.fmt({"symbol": "X", "itype": "Future"}, Decimal("1.5")) == "1.50"  # tick unknown: at least 2 decimals


def test_filter_matches_symbol_its_options_and_futures_roots():
    o = order(symbol="SPY   261218C00700000", underlying="SPY")
    assert matches(o, "") and matches(o, "spy") and matches(o, ".SPY261218C700") and not matches(o, "QQQ")
    f = order(symbol="/ESZ6", underlying="/ESZ6")
    assert matches(f, "/ES") and matches(f, "/ESZ6") and matches(f, "/ESZ26") and not matches(f, "/NQ")


def test_an_empty_list_says_no_orders():
    p, hub = panel("orders")
    assert p.parts["table"]["rows"] == [] and p.parts["table"]["empty"] == "no orders"
    p.set_filter("spy")
    assert p.parts["table"]["empty"] == "no SPY orders" and p.parts["box:box"]["symbol"] == "SPY"
    assert hub.sent("link_symbol")[0]["symbol"] == "SPY"  # the pick goes to the link group
    p.set_filter("")
    assert p.parts["table"]["empty"] == "no orders" and len(hub.sent("link_symbol")) == 1


def test_rows_and_the_x():
    p, hub = panel("orders")
    p.dispatch({"op": "orders", "ok": True, "orders": [
        order(1), order(2, status="In Flight", cancellable=False), order(3, status="Filled", cancellable=False, fill_price="11.9"),
        order(4, status="Rejected", cancellable=False)]})
    rows = p.parts["table"]["rows"]
    assert [r["x"] for r in rows] == [1, 0, None, None]  # red, grayed out (working, no cancel to be had), none once finished
    assert [r["fg"] for r in rows] == ["fg", "fg", "hi", "dn"]
    assert rows[0]["c"] == ["F", "+1", "lmt", "11.90", "live"] and rows[0]["s"] == "F"
    p.dispatch({"op": "orders", "ok": False, "orders": [order(1)]})
    assert p.parts["table"]["rows"][0]["fg"] == "dim"  # old: dim (the board says why)


def test_a_cancel_is_sent_once_and_never_from_a_page_that_is_behind():
    p, hub = panel("orders")
    p.dispatch({"op": "orders", "ok": True, "orders": [order(1), order(2, cancellable=False)]})
    p.dispatch({"op": "ev", "ev": "x", "k": 1, "late": True})
    assert not hub.sent("cancel") and "behind" in hub.emitted("note")[0]["text"]
    p.dispatch({"op": "ev", "ev": "x", "k": 2})  # not cancellable
    p.dispatch({"op": "ev", "ev": "x", "k": 9})  # no such order
    assert not hub.sent("cancel")
    p.dispatch({"op": "ev", "ev": "x", "k": 1})
    p.dispatch({"op": "ev", "ev": "x", "k": 1})  # a second click while it is being cancelled
    assert [m["order_id"] for m in hub.sent("cancel")] == [1]
    assert p.parts["table"]["rows"][0]["x"] == 0  # grayed out meanwhile
    ref = hub.sent("cancel")[0]["ref"]
    p.dispatch({"op": "reply", "ref": ref, "ok": False, "error": "too late"})
    assert p.parts["table"]["rows"][0]["x"] == 1 and "too late" in hub.emitted("note")[-1]["text"]


def test_a_row_click_sends_its_symbol_and_order_to_the_trade_panels():
    p, hub = panel("orders")
    p.dispatch({"op": "orders", "ok": True, "orders": [order(1, type="Stop Limit", price="11.9", stop="12")]})
    p.dispatch({"op": "ev", "ev": "row", "k": 1})
    m = hub.sent("link_symbol")[0]
    assert m["symbol"] == "F" and m["trade"] and m["free"]
    assert m["form"]["type"] == "Stop Limit" and m["form"]["price"] == "11.9" and m["form"]["stop"] == "12"
    assert form_of(order(1, type="Auto Mid"))["type"] == "Auto Mid" and "price" not in form_of(order(1, type="Auto Mid"))
    assert cells(order(1, side="sell", filled="2", quantity="5"))[1] == "-2/5"
    assert orders.TYPE_CODE["Limit"] == "lmt"
