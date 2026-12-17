import threading
import time
from decimal import Decimal as D

import pytest

from kurumi_trade import orders, quotes
from kurumi_trade.api import ApiError

SPY, F = orders.Instrument("Equity", "SPY"), orders.Instrument("Equity", "F")


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + f".{round(t % 1 * 1000):03d}Z"


class Market:
    """by-type answers, `at` the updated-at of every quote; calls: the pairs asked for."""

    def __init__(self):
        self.at, self.calls, self.missing = 1000.0, [], set()

    def __call__(self, pairs):
        self.calls.append(list(pairs))
        return [{"symbol": s, "bid": "1", "ask": "2", "mark": "1.5", "x": 1, "updated-at": iso(self.at)}
                for _, s in pairs if s not in self.missing]


def snaps(monkeypatch, at=1000.4):
    """Snapshots whose loop the test runs (step), on the test's clock."""
    now = [at]
    monkeypatch.setattr(quotes.time, "time", lambda: now[0])
    m = Market()
    s = quotes.Snapshots(m)
    s.started = True
    return s, m, now


def test_the_read_is_timed_to_just_after_the_leads_slot(monkeypatch):
    s, m, now = snaps(monkeypatch)
    s.watch(SPY)
    s.step(*s.wanted(), timed=False)
    assert s.due == pytest.approx(1001.0)  # the next slot (+ margin 0)
    now[0] = m.at = 1001.0  # a change on schedule: the margin creeps down
    s.step(*s.wanted())
    assert s.margin == -quotes.MARGIN_DOWN and s.due == pytest.approx(1002.0 + s.margin)
    kept = s.margin
    now[0] = 1002.0  # unchanged: read once more soon (early, or no change?)
    s.step(*s.wanted())
    assert s.due == pytest.approx(1002.0 + quotes.REST_RETRY)
    now[0] += quotes.REST_RETRY
    m.at = 1002.0  # new on the retry: the first read was early -> margin up
    s.step(*s.wanted())
    assert s.margin == pytest.approx(kept + quotes.MARGIN_UP)


def test_a_quiet_quote_is_read_once_a_second(monkeypatch):
    s, m, now = snaps(monkeypatch)
    s.watch(F)
    s.step(*s.wanted(), timed=False)
    for _ in range(6):
        now[0] = s.due
        s.step(*s.wanted())
    assert len(m.calls) == 8 - 1 and s.margin == 0.0  # one retry, then once per slot
    assert 1004.9 < now[0] < 1006.1


def test_one_request_serves_every_window(monkeypatch):
    s, m, now = snaps(monkeypatch)
    s.want("watchlist", {"equity": ["AAPL", "F"], "future": ["/ESZ6"]})
    s.want("portfolio", {"equity": ["F"]})
    s.watch(SPY)
    s.step(*s.wanted())
    assert m.calls == [[("equity", "SPY"), ("equity", "AAPL"), ("equity", "F"), ("future", "/ESZ6")]]
    assert s.shown("portfolio") == {"F": {"bid": "1", "ask": "2", "mark": "1.5"}}
    s.drop("watchlist")
    s.unwatch(SPY)
    assert s.wanted() == ([("equity", "F")], None)


def test_auto_mids_symbol_leads_else_the_one_asked_for_last(monkeypatch):
    s, _, _ = snaps(monkeypatch)
    s.watch(SPY)
    s.watch(F)
    assert s.wanted()[1] == "F"
    s.watch(SPY, first=True)
    s.watch(F)
    assert s.wanted()[1] == "SPY"


def test_over_a_hundred_symbols_go_in_several_requests(monkeypatch):
    s, m, _ = snaps(monkeypatch)
    syms = [f"S{i}" for i in range(250)]
    s.want("options", {"equity-option": syms})
    s.watch(SPY)
    s.step(*s.wanted())
    for _ in range(200):
        if not s.rest_busy:
            break
        threading.Event().wait(0.01)
    assert sorted(map(len, m.calls)) == [51, 100, 100]
    assert ("equity", "SPY") in m.calls[0] or any(p[0] == ("equity", "SPY") for p in m.calls)
    assert set(s.shown("options")) == set(syms)


