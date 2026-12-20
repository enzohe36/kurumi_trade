"""Conditional orders held by the server (conditions.py): what is fixed when one is submitted, when it is checked, what a trigger does, and that nothing fails unseen."""
import threading
import time
from decimal import Decimal as D

import pytest

from kurumi_trade import conditions, orders
from kurumi_trade.api import ApiError
from kurumi_trade.conditions import Conditions
from test_session import make

NOW = {"session": "regular"}


def wait(cond, s=3.0):
    end = time.time() + s
    while time.time() < end:
        if (v := cond()):
            return v
        time.sleep(0.01)
    return cond()


class Desk:
    """A session whose tastytrade is this object: last prices, the position, the working orders, what was placed and cancelled."""

    def __init__(self, s, monkeypatch):
        self.s, self.c = s, s.conds
        self.last, self.pos, self.live, self.placed, self.cancelled = {"F": "11.00", "AAPL": "310"}, {}, [], [], []
        self.reject = None
        self.c.started = True  # (watched by step(), called here)
        s.books.rest.started = True  # (no quote reads: quote() puts them there)
        monkeypatch.setattr(orders, "position", lambda inst: (D(self.pos.get(inst.symbol, 0)), None))
        monkeypatch.setattr(orders, "last_price", lambda sym, kind: self.last.get(sym) and D(self.last[sym]))
        monkeypatch.setattr(orders, "load_hours", lambda: None)
        monkeypatch.setattr(orders, "session_at", lambda inst, allowed=None, t=None: NOW["session"])
        monkeypatch.setattr(orders, "typed", lambda kind, sym: orders.Instrument(kind, sym))
        monkeypatch.setattr(orders, "live", lambda: list(self.live))
        monkeypatch.setattr(orders, "place", self.place)
        monkeypatch.setattr(orders, "cancel", self.cancel)
        monkeypatch.setattr(orders, "get", lambda oid: next(o for o in self.live if o["id"] == oid))
        s.account.message = lambda: {"ok": True}
        s.feed.store.answer([], time.time())  # (the orders list was read)
        NOW["session"] = "regular"

    def place(self, body):
        if self.reject:
            raise self.reject
        self.placed.append(body)
        return {"order": {"id": 100 + len(self.placed), "status": "Routed", "legs": [{**body["legs"][0], "fills": []}],
                          "order-type": body["order-type"], "time-in-force": body["time-in-force"],
                          "price": body.get("price"), "external-identifier": body["external-identifier"]}}

    def cancel(self, oid):
        self.cancelled.append(oid)
        for o in self.live:
            if o["id"] == oid and not o.get("stuck"):
                o["status"] = "Cancelled"
        return {}

    def order(self, **kw):
        return self.s.handle(None, {"op": "order", "symbol": "F", "side": "buy", "quantity": 1, "type": "Market", "tif": "Day",
                                    "if_symbol": "AAPL", **kw})

    def quote(self, sym, last, ago=0.0):
        snap = self.s.books.rest
        self.last[sym] = last
        with snap.cond:
            snap.items[sym], snap.sent[sym] = {"symbol": sym, "last": last}, time.time() - ago

    def holds(self, sym, qty):
        """The account's positions, as the stream and the REST read both have them."""
        self.pos[sym] = qty
        self.s.account.positions.answer([{"symbol": k, "instrument-type": "Equity", "quantity": str(abs(v)),
                                          "quantity-direction": "Short" if v < 0 else "Long", "average-open-price": "11"}
                                         for k, v in self.pos.items() if v], time.time())

    def step(self):
        self.c.step()
        assert wait(lambda: not self.c.busy and not self.c.checking)

    def rows(self):
        return {o["order_id"]: o for o in self.s.feed.list()}

    def notes(self):
        return list(self.c.notes.values())


@pytest.fixture
def desk(tmp_path, monkeypatch, lookups):
    s, _ = make(tmp_path, monkeypatch)
    return Desk(s, monkeypatch)


