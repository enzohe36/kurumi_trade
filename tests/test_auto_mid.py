import time
import threading
from decimal import Decimal

from kurumi_trade import orders
from kurumi_trade.api import ApiError


class FakeBroker:
    """A broker for auto mid. books: (bid, ask) per quote call (the last repeats). script[i]: the
    i-th order placed: (status reads until it fills in full (None: never), quantity filled while
    it still works (a partial fill), 0 by default)."""

    def __init__(self, script, books):
        self.script, self.books = list(script), [tuple(map(Decimal, b)) for b in books]
        self.placed, self.cancels, self.orders = [], [], {}

    def quote(self, inst):
        return self.books.pop(0) if len(self.books) > 1 else self.books[0]

    def place(self, body):
        self.placed.append(body)
        oid = 100 + len(self.orders)
        after, partial = (tuple(self.script.pop(0)) + (0,))[:2] if self.script else (None, 0)
        self.orders[oid] = {"body": body, "after": after, "partial": partial, "reads": 0, "cancelled": False}
        return {"order": self.state(oid)}

    def state(self, oid):
        o = self.orders[oid]
        qty = o["body"]["legs"][0]["quantity"]
        if o["after"] is not None and o["reads"] >= o["after"] and not o["cancelled"]:
            status, shown = "Filled", qty
        else:
            status, shown = ("Cancelled" if o["cancelled"] else "Live"), o["partial"]
        fills = [{"fill-price": o["body"]["price"], "quantity": shown}] if shown else []
        return {"id": oid, "status": status, "legs": [{**o["body"]["legs"][0], "fills": fills}]}

    def get(self, oid):
        self.orders[oid]["reads"] += 1
        return self.state(oid)

    def cancel(self, oid):
        self.cancels.append(oid)
        if self.state(oid)["status"] != "Filled":
            self.orders[oid]["cancelled"] = True
        return self.state(oid)


def patch(monkeypatch, broker):
    for name in ("quote", "place", "get", "cancel"):
        monkeypatch.setattr(orders, name, getattr(broker, name))
    monkeypatch.setattr(orders, "sessions", lambda inst: None)  # (session rules: not looked up)
    monkeypatch.setattr(orders, "streamed", lambda inst, now=None: True)  # (not the clock's overnight)
    for name, v in (("STATUS_EVERY", 0.001), ("REST_EVERY", 0.001), ("FRESH_WAIT", 0.05)):
        monkeypatch.setattr(orders, name, v)


def run(side, qty, b, held=0, **kw):
    a = orders.AutoMid("auto-1", "F", side, qty, "Day", held, lambda: None, **kw)
    a.run()
    return a


def prices(b):
    return [o["price"] for o in b.placed]


def test_keeps_the_order_while_the_far_side_holds(monkeypatch):
    # our 11.95 bid becomes the best bid: the mid with it would be 11.955 -> 11.96 (chasing
    # ourselves); the ask hasn't moved, so the order stays
    b = FakeBroker([(4,)], [("11.94", "11.96"), ("11.95", "11.96")])
    patch(monkeypatch, b)
    a = run("buy", 3, b)
    assert prices(b) == ["11.95"] and b.cancels == []
    assert (a.status, a.summary()["filled"], a.summary()["fill_price"]) == ("Filled", "3", "11.95")


def test_a_flickering_ask_that_keeps_the_rounded_mid_keeps_the_order(monkeypatch):
    # placed at ceil((11.94 + 11.97) / 2) = 11.96; the ask flickers 11.97 <-> 11.98:
    # ceil((11.94 + 11.98) / 2) = 11.96 too: kept, no cancel
    b = FakeBroker([(6,)], [("11.94", "11.97"), ("11.96", "11.98"), ("11.96", "11.97"), ("11.96", "11.98")])
    patch(monkeypatch, b)
    run("buy", 1, b)
    assert prices(b) == ["11.96"] and b.cancels == []


def test_a_moved_ask_cancels_and_prices_from_the_book_without_the_order(monkeypatch):
    # ask 11.96 -> 11.98: cancelled; the book without it (11.94 / 11.98): ceil(11.96) = 11.96
    b = FakeBroker([(None,), (2,)], [("11.94", "11.96"), ("11.95", "11.98"), ("11.94", "11.98")])
    patch(monkeypatch, b)
    a = run("buy", 2, b)
    assert prices(b) == ["11.95", "11.96"] and b.cancels == [100]
    assert a.children == [100, 101] and (a.status, a.summary()["fill_price"]) == ("Filled", "11.96")


