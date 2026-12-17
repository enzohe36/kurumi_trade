import time
import threading
from decimal import Decimal
from decimal import Decimal as D

from kurumi_trade import orders
from kurumi_trade.api import ApiError


class FakeBooks:
    """quotes.Books over the broker's books: the next one comes with each wait, each book read
    and each cancel (time passes); the last repeats."""

    def __init__(self, broker):
        self.b, self.n = broker, 0

    def watch(self, inst, first=False): pass
    def unwatch(self, inst): pass
    def latest(self, inst): return (*self.b.book, None, None)
    def token(self, inst): return self.n

    def book(self, inst):
        self.b.next()
        return self.latest(inst)

    def wait_new(self, inst, token, timeout):
        self.b.next()
        self.n += 1
        time.sleep(0.001)
        return self.n


class FakeBroker:
    """A broker for auto mid. books: (bid, ask), one after the other (FakeBooks). script[i]: the
    i-th order placed: (status reads until it fills in full (None: never), quantity filled while
    it still works (a partial fill), 0 by default)."""

    def __init__(self, script, books):
        self.script = list(script)
        self.books = [tuple(map(Decimal, b)) for b in books]
        self.book = None
        self.placed, self.cancels, self.orders = [], [], {}

    def next(self):
        self.book = self.books.pop(0) if len(self.books) > 1 else self.books[0]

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
        self.next()
        if self.state(oid)["status"] != "Filled":
            self.orders[oid]["cancelled"] = True
        return self.state(oid)


def patch(monkeypatch, broker):
    for name in ("place", "get", "cancel"):
        monkeypatch.setattr(orders, name, getattr(broker, name))
    monkeypatch.setattr(orders, "sessions", lambda inst: None)  # (session rules: not looked up)
    from kurumi_trade import quotes
    monkeypatch.setattr(quotes, "Books", lambda: FakeBooks(broker))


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
        recorded[0]["external-identifier"] = body["external-identifier"]
        raise ApiError(422, "Your account does not have sufficient buying power")
    monkeypatch.setattr(orders, "place", refuse)
    monkeypatch.setattr(orders, "live", lambda: recorded)
    monkeypatch.setattr(orders, "sessions", lambda inst: None)  # (session rules: not looked up)
    a = orders.AutoMid("auto-1", "SNDK", "buy", 1, "GTC Ext Overnight", 0, lambda: None,
                       books=FakeBooks(FakeBroker([], [("98.45", "98.50")])))
    s.auto["auto-1"] = a
    a.run()
    assert a.status == "Rejected"
    rows = s.merge_auto([{"order_id": o["id"], "time": "t", "status": "Rejected", "tag": o.get("external-identifier")}
                         for o in recorded])
    assert [r["order_id"] for r in rows] == [564, 565, "auto-1"]


def test_an_order_seen_before_its_answer_is_already_in_the_runs_row(tmp_path, monkeypatch):
    """The feed can see an order before place() has returned its id: its tag says whose it is."""
    from test_session import make
    s, _ = make(tmp_path, monkeypatch)
    a = orders.AutoMid("auto-1", "F", "buy", 1, "Day", 0, lambda: None)
    s.auto["auto-1"] = a
    a.tags.add("k1")  # place() in flight
    rows = s.merge_auto([{"order_id": 200, "time": "t", "status": "Live", "tag": "k1"},
                         {"order_id": 201, "time": "t", "status": "Live", "tag": None}])
    assert [r["order_id"] for r in rows] == [201, "auto-1"]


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


def stuck(monkeypatch, b, status="Live", cancellable=False):
    """An outbid order whose cancel tastytrade won't take: it goes on working (`status`, and
    cancellable as tastytrade says), so the run stops with it left at the broker."""
    patch(monkeypatch, b)
    monkeypatch.setattr(orders, "cancel", lambda oid: b.cancels.append(oid))  # never takes effect
    monkeypatch.setattr(orders, "PACE", 0.001)
    real = orders.AutoMid._settle
    monkeypatch.setattr(orders.AutoMid, "_settle", lambda self, oid, deadline: real(self, oid, min(deadline, time.time() + 0.1)))
    def get(oid):  # a working order reads as `status`; a finished one as it is
        o = b.get(oid)
        return {**o, "status": status, "cancellable": cancellable} if o["status"] == "Live" else o
    monkeypatch.setattr(orders, "get", get)


def test_unconfirmed_cancel_stops_instead_of_placing_again(monkeypatch):
    b = FakeBroker([(None,)], [("11.94", "11.96"), ("11.97", "11.99")])  # outbid: cancel
    stuck(monkeypatch, b)
    a = orders.AutoMid("auto-1", "F", "buy", 1, "Day", 0, lambda: None)
    a.gone.set()  # (don't watch the stray order here: test_a_stopped_run_shows_its_order_as_ongoing does)
    a.run()
    assert len(b.placed) == 1 and b.cancels == [100]  # no second order beside the live one
    assert a.status == "Rejected" and "still Live after cancel" in a.error