def test_a_conditional_order_is_held_with_what_it_was_submitted_with(desk):
    desk.holds("F", 10)
    r = desk.order(side="sell", quantity=10, if_cmp="lte", if_price="300", tif="GTC")
    assert r["ok"] and [o["order_id"] for o in r["conditional"]] == ["if-1"] and not desk.placed
    rec = desk.c.items["if-1"]
    assert {k: rec[k] for k in ("symbol", "itype", "side", "quantity", "closing", "type", "price", "life", "session", "expires", "status")} == \
        {"symbol": "F", "itype": "Equity", "side": "sell", "quantity": 10, "closing": True, "type": "Market", "price": None,
         "life": "gtc", "session": None, "expires": None, "status": "waiting"}
    row = desk.rows()["if-1"]  # in the orders list, as tastytrade's own held orders: cond, with an x
    assert (row["status"], row["cancellable"], row["action"], row["tif"]) == ("Contingent", True, "Sell to Close", "GTC")
    assert orders.condition_text(row["condition"]) == "if AAPL ≤ 300"
    assert desk.s.books.rest.lists[desk.c] == [("equity", "AAPL")]  # its last price is read with the other quotes
    assert desk.s.wants("account")  # (a closing one: the position is watched)


def test_what_is_refused_when_submitted(desk):
    for kw, why in (({"if_cmp": "lte", "if_price": "400"}, "already met"),
                    ({"if_cmp": "lte", "if_price": ""}, "condition price: none entered"),
                    ({"if_cmp": "lte", "if_price": "300", "type": "Stop", "stop": "10"}, "stp: no condition"),
                    ({"if_cmp": "lte", "if_price": "300", "type": "Stop Limit", "stop": "10", "price": "10"}, "stl: no condition"),
                    ({"if_cmp": "lte", "if_price": "300", "type": "Limit"}, "price: none entered"),  # no dim mid for a later moment
                    ({"if_cmp": "lte", "if_price": "300", "after": "23:59"}, "after: past this day order's end"),  # it would end before it began
                    ({"after": "00:00"}, "passed"),
                    ({"if_cmp": "lte", "if_price": "300", "side": "sell", "quantity": 5, "symbol": "F"}, None),  # (opens a short: taken)
                    ({"if_cmp": "lte", "if_price": "300", "session": "overnight"}, "mkt goes in regular hours only"),
                    ({"if_cmp": "lte", "if_price": "300", "tif": "IOC"}, "tif"),
                    ({"if_gte": "320", "if_lte": "400"}, "already met"),  # two: one bad, neither taken
                    ({"if_symbol": "", "if_price": "300"}, "no if symbol"),
                    ({"if_cmp": "lte", "if_price": "300", "if_action": "cancel"}, "if_action"),
                    ({"type": "Bracket", "if_gte": "320", "if_lte": "300"}, "bracket: no longer supported")):
        n = len(desk.c.items)
        r = desk.order(**kw)
        if why is None:
            assert r["ok"] and len(desk.c.items) == n + 1
        else:
            assert not r["ok"] and why in r["error"] and len(desk.c.items) == n, (kw, r)
    desk.c.started = False  # a session nobody watches takes none
    r = desk.order(if_cmp="lte", if_price="300")
    assert not r["ok"] and "aren't watched" in r["error"] and not desk.placed


def test_both_prices_make_two_orders_alike_but_for_the_condition(desk):
    desk.holds("F", 10)
    r = desk.order(side="sell", quantity=10, if_symbol="F", if_gte="13", if_lte="10")
    assert [orders.condition_text(o["condition"]) for o in r["conditional"]] == ["if F ≥ 13", "if F ≤ 10"]
    a, b = (desk.c.items[k] for k in ("if-1", "if-2"))
    assert {k: v for k, v in a.items() if k not in ("id", "cond", "time")} == {k: v for k, v in b.items() if k not in ("id", "cond", "time")}