def test_a_quote_still_showing_the_cancelled_order_is_not_priced_from(monkeypatch):
    # after the cancel the feed still shows our 11.95 bid once: priced from the next quote
    # (11.94 / 11.98 -> 11.96), not from 11.95 / 11.98 (-> 11.97, chasing ourselves)
    b = FakeBroker([(None,), (2,)], [("11.94", "11.96"), ("11.95", "11.98"), ("11.95", "11.98"),
                                     ("11.94", "11.98")])
    patch(monkeypatch, b)
    run("buy", 1, b)
    assert prices(b) == ["11.95", "11.96"]


def test_someone_elses_order_at_the_old_price_counts_after_a_wait(monkeypatch):
    b = FakeBroker([(None,), (2,)], [("11.94", "11.96"), ("11.95", "11.98")])  # 11.95 stays: not ours
    patch(monkeypatch, b)
    run("buy", 1, b)
    assert prices(b) == ["11.95", "11.97"]


def test_outbid_reprices_from_the_new_bid(monkeypatch):
    b = FakeBroker([(None,), (2,)], [("11.94", "11.96"), ("11.97", "11.99")])
    patch(monkeypatch, b)
    run("buy", 1, b)
    assert prices(b) == ["11.95", "11.98"]  # ceil((11.97 + 11.99) / 2)


def test_sell_mirrors(monkeypatch):
    # sell at floor(11.95); our ask is the best ask (11.95), the bid drops to 11.92: cancelled,
    # the book without it 11.92 / 11.96 -> floor(11.94) = 11.94
    b = FakeBroker([(None,), (2,)], [("11.94", "11.96"), ("11.94", "11.95"), ("11.92", "11.95"), ("11.92", "11.96")])
    patch(monkeypatch, b)
    run("sell", 1, b, held=1)
    assert prices(b) == ["11.95", "11.94"]


def test_partial_fill_keeps_working(monkeypatch):
    b = FakeBroker([(5, 1)], [("11.94", "11.96")])
    patch(monkeypatch, b)
    a = run("buy", 3, b)
    assert prices(b) == ["11.95"] and b.cancels == [] and a.summary()["filled"] == "3"


def test_partial_fill_then_a_move_places_the_rest(monkeypatch):
    b = FakeBroker([(None, 1), (2,)], [("11.94", "11.96"), ("11.95", "11.98"), ("11.94", "11.98")])
    patch(monkeypatch, b)
    a = run("buy", 3, b)
    assert b.cancels == [100] and [o["legs"][0]["quantity"] for o in b.placed] == [3, 2]
    assert a.status == "Filled" and a.summary()["filled"] == "3"


class Feed:
    """A live QuoteFeed: each wait() delivers the next scripted quote."""

    def __init__(self, books):
        self.books, self.ver, self.watched = [tuple(map(Decimal, x)) for x in books], 1, []

    def watch(self, s):
        self.watched.append(s)

    def unwatch(self, s):
        self.watched.remove(s)

    def live(self):
        return True

    def version(self, s):
        return self.ver

    def get(self, s):
        return self.books[0]

    def wait(self, s, seen, timeout):
        if len(self.books) > 1:
            self.books.pop(0)
            self.ver += 1
        else:
            time.sleep(min(timeout, 0.001))
        return self.ver


def test_every_live_quote_is_checked(monkeypatch):
    b = FakeBroker([(None,), (3,)], [("1", "2")])  # (REST: not used while the feed is live)
    patch(monkeypatch, b)
    f = Feed([("11.94", "11.96"), ("11.95", "11.96"), ("11.95", "11.96"), ("11.95", "11.97"), ("11.94", "11.97")])
    a = run("buy", 1, b, quotes=f)
    assert prices(b) == ["11.95", "11.96"] and a.status == "Filled" and f.watched == []  # unwatched at the end


def test_overnight_a_stock_is_priced_from_rest_not_the_live_feed(monkeypatch):
    # DXLink keeps the last after-hours quote overnight: it looks live but isn't
    b = FakeBroker([(3,)], [("11.94", "11.96")])
    patch(monkeypatch, b)
    monkeypatch.setattr(orders, "streamed", lambda inst, now=None: False)
    f = Feed([("20.00", "20.10")])  # live, but stale
    a = run("buy", 1, b, quotes=f)
    assert prices(b) == ["11.95"] and a.status == "Filled"