def test_a_stopped_run_shows_its_order_as_ongoing_and_uncancellable(monkeypatch):
    """A cancel tastytrade won't confirm stops the run, but its order is still working there: the
    row must show that order (ongoing, no x: tastytrade refuses the cancel), not "rejected"."""
    b = FakeBroker([(None,)], [("11.94", "11.96"), ("11.97", "11.99")])
    stuck(monkeypatch, b, status="In Flight")
    a = orders.AutoMid("auto-1", "F", "buy", 1, "Day", 0, lambda: None)
    threading.Thread(target=a.run, daemon=True).start()
    for _ in range(200):
        if a.stray:
            break
        time.sleep(0.01)
    s = a.summary()
    assert (s["status"], s["cancellable"]) == ("In Flight", False)  # the order's own state, x grayed out
    assert (s["price"], s["filled"], s["type"]) == ("11.95", "0", orders.AUTO_MID)
    assert a.status == "Rejected" and a.stray["id"] == 100  # (the run did stop, with its reason)
    a.gone.set()


def test_a_stray_order_that_fills_shows_the_fill(monkeypatch):
    """The run stopped, but the order it left can still fill: the row ends as filled, at its price."""
    b = FakeBroker([(None,)], [("11.94", "11.96"), ("11.97", "11.99")])
    stuck(monkeypatch, b, status="In Flight")
    stray, fills = orders.get, {"on": False}

    def get(oid):  # it fills once the test says so
        o = stray(oid)
        if not fills["on"]:
            return o
        return {**o, "status": "Filled", "cancellable": False,
                "legs": [{**o["legs"][0], "fills": [{"fill-price": "11.95", "quantity": 1}]}]}
    monkeypatch.setattr(orders, "get", get)
    a = orders.AutoMid("auto-1", "F", "buy", 1, "Day", 0, lambda: None)
    t = threading.Thread(target=a.run, daemon=True)
    t.start()
    for _ in range(200):
        if a.stray:
            break
        time.sleep(0.01)
    assert a.summary()["status"] == "In Flight"
    fills["on"] = True
    t.join(2)
    s = a.summary()
    assert (s["status"], s["filled"], s["fill_price"], s["cancellable"]) == ("Filled", "1", "11.95", False)
    assert a.stray is None and len(b.placed) == 1  # (the run never placed beside it)


def test_a_stray_order_can_still_be_cancelled(monkeypatch):
    """tastytrade takes the cancel later (the x comes back, or the session quits): the run's
    cancel() goes to the order it left, and the row ends cancelled."""
    b = FakeBroker([(None,)], [("11.94", "11.96"), ("11.97", "11.99")])
    stuck(monkeypatch, b, status="In Flight", cancellable=True)
    a = orders.AutoMid("auto-1", "F", "buy", 1, "Day", 0, lambda: None)
    t = threading.Thread(target=a.run, daemon=True)
    t.start()
    for _ in range(200):
        if a.stray:
            break
        time.sleep(0.01)
    assert a.summary()["cancellable"] is True  # tastytrade takes a cancel now: the x is live
    monkeypatch.setattr(orders, "cancel", b.cancel)  # it works this time
    a.cancel()
    t.join(2)
    assert b.cancels == [100, 100] and a.summary()["status"] == "Cancelled" and a.stray is None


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
    assert a.status == "Filled" and time.monotonic() - t0 < 1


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


class Pushed(FakeBooks):
    """Books whose only changes are push()ed."""

    def __init__(self, bid, ask):
        self.q, self.n, self.c = (D(bid), D(ask), None, None), 0, threading.Condition()

    def latest(self, inst): return self.q
    def book(self, inst): return self.q

    def push(self, bid, ask):
        with self.c:
            self.q, self.n = (D(bid), D(ask), None, None), self.n + 1
            self.c.notify_all()

    def wait_new(self, inst, token, timeout):
        with self.c:
            self.c.wait_for(lambda: self.n != token, timeout)
            return self.n


def test_the_status_comes_from_the_session_without_requests(monkeypatch):
    """While it works, an order's status is looked up in what the stream pushed (state()); the
    fill it tells is then read once, directly, for its price."""
    b = FakeBroker([(0,)], [("11.94", "11.96")])
    patch(monkeypatch, b)
    reads, held = [], {}
    monkeypatch.setattr(orders, "get", lambda oid: reads.append(oid) or b.get(oid))
    a = orders.AutoMid("auto-1", "F", "buy", 1, "Day", 0, lambda: None, books=Pushed("11.94", "11.96"), state=held.get)
    monkeypatch.setattr(orders, "place", lambda body: {"order": {**b.place(body)["order"], "status": "Routed"}})
    t = threading.Thread(target=a.run)
    t.start()
    time.sleep(0.4)
    assert b.placed and reads == [] and a.status == "Live"
    held[100] = {"id": 100, "status": "Filled", "legs": []}  # pushed
    t.join(2)
    assert (a.status, a.summary()["fill_price"], reads) == ("Filled", "11.95", [100])