def test_it_is_sent_when_its_condition_is_met_on_a_fresh_price(desk):
    desk.order(type="Limit", price="11.50", if_cmp="lte", if_price="300")
    desk.quote("AAPL", "300.01")
    desk.step()
    assert not desk.placed
    desk.quote("AAPL", "299", ago=3)  # read too long ago to judge by (the board's quotes line says so)
    desk.step()
    assert not desk.placed
    desk.quote("AAPL", "300")
    desk.step()
    body, = desk.placed
    assert (body["order-type"], body["price"], body["time-in-force"], body["legs"][0]["action"]) == ("Limit", "11.50", "Day", "Buy to Open")
    rec = desk.c.items["if-1"]
    assert (rec["status"], rec["state"], rec["order"], rec["tag"]) == ("done", "Triggered", 101, body["external-identifier"])
    rows = desk.rows()
    assert "if-1" not in rows and rows[101]["origin"] == "if-1"  # the order it placed takes its place
    desk.step()
    assert len(desk.placed) == 1 and not desk.notes()  # once; nothing to tell
    assert desk.c not in desk.s.books.rest.lists  # (its quote is no longer needed)


def test_a_send_time_alone_is_held_and_sent_when_it_comes(desk):
    from datetime import datetime
    from kurumi_trade.market import NY
    for kind in ("Auto Mid", "Market"):
        assert desk.order(type=kind, if_symbol=None, after="12/31 23:59:30", tif="GTC")["ok"]
    r = desk.order(type="Limit", price="11.50", if_symbol=None, after="12/31 23:59:30", tif="GTC")
    row, = r["conditional"]
    rec = desk.c.items[row["order_id"]]
    at = rec["after"]
    assert datetime.fromtimestamp(at, NY).strftime("%m/%d %H:%M:%S") == "12/31 23:59:30" and rec["cond"] is None
    assert (row["status"], row["condition"], orders.time_text(row["after"])) == ("Contingent", None, "12/31/2026 23:59:30")
    assert Conditions.what(rec) == "buy 1 F lmt after 12/31/2026 23:59:30" and desk.c not in desk.s.books.rest.lists  # (no quote needed)
    for i in ("if-1", "if-2"):
        desk.s.cancel(i)
    desk.c.step(now=at - 1)
    assert wait(lambda: not desk.c.busy) and not desk.placed
    NOW["session"] = None  # its time has come while the session is closed: sent when that opens
    desk.c.step(now=at + 1)
    assert wait(lambda: not desk.c.busy) and not desk.placed
    NOW["session"] = "regular"
    desk.c.step(now=at + 60)
    assert wait(lambda: not desk.c.busy)
    body, = desk.placed
    assert (body["order-type"], body["price"], body["time-in-force"]) == ("Limit", "11.50", "GTC") and "rules" not in body


def test_a_condition_with_a_send_time_is_watched_from_then_on(desk):
    r = desk.order(if_cmp="lte", if_price="400", after="12/31 23:59", tif="GTC")  # met already: fine, it isn't looked at before
    assert r["ok"]
    at = desk.c.items["if-1"]["after"]
    desk.quote("AAPL", "299")
    desk.c.step(now=at - 1)
    assert wait(lambda: not desk.c.busy) and not desk.placed
    desk.c.step(now=at)
    assert wait(lambda: not desk.c.busy) and len(desk.placed) == 1


def test_a_halted_or_missing_last_price_triggers_nothing(desk):
    desk.order(if_cmp="lte", if_price="300")
    snap = desk.s.books.rest
    with snap.cond:
        snap.items["AAPL"], snap.sent["AAPL"] = None, time.time()  # tastytrade has no quote for it
    desk.step()
    assert not desk.placed and desk.c.problems() == {"cond:if-1": "if-1: no last price for AAPL"}
    desk.quote("AAPL", "310")  # an unchanged last price (quiet, halted) is a current answer: nothing to do
    desk.step()
    assert not desk.placed and not desk.c.problems()