def test_streamed_hours():
    from datetime import datetime
    from kurumi_trade.market import NY
    stock, opt = orders.Instrument("Equity", "SPY"), orders.Instrument("Equity Option", "SPY   261218C00700000")
    fut = orders.Instrument("Future", "/ESZ6")
    at = lambda h, m=0: datetime(2026, 12, 9, h, m, tzinfo=NY)  # noqa: E731
    assert orders.streamed(stock, at(4)) and orders.streamed(stock, at(19, 59)) and orders.streamed(opt, at(9, 30))
    assert not orders.streamed(stock, at(20)) and not orders.streamed(stock, at(3, 59)) and not orders.streamed(opt, at(23))
    assert orders.streamed(fut, at(23))


def test_cancel_stops_the_loop(monkeypatch):
    b = FakeBroker([(None,)], [("11.94", "11.96")])
    patch(monkeypatch, b)
    a = orders.AutoMid("auto-1", "F", "buy", 1, "Ext Overnight", 0, lambda: None)
    t = threading.Thread(target=a.run)
    t.start()
    while not b.placed:
        time.sleep(0.01)
    a.cancel()
    t.join(5)
    assert not t.is_alive() and a.summary()["status"] == "Cancelled" and a.summary()["filled"] == "0"


def test_api_error_stops_with_reason(monkeypatch):
    b = FakeBroker([], [("11.94", "11.96")])
    patch(monkeypatch, b)

    def refuse(body):
        raise ApiError(422, "x", '{"error": {"errors": [{"message": "not enough buying power"}]}}')
    monkeypatch.setattr(orders, "place", refuse)
    monkeypatch.setattr(orders, "live", lambda: [])  # (the recorded rejection: none)
    a = orders.AutoMid("auto-1", "F", "buy", 1, "Day", 0, lambda: None)
    a.run()
    assert (a.status, a.error) == ("Rejected", "not enough buying power")


def test_session_shows_one_row_and_cancels_by_auto_id(tmp_path, monkeypatch):
    from test_session import make
    s, _ = make(tmp_path, monkeypatch)
    a = orders.AutoMid("auto-1", "F", "buy", 3, "Day", 0, lambda: None)
    a.children = [100, 101]
    s.auto["auto-1"] = a
    api_rows = [{"order_id": i, "time": "t", "status": "Rejected" if i == 101 else "Cancelled"} for i in (100, 101, 7)]
    rows = s.merge_auto(api_rows)
    assert [r["order_id"] for r in rows] == [7, "auto-1"]  # the rejected order too is in the one row
    assert s.handle(None, {"op": "cancel", "order_id": "auto-1"}) == {"ok": True} and a.cancelled
    assert s.handle(None, {"op": "cancel", "order_id": "auto-9"})["ok"] is False


def test_refused_order_joins_the_run(tmp_path, monkeypatch):
    """tastytrade refuses a place (HTTP 422, no id) yet records a Rejected order: it must be part
    of the run's one row, not a second row."""
    from datetime import datetime, timedelta, timezone
    from test_session import make
    s, _ = make(tmp_path, monkeypatch)
    now = datetime.now(timezone.utc)

    def api_order(oid, price, ago):
        return {"id": oid, "status": "Rejected", "price": price, "received-at": (now - timedelta(seconds=ago)).isoformat(),
                "legs": [{"symbol": "SNDK", "action": "Buy to Open", "quantity": 1}]}
    recorded = [api_order(601, "98.48", 0), api_order(564, "98.48", 60), api_order(565, "97.00", 0)]

    def refuse(body):
        raise ApiError(422, "Your account does not have sufficient buying power")
    monkeypatch.setattr(orders, "quote", lambda sym: (Decimal("98.45"), Decimal("98.50")))
    monkeypatch.setattr(orders, "place", refuse)
    monkeypatch.setattr(orders, "live", lambda: recorded)
    monkeypatch.setattr(orders, "sessions", lambda inst: None)  # (session rules: not looked up)
    a = orders.AutoMid("auto-1", "SNDK", "buy", 1, "GTC Ext Overnight", 0, lambda: None)
    s.auto["auto-1"] = a
    a.run()
    assert a.status == "Rejected" and a.children == [601]  # not the older try, not another price
    rows = s.merge_auto([{"order_id": o["id"], "time": "t", "status": "Rejected"} for o in recorded])
    assert [r["order_id"] for r in rows] == [564, 565, "auto-1"]


