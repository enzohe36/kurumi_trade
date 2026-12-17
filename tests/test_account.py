"""The account kept in the session: pushes against REST answers, the fallback without the stream."""
import time

import pytest

from kurumi_trade import account, orders
from kurumi_trade.orders import Store


def order(oid, status, at, filled=0, **k):
    return {"id": oid, "status": status, "updated-at": at, "received-at": "2026-12-17T15:00:00Z", "order-type": "Limit",
            "time-in-force": "Day", "price": "11.5", "legs": [{"symbol": "F", "action": "Buy to Open", "quantity": 1,
            "instrument-type": "Equity", "fills": [{"fill-price": "11.5", "quantity": 1}] if filled else []}], **k}


def pos(sym, q, at="2026-12-17T15:00:00Z"):
    return {"symbol": sym, "instrument-type": "Equity", "quantity": q, "quantity-direction": "Long" if q else "Zero",
            "average-open-price": "11.5", "updated-at": at}


def test_a_late_rest_answer_doesnt_undo_a_push():
    s = Store(lambda o: o["id"])
    s.answer([order(1, "Live", 1000)], time.time())
    t0 = time.time()  # a read is asked for; the fill is pushed before its answer comes
    s.push(order(1, "Filled", 2000, 1))
    s.push(order(2, "Live", 2000))
    assert s.answer([order(1, "Live", 1000)], t0) == []
    assert s.get(1)["status"] == "Filled" and s.get(2)
    assert s.answer([order(1, "Filled", 2000, 1)], time.time())[0][0] == 2  # gone by a later answer


def test_an_older_push_changes_nothing_and_a_newer_answer_wins():
    s = Store(lambda o: o["id"])
    s.answer([order(1, "Filled", 2000, 1)], 0.0)
    assert not s.push(order(1, "Live", 1000)) and s.get(1)["status"] == "Filled"
    t0 = time.time()
    s.push(order(1, "Filled", 2000, 1))
    s.answer([order(1, "Filled", 3000, 1)], t0)
    assert s.get(1)["updated-at"] == 3000


def test_a_closed_position_stays_closed():
    s = Store(lambda p: p["symbol"])
    s.answer([pos("F", 1)], time.time())
    t0 = time.time()
    assert s.push(pos("F", 0, "2026-12-17T15:00:05Z"), gone=True)
    s.answer([pos("F", 1)], t0)  # read before the close
    assert s.list() == []
    assert not s.push(pos("F", 1)) and s.list() == []  # an older push after it
    assert s.push(pos("F", 2, "2026-12-17T15:00:09Z")) and len(s.list()) == 1  # bought again


def make(want=("orders", "account")):
    sent = []
    feed = orders.OrderFeed(lambda items: None, fetch=lambda: [])
    a = account.Account(feed, lambda n: n in want, lambda: sent.append(a.message()), lambda: None)
    return a, feed, sent


def test_without_the_stream_everything_pushed_is_read_every_second():
    a, feed, _ = make()
    for n in ("orders", "positions", "balances"):
        assert a.jobs[n].every() == account.PACE
    assert a.jobs["watchlists"].every() == account.CHECK
    a.stream.up = True
    assert all(j.every() == account.CHECK for j in a.jobs.values())


def test_coming_back_reads_everything_again():
    a, _, _ = make()
    a.came_up()
    assert all(a.jobs[n].asked for n in ("orders", "positions", "balances"))


def test_a_pushed_order_is_known_at_once_and_keeps_its_bracket():
    a, feed, _ = make()
    feed.store.answer([order(1, "Live", 1000, **{"complex-order-id": 9})], 0.0)
    a.event("Order", order(1, "Filled", 2000, 1))
    assert feed.state(1)["status"] == "Filled" and feed.state(1)["complex-order-id"] == 9
    assert feed.pushes.is_set()
    feed.publish()
    assert feed.list()[0]["status"] == "Filled" and feed.list()[0]["complex_id"] == 9