def test_it_is_checked_only_while_the_order_could_be_sent(desk):
    desk.order(if_cmp="lte", if_price="300")  # mkt: regular hours only
    desk.order(type="Limit", price="11", if_cmp="lte", if_price="300", session="extended")
    desk.order(type="Limit", price="11", if_cmp="lte", if_price="300", session="regular")
    desk.quote("AAPL", "299")
    NOW["session"] = None  # closed
    desk.step()
    assert not desk.placed
    NOW["session"] = "extended"
    desk.step()
    assert [b["time-in-force"] for b in desk.placed] == ["Ext"]  # only the one that can go now
    NOW["session"] = "regular"  # met at the open: sent then, one at a time
    desk.step()
    desk.step()
    assert sorted((b["order-type"], b["time-in-force"]) for b in desk.placed[1:]) == [("Limit", "Day"), ("Market", "Day")]


def test_none_picked_it_goes_in_the_session_open_when_it_triggers(desk):
    desk.order(type="Limit", price="11", if_cmp="lte", if_price="300", tif="GTC")
    desk.quote("AAPL", "299")
    NOW["session"] = "overnight"
    desk.step()
    assert desk.placed[0]["time-in-force"] == "GTC Ext Overnight"


def test_a_closing_order_cancels_what_is_working_on_its_side_first(desk):
    desk.holds("F", 10)
    desk.order(side="sell", quantity=10, if_symbol="F", if_cmp="lte", if_price="10")
    leg = {"symbol": "F", "action": "Sell to Close", "quantity": 10, "instrument-type": "Equity"}
    desk.live += [{"id": 7, "status": "Live", "legs": [leg]},  # a take profit resting (by hand or an earlier trigger)
                  {"id": 8, "status": "Live", "legs": [{**leg, "action": "Buy to Open"}]},  # the other side: left alone
                  {"id": 9, "status": "Filled", "legs": [leg]}]
    desk.quote("F", "10")
    desk.step()
    assert desk.cancelled == [7] and desk.placed[0]["legs"][0]["action"] == "Sell to Close"
    assert desk.notes() == ["if-1 sell 10 F mkt if F ≤ 10: cancelled #7 to send its order"]


def test_a_cancel_that_is_not_confirmed_sends_nothing_and_is_tried_again(desk, monkeypatch):
    monkeypatch.setattr(conditions, "LATE", 0.05)
    monkeypatch.setattr(conditions, "PACE", 0.0)
    desk.holds("F", 10)
    desk.order(side="sell", quantity=10, if_symbol="F", if_cmp="lte", if_price="10")
    desk.live.append({"id": 7, "status": "Live", "stuck": True,
                      "legs": [{"symbol": "F", "action": "Sell to Close", "quantity": 10, "instrument-type": "Equity"}]})
    desk.quote("F", "10")
    desk.step()
    assert not desk.placed and desk.c.items["if-1"]["status"] == "waiting"
    assert desk.c.problems() == {"cond:if-1": "if-1: triggered, not sent: #7 still live after its cancel"}
    desk.live[0]["stuck"] = False
    desk.quote("F", "10")
    desk.step()
    assert len(desk.placed) == 1 and "cond:if-1" not in desk.c.problems()


def test_the_first_to_trigger_closes_and_the_other_never_shorts(desk):
    desk.holds("F", 10)
    desk.order(side="sell", quantity=10, if_symbol="F", if_gte="13", if_lte="10")
    desk.quote("F", "10")
    desk.step()
    assert len(desk.placed) == 1 and desk.c.items["if-1"]["status"] == "waiting"
    desk.holds("F", 0)  # it filled: the position is gone
    desk.step()
    rec = desk.c.items["if-1"]
    assert (rec["status"], rec["state"], rec["error"]) == ("done", "Cancelled", "position is 0: nothing left for it to close")
    assert desk.rows()["if-1"]["status"] == "Cancelled" and not desk.rows()["if-1"]["cancellable"]
    assert desk.notes() == ["if-1 sell 10 F mkt if F ≥ 13: cancelled: position is 0: nothing left for it to close"]
    desk.quote("F", "13")
    desk.step()
    assert len(desk.placed) == 1  # never sent


