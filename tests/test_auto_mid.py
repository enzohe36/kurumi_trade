import time
import threading
from decimal import Decimal
from decimal import Decimal as D

from kurumi_trade import orders
from kurumi_trade.api import ApiError


class FakeBroker:
    """A broker for auto mid. books: (bid, ask) per quote call (the last repeats). script[i]: the
    i-th order placed: (status reads until it fills in full (None: never), quantity filled while
    it still works (a partial fill), 0 by default)."""

    def __init__(self, script, books):
        self.script = list(script)
        self.books = [("old", *map(Decimal, b[1:])) if b[0] == "old" else tuple(map(Decimal, b)) for b in books]
        self.placed, self.cancels, self.orders = [], [], {}

    def quote(self, inst):
        """A REST snapshot: taken now, or (a book given as "old", ...) before any cancel."""
        b = self.books.pop(0) if len(self.books) > 1 else self.books[0]
        q = orders.Quote(b[1:] if b[0] == "old" else b)
        q.at = 0.0 if b[0] == "old" else time.time()
        return q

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
    for name, v in (("STATUS_EVERY", 0.001),):
        monkeypatch.setattr(orders, name, v)
    from kurumi_trade import quotes
    monkeypatch.setattr(quotes, "REST_EVERY", 0.0)  # (every book read a new REST quote)
    monkeypatch.setattr(quotes, "REST_RETRY", 0.0)
    monkeypatch.setattr(quotes.RestQuotes, "margin", 0.0)


def run(side, qty, b, held=0, **kw):
    a = orders.AutoMid("auto-1", "F", side, qty, "Day", held, lambda: None, **kw)
    a.run()
    return a


def prices(b):
    return [o["price"] for o in b.placed]


def test_keeps_the_order_while_it_is_the_best_bid(monkeypatch):
    # our 11.95 bid becomes the best bid (the quote shows it): it stays
    b = FakeBroker([(4,)], [("11.94", "11.96"), ("11.95", "11.96")])
    patch(monkeypatch, b)
    a = run("buy", 3, b)
    assert prices(b) == ["11.95"] and b.cancels == []
    assert (a.status, a.summary()["filled"], a.summary()["fill_price"]) == ("Filled", "3", "11.95")


def test_the_far_side_moving_doesnt_move_the_order(monkeypatch):
    # placed at 11.95; the ask runs to 11.99 and falls back to 11.96: still the best bid, kept
    b = FakeBroker([(6,)], [("11.94", "11.96"), ("11.95", "11.99"), ("11.95", "11.97"), ("11.95", "11.96")])
    patch(monkeypatch, b)
    run("buy", 1, b)
    assert prices(b) == ["11.95"] and b.cancels == []


def test_outbid_reprices_from_the_quote_that_showed_it(monkeypatch):
    # someone bids 11.97 above our 11.95: cancelled, then placed at that quote's mid, ceil(11.98),
    # without waiting for another quote (the next one would still be 11.97 / 11.99 anyway)
    b = FakeBroker([(None,), (2,)], [("11.94", "11.96"), ("11.97", "11.99")])
    patch(monkeypatch, b)
    a = run("buy", 1, b)
    assert prices(b) == ["11.95", "11.98"] and b.cancels == [100]
    assert a.children == [100, 101] and (a.status, a.summary()["fill_price"]) == ("Filled", "11.98")


def test_outbid_takes_a_newer_quote_that_still_shows_it(monkeypatch):
    # outbid at 11.97 / 11.99; by the time the cancel is confirmed the quote is 11.98 / 12.00:
    # newer and still outbidding us -> priced from it, 11.99
    b = FakeBroker([(None,), (2,)], [("11.94", "11.96"), ("11.97", "11.99"), ("11.98", "12.00")])
    patch(monkeypatch, b)
    run("buy", 1, b)
    assert prices(b) == ["11.95", "11.99"]


def test_outbid_ignores_a_newer_quote_at_our_old_price(monkeypatch):
    # outbid at 11.97 / 11.99; the next quote shows 11.95 (our cancelled price, maybe still us):
    # not used, the outbidding quote is -> 11.98
    b = FakeBroker([(None,), (2,)], [("11.94", "11.96"), ("11.97", "11.99"), ("11.95", "11.99")])
    patch(monkeypatch, b)
    run("buy", 1, b)
    assert prices(b) == ["11.95", "11.98"]


def test_sell_mirrors(monkeypatch):
    # sell at floor(11.95) = 11.95; the bid dropping changes nothing; someone asks 11.93 below
    # us: cancelled, placed at floor((11.90 + 11.93) / 2) = 11.91
    b = FakeBroker([(None,), (2,)], [("11.94", "11.96"), ("11.90", "11.95"), ("11.90", "11.93")])
    patch(monkeypatch, b)
    run("sell", 1, b, held=1)
    assert prices(b) == ["11.95", "11.91"] and b.cancels == [100]