def test_what_the_stream_missed_is_logged_without_amounts(tmp_path, monkeypatch):
    monkeypatch.setattr(account, "LATE", 0.05)
    monkeypatch.setattr(account, "MISS_LOG", tmp_path / "m.log")
    a, feed, _ = make()
    a.stream.up, a.since = True, time.time()
    api = [order(1, "Live", 1000), order(2, "Live", 1000)]
    feed.fetch = lambda: list(api)
    a.read_orders()  # the first read: nothing to compare with
    api[0] = order(1, "Filled", 2000, 1)  # never pushed
    api[1] = order(2, "Filled", 2000, 1)  # pushed just after the read
    a.read_orders()
    a.event("Order", api[1])
    time.sleep(0.2)
    text = (tmp_path / "m.log").read_text()
    assert text.count("\n") == 1 and "order 1: Live -> Filled" in text
    bal = {"currency": "USD", "cash-balance": "1234.5", "equity-buying-power": "1", "derivative-buying-power": "1",
           "net-liquidating-value": "10"}
    monkeypatch.setattr(account, "access_token", lambda: "t")
    monkeypatch.setattr(orders, "account", lambda: "SECRET")
    monkeypatch.setattr(account, "request", lambda *x: {"data": {"items": [{"currency": "CAD"}, bal]}})
    a.read_balances()
    bal = {**bal, "net-liquidating-value": "11"}  # (known not to be pushed)
    a.read_balances()
    bal = {**bal, "cash-balance": "999.5"}
    a.read_balances()
    time.sleep(0.2)
    text = (tmp_path / "m.log").read_text()
    assert text.count("balances") == 1 and "999" not in text and "SECRET" not in text


def test_a_change_while_the_stream_was_down_isnt_a_miss(tmp_path, monkeypatch):
    monkeypatch.setattr(account, "LATE", 0.02)
    monkeypatch.setattr(account, "MISS_LOG", tmp_path / "m.log")
    a, feed, _ = make()
    feed.fetch = lambda: [order(1, "Live", 1000)]
    a.read_orders()
    feed.fetch = lambda: [order(1, "Filled", 2000, 1)]
    a.stream.up = True
    a.came_up()
    a.read_orders()
    time.sleep(0.1)
    assert not (tmp_path / "m.log").exists()


def test_a_failed_read_is_tried_again_soon_and_reported():
    ok, n = [False], []

    def work():
        n.append(1)
        if not ok[0]:
            raise OSError("down")
    j = account.Job(work, lambda: True, lambda: 60.0)
    j.step()
    assert "down" in j.error and 0.5 < j.wait.left() <= 1.5
    assert j.step() > 0 and len(n) == 1  # not before
    j.wait.until, ok[0] = 0.0, True  # then at once, not 60 s later
    j.step()
    assert j.error is None and len(n) == 2


def test_nothing_is_read_unless_wanted():
    a, _, _ = make(want=())
    for j in a.jobs.values():
        j.work = lambda: pytest.fail("read")
        j.soon()
        j.step()


def test_what_is_held_is_old_once_a_read_is_late():
    a, _, _ = make()
    a.positions.answer([], 1.0)
    for n in ("orders", "positions", "balances"):
        a.jobs[n].ok_at = time.time()
        a.jobs[n].error = "down"
    assert a.message()["ok"] and a.orders_ok() and not a.problems()  # (one failed read: not late yet)
    for n in ("orders", "positions"):
        a.jobs[n].ok_at -= account.LATE + 0.1
    assert not a.message()["ok"] and not a.orders_ok()
    assert a.problems() == {"orders": "orders: down", "positions": "positions: down"}
    a.stream.up = True  # pushed: current again
    assert a.message()["ok"] and a.orders_ok()


def test_a_silent_stream_counts_as_down():
    import asyncio

    class Socket:
        def __init__(self): self.pings = []
        async def ping(self):
            self.pings.append(asyncio.get_running_loop().create_future())
            return self.pings[-1]

    async def go():
        ws = Socket()
        p = account.Pulse(ws)
        await p.check()
        assert len(ws.pings) == 1
        p.seen -= 1.5
        ws.pings[0].set_result(0.05)  # answered: alive, and pinged again once PACE is over
        await p.check()
        assert time.time() - p.seen < 0.5
        p.sent -= account.PACE
        await p.check()
        assert len(ws.pings) == 2
        p.seen -= account.LATE + 0.1
        with pytest.raises(ConnectionError):
            await p.check()
        await p.check(heard=True)  # (any message will do)
    asyncio.run(go())