def test_two_met_at_once_go_one_at_a_time(desk):
    desk.holds("F", 10)
    desk.order(side="sell", quantity=10, if_symbol="F", if_cmp="lte", if_price="10")
    desk.order(side="sell", quantity=10, if_symbol="F", if_cmp="lte", if_price="10.5")
    gate = threading.Event()
    real = desk.place

    def slow(body):
        gate.wait(2)
        desk.pos["F"] = 0  # (filled as it lands)
        return real(body)
    orders.place = slow
    desk.quote("F", "9")
    desk.c.step()
    desk.c.step()  # the second waits while the first is being sent
    assert len(desk.c.busy) == 1 and sum(r["status"] == "waiting" for r in desk.c.items.values()) == 1
    gate.set()
    assert wait(lambda: not desk.c.busy)
    desk.step()  # its turn: the position it would close is gone
    assert len(desk.placed) == 1
    assert sorted(r["state"] for r in desk.c.items.values()) == ["Cancelled", "Triggered"]


def test_a_manual_sale_cancels_the_closing_orders_but_a_failed_read_cancels_nothing(desk, monkeypatch):
    desk.holds("F", 10)
    desk.order(side="sell", quantity=10, if_symbol="F", if_cmp="lte", if_price="10")
    desk.order(side="buy", quantity=5, if_symbol="F", if_cmp="lte", if_price="10")  # an opening one: not the position's business
    desk.holds("F", 4)

    def down(inst):
        raise OSError("no answer")
    monkeypatch.setattr(orders, "position", down)
    desk.step()
    assert desk.c.items["if-1"]["status"] == "waiting" and not desk.notes()
    monkeypatch.setattr(orders, "position", lambda inst: (D(4), None))
    desk.step()
    assert desk.c.items["if-1"]["state"] == "Cancelled" and desk.c.items["if-2"]["status"] == "waiting"
    assert desk.notes() == ["if-1 sell 10 F mkt if F ≤ 10: cancelled: position is 4: less than it closes"]


def test_a_rejection_ends_it_with_a_line_on_the_board_until_dismissed(desk):
    desk.order(if_cmp="lte", if_price="300")
    desk.reject = ApiError(422, "x", '{"error": {"errors": [{"message": "not enough buying power"}]}}')
    desk.quote("AAPL", "299")
    desk.step()
    rec = desk.c.items["if-1"]
    assert (rec["state"], rec["error"]) == ("Rejected", "not enough buying power") and desk.rows()["if-1"]["status"] == "Rejected"
    lines = desk.s.problems()
    assert len(lines) == 1 and lines[0].endswith("if-1 buy 1 F mkt if AAPL ≤ 300: rejected: not enough buying power")
    key, = desk.c.notes
    desk.s.dismiss(key)
    assert not desk.s.problems()
    desk.step()
    assert not desk.placed  # not tried again


def test_auto_mid_can_have_a_condition(desk, monkeypatch, tmp_path):
    desk.holds("F", 10)
    started = []
    monkeypatch.setattr(desk.s, "start_auto", lambda inst, msg, held, closing=None: started.append((inst.symbol, msg, held, closing)) or
                        {"ok": True, "auto": {"order_id": "auto-1"}})
    assert desk.order(type="Auto Mid", side="sell", quantity=10, if_cmp="lte", if_price="300")["ok"]
    desk.quote("AAPL", "299")
    NOW["session"] = "extended"
    desk.step()
    assert started == [("F", {"side": "sell", "quantity": 10, "tif": "Ext"}, D(10), True)]
    assert desk.c.items["if-1"]["order"] == "auto-1"
    # a restart says so only if the run was still going (it isn't taken up again)
    path = desk.c.path = tmp_path / "conditions.json"
    desk.c.save()
    assert list(Conditions(desk.s, path).notes.values()) == ["if-1 sell 10 F mid if AAPL ≤ 300: its auto mid run ended with the server: check orders"]

    class Run:
        def working(self):
            return False
    desk.s.auto["auto-1"] = Run()
    desk.c.items["if-1"].pop("ran", None)
    desk.step()
    assert desk.c.items["if-1"]["ran"] and not Conditions(desk.s, path).notes