def test_partial_fill_keeps_working(monkeypatch):
    b = FakeBroker([(5, 1)], [("11.94", "11.96")])
    patch(monkeypatch, b)
    a = run("buy", 3, b)
    assert prices(b) == ["11.95"] and b.cancels == [] and a.summary()["filled"] == "3"


def test_partial_fill_then_a_move_places_the_rest(monkeypatch):
    b = FakeBroker([(None, 1), (2,)], [("11.94", "11.96"), ("11.97", "11.99")])
    patch(monkeypatch, b)
    a = run("buy", 3, b)
    assert b.cancels == [100] and [o["legs"][0]["quantity"] for o in b.placed] == [3, 2]
    assert a.status == "Filled" and a.summary()["filled"] == "3"


def test_streamed_hours():
    from datetime import datetime
    from kurumi_trade.market import NY
    stock, opt = orders.Instrument("Equity", "SPY"), orders.Instrument("Equity Option", "SPY   261218C00700000")
    fut = orders.Instrument("Future", "/ESZ6")
    at = lambda h, m=0: datetime(2026, 12, 9, h, m, tzinfo=NY)  # noqa: E731
    assert orders.streamed(fut, at(23)) and orders.streamed(fut, at(12))  # futures: always (one exchange)
    assert not orders.streamed(stock, at(12)) and not orders.streamed(opt, at(12))  # STREAM_STOCKS off: REST
    orders.STREAM_STOCKS = True
    try:
        sa = []
        orig = orders.session_at
        orders.session_at = lambda i, allowed=None, t=None: sa.append(t) or ("regular" if 9.5 <= datetime.fromtimestamp(t, NY).hour + datetime.fromtimestamp(t, NY).minute / 60 < 16 else None)
        assert orders.streamed(stock, at(9, 30)) and orders.streamed(opt, at(15, 59))
        assert not orders.streamed(stock, at(9, 29)) and not orders.streamed(stock, at(16)) and not orders.streamed(opt, at(23))
    finally:
        orders.STREAM_STOCKS = False
        orders.session_at = orig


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
    b = FakeBroker([(None,)], [("11.94", "11.96"), ("11.97", "11.99")])  # outbid: cancel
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



def test_auto_mid_prices_at_the_plain_mid_toward_the_fill_side(monkeypatch):
    # 11.90 x 300 / 12.01 x 100: the mid 11.955, sizes ignored; buying up 11.96, selling down 11.95
    b = FakeBroker([(2,)], [("11.90", "12.01", "300", "100")])
    patch(monkeypatch, b)
    run("buy", 1, b)
    assert prices(b) == ["11.96"]
    b = FakeBroker([(2,)], [("11.90", "12.01", "300", "100")])
    patch(monkeypatch, b)
    run("sell", 1, b)
    assert prices(b) == ["11.95"]


def test_the_order_stays_while_nobody_is_better_on_its_side(monkeypatch):
    a = orders.AutoMid("auto-1", "F", "buy", 1, "Day", 0, lambda: None)
    assert a.keep(D("11.95"), D("11.95"), D("12.00"), D(150), D(1))   # sizes don't count
    assert a.keep(D("11.95"), D("11.95"), D("12.10"))                   # the ask ran away: kept
    assert a.keep(D("11.95"), D("11.95"), D("11.96"))                   # the ask came closer: kept
    assert a.keep(D("11.95"), D("11.94"), D("11.97"))                   # (a bid below ours)
    assert not a.keep(D("11.95"), D("11.96"), D("12.00"))               # someone bids above it
    assert a.keep(D("11.95"), D("11.97"), D("11.96"))                   # crossed: no move on it
    s = orders.AutoMid("auto-1", "F", "sell", 1, "Day", 0, lambda: None)
    assert s.keep(D("11.95"), D("11.80"), D("11.95"))                   # the bid fell: kept
    assert not s.keep(D("11.95"), D("11.90"), D("11.94"))               # someone asks below it


def test_a_cancel_ends_the_run_at_once(monkeypatch):
    b = FakeBroker([(None,)], [("11.94", "11.96")])
    patch(monkeypatch, b)
    a = orders.AutoMid("auto-1", "F", "buy", 1, "Day", 0, lambda: None)
    t = threading.Thread(target=a.run)
    t.start()
    while not b.placed:
        time.sleep(0.01)
    t0 = time.monotonic()
    a.cancel()
    t.join(5)
    assert not t.is_alive() and time.monotonic() - t0 < 1 and a.status == "Cancelled"


def test_a_fill_ends_the_run(monkeypatch):
    b = FakeBroker([(3,)], [("11.94", "11.96")])
    patch(monkeypatch, b)
    a = orders.AutoMid("auto-1", "F", "buy", 1, "Day", 0, lambda: None)
    t0 = time.monotonic()
    a.run()
    assert a.status == "Filled" and time.monotonic() - t0 < 1  # (status read every STATUS_EVERY)