def test_old_quotes_are_never_given_as_new(monkeypatch):
    s, m, now = snaps(monkeypatch)
    s.want("w", {"equity": ["F", "BAD"]})
    m.missing.add("BAD")
    s.step(*s.wanted())
    assert s.shown("w")["BAD"] is None and s.shown("w")["F"]
    now[0] += quotes.LATE + 0.1
    assert s.shown("w") is None
    monkeypatch.setattr(quotes, "LATE", -1.0)
    with pytest.raises(OSError):
        s.get(F)
    monkeypatch.undo()
    s, m, now = snaps(monkeypatch)
    s.want("w", {"equity": ["F", "NEW"]})
    s.step([("equity", "F")], None)
    assert s.shown("w") is None  # (NEW isn't read yet)


def test_failed_reads_wait_longer_and_longer(monkeypatch):
    s, m, now = snaps(monkeypatch)
    s.watch(F)
    waits = []

    def refuse(pairs):
        raise ApiError(429, "too many")
    s.fetch = refuse
    for _ in range(8):
        s.step(*s.wanted())
        waits.append(s.wait_for.left())
        now[0] = s.wait_for.until
    assert all(0.7 * w <= got <= 1.3 * w for w, got in zip([1, 2, 4, 8, 16, 32, 60, 60], waits)) and s.error
    s.fetch = m
    s.step(*s.wanted())
    assert s.error is None and s.wait_for.left() == 0 and s.due - now[0] <= 2 * quotes.REST_EVERY


def test_a_stuck_read_doesnt_hold_up_the_next_and_its_late_answer_changes_nothing():
    m, gate, n = Market(), threading.Event(), []
    m.at = time.time()

    def fetch(pairs):
        n.append(time.time())
        if len(n) == 2:
            gate.wait(5)
            return [{"symbol": "F", "bid": "9", "ask": "10", "updated-at": iso(m.at)}]
        m.at += 1
        return m(pairs)
    s = quotes.Snapshots(fetch)
    s.watch(F)
    end = time.time() + 6
    while len(n) < 4 and time.time() < end:
        time.sleep(0.02)
    assert len(n) >= 4 and n[2] - n[1] < 1.5
    gate.set()
    time.sleep(0.1)
    assert tuple(s.get(F))[:2] == (D(1), D(2))  # the newest answer stands
    s.unwatch(F)


def test_quotes_are_a_problem_only_once_late(monkeypatch):
    s, m, now = snaps(monkeypatch)
    s.watch(F)
    assert s.late() is None  # (just asked for)
    now[0] += 1
    assert s.late() is None
    now[0] += 1.5
    assert "no answer" in s.late()
    s.step(*s.wanted())
    assert s.late() is None


def test_books_wait_for_the_next_rest_quote():
    m = Market()
    m.at = time.time()
    s = quotes.Snapshots(m)
    b = quotes.Books(s)
    b.watch(F)
    assert b.book(F) == (D(1), D(2), None, None)
    token = b.token(F)
    threading.Timer(0.3, lambda: setattr(m, "at", m.at + 1)).start()
    t0 = time.monotonic()
    while b.wait_new(F, token, 0.1) == token and time.monotonic() - t0 < 5:
        pass
    assert b.token(F) != token and time.monotonic() - t0 < 2.5
    b.unwatch(F)


def test_option_symbols_are_encoded(monkeypatch):
    asked = []
    monkeypatch.setattr(orders, "access_token", lambda: "t")
    monkeypatch.setattr(orders, "request", lambda m, path, tok: asked.append(path) or {"data": {"items": []}})
    orders.market_data([("equity-option", "XSP   261208C00733000"), ("future", "/ESZ6"), ("equity", "F"), ("equity", "A")])
    assert asked == ["/market-data/by-type?equity-option=XSP%20%20%20261208C00733000&future=/ESZ6&equity=F,A"]