def test_merge_waits_for_an_order_being_placed(tmp_path, monkeypatch):
    """The feed can see an order before place() has returned its id: the merge must wait."""
    from test_session import make
    s, _ = make(tmp_path, monkeypatch)
    a = orders.AutoMid("auto-1", "F", "buy", 1, "Day", 0, lambda: None)
    s.auto["auto-1"] = a
    a.placing.acquire()  # place() in flight
    out = []
    t = threading.Thread(target=lambda: out.append(s.merge_auto([{"order_id": 200, "time": "t", "status": "Rejected"}])))
    t.start()
    time.sleep(0.1)
    assert not out  # waiting
    a.children.append(200)  # the reply came back
    a.placing.release()
    t.join(1)
    assert [r["order_id"] for r in out[0]] == ["auto-1"]


def test_feed_refreshes_one_at_a_time():
    """An older fetch finishing last must not overwrite a newer list."""
    gate, calls = threading.Event(), []

    def fetch():
        calls.append(1)
        if len(calls) == 1:
            gate.wait(1)  # the first (older) fetch is slow
        return []
    feed = orders.OrderFeed(lambda items: None, fetch=fetch)
    t = threading.Thread(target=feed.refresh)
    t.start()
    time.sleep(0.05)
    t2 = threading.Thread(target=feed.refresh)
    t2.start()
    time.sleep(0.05)
    assert len(calls) == 1  # the second waits for the first
    gate.set()
    t.join(1), t2.join(1)
    assert len(calls) == 2


def test_mid_rounds_half_up_shown_and_toward_the_side_for_orders():
    D = Decimal
    f = orders.Instrument("Equity", "F")
    assert f.mid(D("11.97"), D("12.00")) == D("11.99") and f.mid(D("11.90"), D("12.00")) == D("11.95")
    assert f.mid(D("11.96"), D("11.99")) == D("11.98")         # 11.975: halves up
    assert f.mid(D("11.96"), D("11.98")) == D("11.97")         # on the tick: as is
    assert f.mid(11.9, 12.0) == D("11.95")  # floats: no float noise rounding a whole cent
    assert f.mid(D("0.1201"), D("0.1204")) == D("0.1203")
    assert f.mid(D("11.97"), D("12.00"), "buy") == D("11.99")  # 11.985: up, toward the ask
    assert f.mid(D("11.97"), D("12.00"), "sell") == D("11.98")  # down, toward the bid
    assert f.mid(D("11.96"), D("11.98"), "sell") == D("11.97")  # on the tick: as is
    mes = orders.Instrument("Future", "/MESZ6", D("0.25"))
    assert mes.mid(D("7294.75"), D("7295.00")) == D("7295.00")
    assert mes.mid(D("7294.50"), D("7295.00")) == D("7294.75")
    assert mes.mid(D("7294.75"), D("7295.00"), "sell") == D("7294.75")
    assert mes.mid(D("7294.50"), D("7294.75"), "buy") == D("7294.75")


def test_unconfirmed_cancel_stops_instead_of_placing_again(monkeypatch):
    b = FakeBroker([(None,)], [("11.94", "11.96"), ("11.95", "11.98")])  # the ask moves: cancel
    patch(monkeypatch, b)
    monkeypatch.setattr(orders, "cancel", lambda oid: b.cancels.append(oid))  # never takes effect
    real = orders.AutoMid._settle
    monkeypatch.setattr(orders.AutoMid, "_settle", lambda self, oid, deadline: real(self, oid, min(deadline, time.monotonic() + 0.1)))
    a = run("buy", 1, b)
    assert len(b.placed) == 1 and b.cancels == [100]  # no second order beside the live one
    assert a.status == "Rejected" and "still Live after cancel" in a.error


def test_child_orders_rest_in_every_session_never_ioc():
    import pytest
    tifs = {}
    for tif in ("Day", "GTC", "Ext", "GTC Ext", "Ext Overnight", "GTC Ext Overnight"):
        tifs[tif] = orders.AutoMid("auto-1", "F", "buy", 1, tif, 0, lambda: None).child_tif
    assert tifs == {"Day": "Day", "GTC": "Day", "Ext": "Ext", "GTC Ext": "Ext",
                    "Ext Overnight": "Ext Overnight", "GTC Ext Overnight": "Ext Overnight"}
    with pytest.raises(ValueError, match="not IOC"):
        orders.AutoMid("auto-1", "F", "buy", 1, "IOC", 0, lambda: None)