def test_a_quote_that_comes_while_the_order_is_placed_is_checked(monkeypatch):
    b = FakeBroker([(None,), (0,)], [("11.94", "11.96")])
    patch(monkeypatch, b)
    books = Pushed("11.94", "11.96")

    def place(body):
        if not b.placed:
            books.push("11.97", "11.99")  # outbid before place() answers; nothing new after it
        return b.place(body)
    monkeypatch.setattr(orders, "place", place)
    a = orders.AutoMid("auto-1", "F", "buy", 1, "Day", 0, lambda: None, books=books)
    t = threading.Thread(target=a.run, daemon=True)
    t.start()
    t.join(3)
    assert prices(b) == ["11.95", "11.98"] and a.status == "Filled"


def test_its_order_cancelled_elsewhere_stops_the_run(monkeypatch):
    b = FakeBroker([(None, 1)], [("11.94", "11.96")])
    patch(monkeypatch, b)
    a = orders.AutoMid("auto-1", "F", "buy", 3, "Day", 0, lambda: None, books=Pushed("11.94", "11.96"))
    t = threading.Thread(target=a.run, daemon=True)
    t.start()
    while not b.placed:
        time.sleep(0.005)
    b.orders[100]["cancelled"] = True  # in tastytrade's own app, one share already bought
    t.join(3)
    assert not t.is_alive() and prices(b) == ["11.95"] and b.cancels == []
    assert (a.status, a.filled(), a.error) == ("Cancelled", 1, "order cancelled outside the app; stopped")
    assert not a.working()


def test_cancelled_elsewhere_just_as_it_is_outbid_stops_too(monkeypatch):
    b = FakeBroker([(None,)], [("11.94", "11.96"), ("11.97", "11.99")])
    patch(monkeypatch, b)

    def refused(oid):
        b.orders[oid]["cancelled"] = True  # (someone else's cancel got there first)
        raise ApiError(422, "already cancelled")
    monkeypatch.setattr(orders, "cancel", refused)
    a = run("buy", 1, b)
    assert prices(b) == ["11.95"] and a.status == "Cancelled" and "outside the app" in a.error


def test_a_cancel_whose_answer_was_lost_is_still_its_own(monkeypatch):
    b = FakeBroker([(None,), (1,)], [("11.94", "11.96"), ("11.97", "11.99")])
    patch(monkeypatch, b)

    def lost(oid):
        b.cancel(oid)
        raise OSError("timed out")
    monkeypatch.setattr(orders, "cancel", lost)
    a = run("buy", 1, b)
    assert prices(b) == ["11.95", "11.98"] and a.status == "Filled"


def test_a_new_quote_moves_the_order_at_once(monkeypatch):
    b = FakeBroker([(None,), (2,)], [("11.94", "11.96")])
    patch(monkeypatch, b)
    books = Pushed("11.94", "11.96")
    a = orders.AutoMid("auto-1", "F", "buy", 1, "Day", 0, lambda: None, books=books)
    t = threading.Thread(target=a.run)
    t.start()
    while not b.placed:
        time.sleep(0.005)
    books.push("11.95", "11.98")  # the ask moved: no move
    time.sleep(0.15)
    assert b.cancels == []
    books.push("11.97", "11.99")  # outbid: a move
    t0 = time.monotonic()
    while not b.cancels and time.monotonic() - t0 < 2:
        time.sleep(0.005)
    took = time.monotonic() - t0
    t.join(5)
    assert b.cancels == [100] and took < 0.2  # (at once)
    assert prices(b) == ["11.95", "11.98"]


def test_no_quote_is_waited_for(monkeypatch):
    """Quotes failing (no network): nothing is placed until one is there again."""
    b = FakeBroker([(0,)], [("11.94", "11.96")])
    patch(monkeypatch, b)
    monkeypatch.setattr(orders, "BAD_WAIT", 0.001)
    books, n = Pushed("11.94", "11.96"), []

    def book(inst):
        n.append(1)
        if len(n) < 3:
            raise OSError("no network")
        return books.q
    books.book = book
    a = orders.AutoMid("auto-1", "F", "buy", 1, "Day", 0, lambda: None, books=books)
    a.run()
    assert a.status == "Filled" and len(n) == 3 and prices(b) == ["11.95"]