def test_x_cancels_it_and_a_day_order_ends_with_its_day(desk):
    desk.order(if_cmp="lte", if_price="300")
    desk.order(if_cmp="lte", if_price="300")
    assert desk.s.handle(None, {"op": "cancel", "order_id": "if-1"}) == {"ok": True}
    assert desk.rows()["if-1"]["status"] == "Cancelled"
    assert not desk.s.handle(None, {"op": "cancel", "order_id": "if-1"})["ok"]
    assert desk.c.items["if-2"]["expires"] > time.time()
    desk.c.items["if-2"]["expires"] = time.time() - 1
    desk.quote("AAPL", "299")
    desk.step()
    assert desk.rows()["if-2"]["status"] == "Expired" and not desk.placed and not desk.notes()


def test_a_days_end(monkeypatch):
    from datetime import datetime
    from kurumi_trade.market import NY
    at = lambda *a: datetime(*a, tzinfo=NY).timestamp()
    fut, stock = orders.Instrument("Future", "/ESZ6"), orders.Instrument("Equity", "F")
    assert conditions.expiry(fut, at(2026, 12, 18, 10, 0)) == at(2026, 12, 18, 17, 0)   # Friday
    assert conditions.expiry(fut, at(2026, 12, 18, 18, 30)) == at(2026, 12, 21, 17, 0)  # Friday evening: Monday's
    monkeypatch.setattr(orders, "_equity_windows", lambda: [])
    assert conditions.expiry(stock, at(2026, 12, 19, 12, 0)) == at(2026, 12, 21, 20, 0)  # no times: the next weekday 20:00
    wins = [("overnight", at(2026, 12, 20, 20, 0), at(2026, 12, 21, 4, 0)), ("extended", at(2026, 12, 21, 7, 0), at(2026, 12, 21, 9, 30)),
            ("regular", at(2026, 12, 21, 9, 30), at(2026, 12, 21, 16, 0)), ("extended", at(2026, 12, 21, 16, 0), at(2026, 12, 21, 20, 0))]
    monkeypatch.setattr(orders, "_equity_windows", lambda: wins)
    for now in (at(2026, 12, 20, 21, 0), at(2026, 12, 21, 8, 0), at(2026, 12, 21, 12, 0)):  # overnight, pre-market, regular
        assert conditions.expiry(stock, now) == at(2026, 12, 21, 20, 0)


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")  # (the stop is played by an exit in the sending thread)
def test_they_are_kept_and_never_sent_twice(desk, tmp_path):
    path = tmp_path / "conditions.json"
    desk.c.path = path
    desk.order(if_cmp="lte", if_price="300")
    desk.order(if_cmp="gte", if_price="320")
    again = Conditions(desk.s, path)  # a restart
    assert [r["status"] for r in again.items.values()] == ["waiting", "waiting"] and again.next == 3 and not again.notes
    # the server stops while one is being sent: marked fired before the send, so the next start doesn't send it
    def stop(body, what):
        raise SystemExit
    desk.s.place = stop
    desk.quote("AAPL", "299")
    desk.c.step()
    assert wait(lambda: not desk.c.busy)
    assert desk.c.items["if-1"]["status"] == "fired"
    after = Conditions(desk.s, path)
    assert after.items["if-1"]["status"] == "done" and after.items["if-2"]["status"] == "waiting"
    assert list(after.notes.values()) == ["if-1 buy 1 F mkt if AAPL ≤ 300: triggered as the server stopped; whether its order was sent isn't known: check orders"]
    # a stretch nobody watched is said
    import os
    old = time.time() - 600
    os.utime(desk.c.beat_file(), (old, old)) if desk.c.beat_file().exists() else desk.c.beat_file().touch()
    os.utime(desk.c.beat_file(), (old, old))
    late = Conditions(desk.s, path)
    assert "conditional orders weren't watched for 10 min: the server wasn't running" in late.notes.values()