def test_session_refuses_a_rest(tmp_path, monkeypatch):
    from test_session import make
    s, _ = make(tmp_path, monkeypatch)
    monkeypatch.setattr(orders, "instrument", lambda sym: orders.Instrument("Equity", "F"))
    monkeypatch.setattr(orders, "position", lambda inst: (Decimal(0), None))
    monkeypatch.setattr(orders, "sessions", lambda inst: None)
    monkeypatch.setattr(orders.AutoMid, "run", lambda self: None)  # (not started)
    r = s.handle(None, {"op": "order", "symbol": "F", "side": "buy", "quantity": 1, "type": "Auto Mid"})
    assert r["ok"] and "rest" not in r["auto"]
    r = s.handle(None, {"op": "order", "symbol": "F", "side": "buy", "quantity": 1, "type": "Auto Mid", "rest": "3"})
    assert not r["ok"] and "rest" in r["error"]


def test_a_bad_quote_neither_prices_nor_moves_an_order(monkeypatch):
    assert orders.usable(D("11.90"), D("12.00"))
    for b, a in ((D("12.00"), D("12.00")), (D("12.01"), D("12.00")), (None, D("12.00")), (D(0), D("1"))):
        assert not orders.usable(b, a)
    monkeypatch.setattr(orders, "BAD_WAIT", 0.001)
    # first a locked book (11.95 / 11.95), then a usable one: priced from that
    b = FakeBroker([(2,)], [("11.95", "11.95"), ("11.94", "11.96")])
    patch(monkeypatch, b)
    run("buy", 1, b)
    assert prices(b) == ["11.95"]
    a = orders.AutoMid("auto-1", "F", "buy", 1, "Day", 0, lambda: None)
    assert a.keep(D("11.95"), D("11.97"), D("11.96"))  # crossed: no move on it


def test_a_live_update_moves_the_order_at_once(monkeypatch):
    from kurumi_trade import quotes
    b = FakeBroker([(None,), (2,)], [("11.94", "11.96")])
    patch(monkeypatch, b)
    monkeypatch.setattr(orders, "quote", lambda i: (_ for _ in ()).throw(AssertionError("no REST: live")))

    class Feed:
        def __init__(self):
            self.q, self.v, self.c = (D("11.94"), D("11.96"), None, None), 1, threading.Condition()
        def watch(self, s): pass
        def unwatch(self, s): pass
        def get(self, s): return self.q
        def version(self, s): return self.v
        def wait(self, s, seen, timeout):
            with self.c:
                self.c.wait_for(lambda: self.v != seen, timeout)
            return self.v
        def push(self, q):
            with self.c:
                self.q, self.v = q, self.v + 1
                self.c.notify_all()
    feed = Feed()
    a = orders.AutoMid("auto-1", "F", "buy", 1, "Day", 0, lambda: None, books=quotes.Books(feed))
    t = threading.Thread(target=a.run)
    t.start()
    while not b.placed:
        time.sleep(0.005)
    feed.push((D("11.95"), D("11.98"), None, None))  # the ask moved: no move
    time.sleep(0.15)
    assert b.cancels == []
    feed.push((D("11.97"), D("11.99"), None, None))  # outbid: a move
    t0 = time.monotonic()
    while not b.cancels and time.monotonic() - t0 < 2:
        time.sleep(0.005)
    took = time.monotonic() - t0
    t.join(5)
    assert b.cancels == [100] and took < 0.2  # (at once)
    assert prices(b) == ["11.95", "11.98"]


def test_a_slow_status_read_doesnt_hold_up_an_outbid(monkeypatch):
    from kurumi_trade import quotes
    b = FakeBroker([(None,), (2,)], [("11.94", "11.96")])
    patch(monkeypatch, b)
    monkeypatch.setattr(orders, "STATUS_EVERY", 0.05)
    slow = threading.Event()
    real_get = b.get
    monkeypatch.setattr(orders, "get", lambda oid: (slow.is_set() and time.sleep(1.0)) or real_get(oid))

    class Feed:
        def __init__(self):
            self.q, self.v, self.c = (D("11.94"), D("11.96"), None, None), 1, threading.Condition()
        def watch(self, s): pass
        def unwatch(self, s): pass
        def get(self, s): return self.q
        def version(self, s): return self.v
        def wait(self, s, seen, timeout):
            with self.c:
                self.c.wait_for(lambda: self.v != seen, timeout)
            return self.v
        def push(self, q):
            with self.c:
                self.q, self.v = q, self.v + 1
                self.c.notify_all()
    feed = Feed()
    a = orders.AutoMid("auto-1", "F", "buy", 1, "Day", 0, lambda: None, books=quotes.Books(feed))
    t = threading.Thread(target=a.run)
    t.start()
    while not b.placed:
        time.sleep(0.005)
    slow.set()  # status reads now take 1 s
    time.sleep(0.1)  # (one is under way)
    t0 = time.monotonic()
    feed.push((D("11.97"), D("11.99"), None, None))  # outbid
    while not b.cancels and time.monotonic() - t0 < 3:
        time.sleep(0.005)
    took = time.monotonic() - t0
    slow.clear()
    t.join(5)
    assert b.cancels == [100] and took < 0.2  # (not after the slow read)
