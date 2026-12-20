"""The chart panel (panels/chart.py, static/panels/chart.js): its series and fill bars, what it sends the page, and what the page draws from it."""
import queue
import re
import time
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from kurumi_trade import orders
from kurumi_trade.market import Calendar
from kurumi_trade.panels import chart

from test_market import HOL, ms

UP, DN, DIM = "#39ff88", "#ff5c57", "#4a4a4a"


def series(kind="equity"):
    return chart.Series("SPY", Calendar(kind, HOL), "1m")


# ---- the series ----
def test_fills_missing_minutes_inside_session():
    s = series()
    s.update(ms(2026, 12, 7, 9, 30), (1, 2, 0.5, 1.5, 10))
    s.update(ms(2026, 12, 7, 9, 33), (1.5, 2, 1, 1.8, 5))
    assert len(s.times) == 4
    assert s.bars[ms(2026, 12, 7, 9, 31)] == (1.5, 1.5, 1.5, 1.5, 0.0)
    assert s.filled == {ms(2026, 12, 7, 9, 31), ms(2026, 12, 7, 9, 32)}
    assert s.changed == set(s.times)  # (all of them new to the page)


def test_stocks_fill_through_the_weekend_and_futures_do_not():
    s = series()
    s.update(ms(2026, 12, 4, 19, 59), (1, 1, 1, 1, 1))   # Friday, last minute of the weekday session
    s.update(ms(2026, 12, 6, 20, 0), (1, 1, 1, 1, 1))    # Sunday 20:00: the weekend session in between
    assert len(s.times) == 2 + 48 * 60 and len(s.filled) == 48 * 60
    f = series("future")
    f.update(ms(2026, 12, 4, 16, 59), (1, 1, 1, 1, 1))   # Friday's close
    f.update(ms(2026, 12, 6, 18, 0), (1, 1, 1, 1, 1))    # Sunday's open
    assert len(f.times) == 2


def test_fill_to_now_while_open_after_a_trade():
    s = series()
    s.update(ms(2026, 12, 7, 5, 54), (1, 1, 1, 1.5, 5))
    assert s.fill_to(ms(2026, 12, 7, 5, 59) + 30_000)  # 05:59:30: bars for 05:55 .. 05:59
    assert s.times[-1] == ms(2026, 12, 7, 5, 59) and s.bars[s.times[-1]] == (1.5, 1.5, 1.5, 1.5, 0.0)
    assert not s.fill_to(ms(2026, 12, 7, 5, 59) + 50_000)  # nothing new within the minute
    s.changed.clear()
    s.update(ms(2026, 12, 7, 5, 58), (1.5, 2, 1.5, 2, 3))  # a late trade replaces a flat bar
    assert ms(2026, 12, 7, 5, 58) not in s.filled and s.bars[ms(2026, 12, 7, 5, 59)][3] == 2
    assert s.changed == {ms(2026, 12, 7, 5, 58), ms(2026, 12, 7, 5, 59)}  # the trade, and the flat bar that carries its close


def test_fill_to_now_only_inside_the_hours():
    s = series()
    s.update(ms(2026, 12, 24, 16, 58), (1, 1, 1, 1, 1))  # the half day, 16:58
    assert s.fill_to(ms(2026, 12, 25, 10, 0)) and s.times[-1] == ms(2026, 12, 24, 16, 59)  # Christmas: up to 17:00
    assert not s.fill_to(ms(2026, 12, 25, 11, 0))
    t = series()
    t.update(ms(2026, 12, 7, 19, 50), (1, 1, 1, 1, 1))  # Monday 19:50: on into Tuesday's block, traded or not
    assert t.fill_to(ms(2026, 12, 7, 20, 30)) and t.times[-1] == ms(2026, 12, 7, 20, 30)


def test_halts_are_filled():
    s = series()
    s.update(ms(2026, 12, 7, 10, 0), (1, 1, 1, 1, 1))
    s.update(ms(2026, 12, 7, 10, 7), (1, 1, 1, 1, 1))  # a halt in between: filled as any quiet minutes
    assert len(s.filled) == 6


def test_futures_without_a_row_take_the_default_hours():
    s = series("future")  # (no row given: equity index & rates hours)
    s.update(ms(2026, 12, 7, 10, 0), (1, 1, 1, 1, 1))
    s.update(ms(2026, 12, 7, 10, 5), (1, 1, 1, 1, 1))
    assert len(s.filled) == 4
    s.update(ms(2026, 12, 7, 18, 0), (1, 1, 1, 1, 1))  # the 17:00-18:00 break stays a gap
    assert not any(ms(2026, 12, 7, 17, 0) <= t < ms(2026, 12, 7, 18, 0) for t in s.filled)


def test_an_index_drops_the_resent_close_and_draws_a_new_value_after_hours():
    at = lambda h, m: ms(2026, 12, 7, h, m)
    s = series("index")
    s.update(at(16, 3), (1, 1, 1, 1, 0))
    s.update(at(16, 4), (2, 2, 2, 2, 0))    # the close, settled (a stock index's hours end 16:05)
    s.update(at(16, 5), (2, 2, 2, 2, 0))    # sent again after hours: dropped
    s.update(at(16, 30), (2, 2, 2, 2, 0))
    assert s.times == [at(16, 3), at(16, 4)]
    s.update(at(16, 31), (2, 2, 2, 3, 0))   # another value: a corrected close, drawn, nothing filled around it
    s.update(at(16, 32), (3, 3, 3, 3, 0))   # and that one sent again: dropped
    assert s.times == [at(16, 3), at(16, 4), at(16, 31)] and not s.filled
    s.update(at(16, 31), (2, 2, 2, 3, 0))   # (the same bar again: still drawn)
    assert s.times[-1] == at(16, 31)
    first = series("index")
    first.update(at(17, 0), (5, 5, 5, 5, 0))  # nothing before it to compare with: not drawn
    assert first.times == []
    b = series("index")                      # history in one pass: the same
    b.load([(at(16, 3), (1, 1, 1, 1, 0)), (at(16, 4), (2, 2, 2, 2, 0)), (at(16, 5), (2, 2, 2, 2, 0)), (at(16, 30), (2, 2, 2, 2, 0)),
            (at(16, 31), (2, 2, 2, 3, 0)), (at(16, 32), (3, 3, 3, 3, 0))])
    assert (b.times, b.bars, b.filled) == (s.times, s.bars, s.filled)
    day = chart.Series("SPX", Calendar("index", HOL), "1d")  # daily bars: never dropped
    day.update(ms(2026, 12, 5, 0, 0), (1, 1, 1, 1, 0))
    assert len(day.times) == 1


def test_a_batch_makes_the_series_its_bars_make_one_by_one():
    """History comes in parts, the newer one first: load() gives what update() gives bar by bar, in a fraction of the time."""
    import random
    rnd = random.Random(7)
    for kind in ("equity", "index", "future"):
        t0 = ms(2026, 12, 3, 4, 0)
        rows = [(t0 + i * 60_000, (p := 100 + rnd.random(), p + 1, p - 1, 100 + rnd.random(), float(i))) for i in range(0, 8000, 1) if rnd.random() < 0.7]
        a, b = series(kind), series(kind)
        half = len(rows) // 2
        for t, bar in rows[half:] + rows[:half]:  # (the newer part, then the older)
            a.update(t, bar)
        b.load(rows[half:])
        b.load(rows[:half])
        assert (b.times, b.bars, b.filled) == (a.times, a.bars, a.filled) and b.changed == set(b.times)
        b.update(*rows[-1][:1], (1.0, 1.0, 1.0, 1.0, 1.0))  # a bar after a batch, as before
        a.update(*rows[-1][:1], (1.0, 1.0, 1.0, 1.0, 1.0))
        assert (b.times, b.bars, b.filled) == (a.times, a.bars, a.filled)


def test_a_batch_in_two_parts_is_quick():
    t0 = ms(2026, 12, 3, 4, 0)
    rows = [(t0 + i * 60_000, (1.0, 2.0, 0.5, 1.5, 1.0)) for i in range(0, 12000, 3)]
    s = series()
    t = time.time()
    s.load(rows[2000:])
    s.load(rows[:2000])
    assert time.time() - t < 0.5 and len(s.times) > len(rows)


def test_daily_bars_are_not_filled():
    s = chart.Series("SPY", Calendar("equity", HOL), "1d")
    s.update(ms(2026, 12, 1, 19, 0), (1, 1, 1, 1, 1))
    s.update(ms(2026, 12, 7, 19, 0), (1, 1, 1, 1, 1))
    assert len(s.times) == 2 and not s.fill_to(ms(2026, 12, 9, 19, 0))


def test_extended_hours():
    cal = Calendar("equity", HOL)
    assert chart.is_extended(cal, ms(2026, 12, 7, 9, 29), 1) and not chart.is_extended(cal, ms(2026, 12, 7, 9, 30), 1)
    assert not chart.is_extended(cal, ms(2026, 12, 7, 15, 59), 1) and chart.is_extended(cal, ms(2026, 12, 7, 16, 0), 1)
    assert not chart.is_extended(cal, ms(2026, 12, 7, 9, 0), 60)  # a bar that overlaps the session counts as regular
    assert chart.is_extended(cal, ms(2026, 12, 5, 12, 0), 1)      # Saturday
    assert chart.is_extended(cal, ms(2026, 12, 24, 13, 0), 1)     # a half day: from 13:00


def test_the_placeholder_words():
    now = time.time()
    assert chart.word(True, True, now, True, 0) == "opening"
    assert chart.word(False, False, now, False, 0) == "loading"          # not yet LATE
    assert chart.word(False, False, now - 3, False, 0) == "connecting"   # no feed for LATE s
    assert chart.word(False, True, now - 3, False, 0) == "loading"       # the feed is live, the history still coming
    assert chart.word(False, True, now - 3, True, 0) == "no trades"      # all of it came, without a bar


# ---- the panel, without a server ----
class FakeHub:
    locked = False

    def __init__(self):
        self.widgets, self.sent, self.casts = {}, [], []

    def handle(self, conn, msg):
        self.sent.append(msg)
        if msg and msg.get("op") == "link_symbol":
            conn.send({"op": "reply", "ref": msg["ref"], "ok": False, "error": "no trade window"})

    def cast(self, msg):
        self.casts.append(msg)

    def panel_ended(self, p):
        pass

    def ops(self, op):
        return [m for m in self.sent if m and m.get("op") == op]

    def emits(self, name):
        return [m for m in self.casts if m["op"] == "emit" and m["name"] == name]

    def part(self, name):
        return [m["value"] for m in self.casts if m["op"] == "part" and m["name"] == name][-1]


class Cal(Calendar):
    """The stock hours, but nothing after `until`: fill bars don't run on to the time of the test."""
    until = ms(2026, 12, 7, 9, 34)

    def in_session(self, t, pmin):
        return t < self.until and super().in_session(t, pmin)


def fake_lookups(monkeypatch):
    def instrument(raw, current=None):
        raw = raw.strip().upper()
        if raw == "ZZZZQ":
            raise LookupError("unknown symbol ZZZZQ")
        sym = {"/ES": "/ESZ26:XCME"}.get(raw, raw)
        if sym == current:
            return None, None, None, None, None
        fut = raw.startswith("/")
        return sym, Cal("future" if fut else "equity", HOL), 2 if fut else None, Decimal("0.25") if fut else None, "/ESZ6" if fut else raw
    monkeypatch.setattr(chart, "instrument", instrument)
    monkeypatch.setattr(orders, "futures_contract", lambda sym, access: {"symbol": "/ESZ6", "last-trade-date": "2026-12-18"})  # (the title's: orders.spelled)
    monkeypatch.setattr(orders, "access_token", lambda: "t")
    monkeypatch.setattr(chart, "access_token", lambda: "t")
    monkeypatch.setattr(chart, "load_holidays", lambda access: HOL)


def pump(p, until, timeout=3.0):
    """Run what was posted to the panel's thread, here, until until()."""
    end = time.time() + timeout
    while not until():
        assert time.time() < end, "timed out"
        try:
            p.dispatch(p.inbox.get(timeout=0.05))
        except queue.Empty:
            pass


@pytest.fixture
def panel(monkeypatch):
    """A chart panel showing SPY on a hub that only records; its loop is run by the test (pump, tick)."""
    fake_lookups(monkeypatch)
    hub = FakeHub()
    p = chart.Chart(hub, 7, {"symbol": "spy", "period": "1h"})
    p.setup()
    pump(p, lambda: p.sym)
    yield p
    p.closed = True  # (its threads end before the fakes do)


def feed(p, seen=None, error=None, complete=False):
    p.on_bars({"op": "feed", "series": {p.cur.key: {"seen": int(time.time() * 1000) if seen is None else seen, "error": error, "complete": complete}}})


T = ms(2026, 12, 7, 9, 30)
BARS = [[T - 120_000, 1, 1, 1, 1, 3], [T, 1, 2, 0.5, 1.5, 10], [T + 60_000, 1.5, 1.5, 1.5, 1.5, 0], [T + 180_000, 1.5, 2, 1, 1.8, 5]]


def test_a_chart_opens_at_1m_and_reports_its_symbol(panel):
    p, hub = panel, panel.hub
    assert p.period == "1m" and hub.part("period") == "1m"  # (the saved bar size is ignored)
    assert hub.ops("candles")[-1]["series"] == [("SPY", "1m")]
    states = [m["state"] for m in hub.ops("state")]
    assert {"period": None} in states and {"symbol": "SPY"} in states
    assert hub.part("box:box")["symbol"] == "SPY" and hub.part("box:box")["size"] == "chart" and hub.part("title") == "SPY"


def test_the_sessions_messages_make_the_series(panel):
    p = panel
    p.on_bars({"op": "bars", "key": "SPY{=1m}", "reset": True, "bars": [[T, 1, 2, 0.5, 1.5, 10], [T + 60_000, 1.5, 2, 1, 1.8, 5]]})
    p.on_bars({"op": "bars", "key": "QQQ{=1m}", "reset": True, "bars": [[T + 120_000, 9, 9, 9, 9, 9]]})  # (the one before)
    assert p.cur.bars == {T: (1, 2, 0.5, 1.5, 10), T + 60_000: (1.5, 2, 1, 1.8, 5)}
    now = int(time.time() * 1000)
    feed(p, now)
    assert p.live()
    feed(p, now - 2100, "lost")
    assert not p.live() and p.net["error"] == "lost"
    feed(p, now, complete=True)
    assert p.net["complete"] and p.live()


def test_the_page_gets_the_series_once_then_what_changed(panel):
    p, hub = panel, panel.hub
    p.tick()
    full = hub.emits("bars")[-1]
    assert full["full"] and full["b"] == [] and full["period"] == "1m" and full["pmin"] == 1
    p.on_bars({"op": "bars", "key": "SPY{=1m}", "reset": True, "bars": BARS})
    n = len(hub.emits("bars"))
    p.tick()
    (m,) = hub.emits("bars")[n:]
    assert not m.get("full") and m["gen"] == full["gen"]  # (the first bars of an empty series: no new one)
    rows = [m["b"][i:i + 7] for i in range(0, len(m["b"]), 7)]
    assert [r[0] for r in rows] == [T - 120_000, T - 60_000, T, T + 60_000, T + 120_000, T + 180_000]  # with the flat bars
    assert rows[1] == [T - 60_000, 1, 1, 1, 1, 0.0, 1] and rows[2][6] == 0  # 09:29 flat, in extended hours; 09:30 regular
    p.tick()
    assert len(hub.emits("bars")) == n + 1  # nothing changed: nothing sent
    p.on_bars({"op": "bars", "key": "SPY{=1m}", "reset": False, "bars": [[T + 180_000, 1.5, 2, 1, 1.2, 7]]})
    p.tick()
    assert hub.emits("bars")[-1]["b"] == [T + 180_000, 1.5, 2, 1, 1.2, 7, 0]  # the live bar alone
    p.on_bars({"op": "bars", "key": "SPY{=1m}", "reset": False, "bars": [[T + 60_000, 1.5, 3, 1.5, 3, 2]]})  # a late trade: the flat bar after it follows
    p.tick()
    assert hub.emits("bars")[-1]["b"] == [T + 60_000, 1.5, 3, 1.5, 3, 2, 0, T + 120_000, 3, 3, 3, 3, 0.0, 0]


def test_a_browser_that_connects_later_gets_every_bar(panel):
    p, hub = panel, panel.hub
    p.on_bars({"op": "bars", "key": "SPY{=1m}", "reset": True, "bars": BARS})
    p.tick()
    first = hub.emits("bars")[-1]
    got = []

    class Page:
        send = staticmethod(got.append)

    n = len(hub.emits("bars"))
    p.dispatch({"op": "ev", "ev": "hello", "from": Page})
    (m,) = got  # every bar, to the page that asked only
    assert len(hub.emits("bars")) == n
    assert m["name"] == "bars" and m["full"] and m["gen"] == first["gen"] and m["vid"] == first["vid"] and len(m["b"]) == 6 * 7


def test_a_reset_replaces_the_bars(panel):
    p, hub = panel, panel.hub
    p.on_bars({"op": "bars", "key": "SPY{=1m}", "reset": True, "bars": BARS})
    p.tick()
    first = hub.emits("bars")[-1]
    p.on_bars({"op": "bars", "key": "SPY{=1m}", "reset": True, "bars": BARS[:2]})  # every bar the session holds, again
    p.tick()
    m = hub.emits("bars")[-1]
    assert m["full"] and m["gen"] != first["gen"] and m["vid"] == first["vid"]  # another series; the page keeps its zoom and place
    assert [m["b"][i] for i in range(0, len(m["b"]), 7)] == [T - 120_000, T - 60_000, T]


def test_history_coming_in_is_sent_whole(panel, monkeypatch):
    p, hub = panel, panel.hub
    monkeypatch.setattr(chart, "DELTA_MAX", 3)
    p.tick()
    p.on_bars({"op": "bars", "key": "SPY{=1m}", "reset": True, "bars": BARS})
    p.tick()
    assert hub.emits("bars")[-1]["full"] and len(hub.emits("bars")[-1]["b"]) == 6 * 7


def test_status_live_word_and_decimals(panel):
    p, hub = panel, panel.hub
    p.tick()
    assert hub.part("status") == {"live": False, "word": "loading", "dec": 2, "tick": None}
    feed(p, complete=True)
    p.tick()
    assert hub.part("status")["live"] and hub.part("status")["word"] == "no trades"
    p.on_bars({"op": "bars", "key": "SPY{=1m}", "reset": True, "bars": [[T, 0.5, 0.5, 0.5, 0.5, 1]]})
    p.tick()
    assert hub.part("status")["dec"] == 4  # a stock under $1
    assert not hub.ops("health") or not hub.ops("health")[-1]["problems"]
    p.net["asked"] -= 3
    feed(p, int(time.time() * 1000) - 2100, "lost")
    p.tick()
    assert not hub.part("status")["live"] and hub.ops("health")[-1]["problems"] == {"feed": "feed: lost"}
    feed(p)
    p.tick()
    assert hub.ops("health")[-1]["problems"] == {}


def test_fill_bars_follow_the_live_feed_only(panel):
    p = panel
    p.cal.until = ms(2026, 12, 7, 9, 40)
    p.on_bars({"op": "bars", "key": "SPY{=1m}", "reset": True, "bars": BARS})
    feed(p, int(time.time() * 1000) - 2100)  # not live: a silent feed isn't "no trades"
    p.tick()
    assert p.cur.times[-1] == T + 180_000
    feed(p)
    p.tick()
    assert p.cur.times[-1] == ms(2026, 12, 7, 9, 39) and p.cur.bars[p.cur.times[-1]] == (1.8, 1.8, 1.8, 1.8, 0.0)
    assert p.hub.emits("bars")[-1]["b"][-7:] == [ms(2026, 12, 7, 9, 39), 1.8, 1.8, 1.8, 1.8, 0.0, 0]


def test_bar_size_and_symbol_changes_start_a_new_series(panel):
    p, hub = panel, panel.hub
    p.tick()
    v0 = hub.emits("bars")[-1]
    p.dispatch({"op": "ev", "ev": "period", "period": "15m"})
    assert hub.ops("candles")[-1]["series"] == [("SPY", "15m")] and hub.part("period") == "15m"
    p.tick()
    v1 = hub.emits("bars")[-1]
    assert v1["full"] and v1["vid"] != v0["vid"] and v1["period"] == "15m" and v1["pmin"] == 15
    assert not any("period" in m["state"] and m["state"]["period"] for m in hub.ops("state"))  # never into the layout
    p.dispatch({"op": "ev", "ev": "period", "period": "2m"})  # (no such bar size)
    assert p.period == "15m"
    p.dispatch({"op": "set", "symbol": "/es", "period": "1h"})  # from the session: the link group, op set
    assert hub.part("box:box")["picked"] == "/ES"
    pump(p, lambda: p.sym == "/ESZ26:XCME")
    assert hub.ops("candles")[-1]["series"] == [("/ESZ26:XCME", "1h")]
    assert hub.part("box:box") == {"symbol": "/ESZ6", "picked": None, "hint": "symbol", "size": "chart", "clearable": False}
    assert hub.ops("state")[-1]["state"] == {"symbol": "/ESZ6"} and hub.part("title") == "/ES 12/18/2026"  # (the box: the symbol; the title: the contract in words)
    p.tick()
    assert hub.part("status")["tick"] == 0.25 and hub.part("status")["dec"] == 2 and hub.emits("bars")[-1]["vid"] != v1["vid"]


def test_the_same_symbol_and_an_unknown_one_change_nothing(panel):
    p, hub = panel, panel.hub
    n = len(hub.ops("candles"))
    cur = p.cur
    p.dispatch({"op": "ev", "ev": "pick", "box": "box", "text": "spy"})
    pump(p, lambda: not p.busy)
    assert p.cur is cur and hub.part("box:box")["symbol"] == "SPY" and hub.part("box:box")["picked"] is None
    p.dispatch({"op": "ev", "ev": "pick", "box": "box", "text": "zzzzq"})
    pump(p, lambda: not p.busy)
    assert hub.emits("boxfail")[-1]["text"] == "unknown symbol ZZZZQ" and hub.part("box:box")["symbol"] == "SPY"
    assert p.cur is cur and len(hub.ops("candles")) == n


def test_the_trade_button_sends_the_symbol_to_the_trade_panels(panel):
    p, hub = panel, panel.hub
    p.dispatch({"op": "ev", "ev": "trade"})
    m = hub.ops("link_symbol")[-1]
    assert m["symbol"] == "SPY" and m["sync"] is False and m["trade"] is True
    pump(p, lambda: hub.emits("note"))
    assert hub.emits("note")[-1]["text"] == "no trade window"  # refused: red, under the top row


def test_new_holidays_send_the_series_again(panel, monkeypatch):
    p, hub = panel, panel.hub
    p.on_bars({"op": "bars", "key": "SPY{=1m}", "reset": True, "bars": BARS})
    p.tick()
    n = len(hub.emits("bars"))
    monkeypatch.setattr(chart, "PACE", 0.01)
    other = {**HOL, "equity": {"market-holidays": ["2026-12-07", "2026-12-25"], "market-half-days": []}}
    monkeypatch.setattr(chart, "load_holidays", lambda access: other)
    pump(p, lambda: p.cal.holidays == other, timeout=4)
    p.tick()
    m = hub.emits("bars")[n:][-1]
    assert m["full"] and all(m["b"][i + 6] == 1 for i in range(0, len(m["b"]), 7))  # 12/07 a holiday now: every bar extended


# ---- in a browser ----
def test_the_page_draws_the_chart(tmp_path, monkeypatch):
    from webhelp import browser_page, running
    fake_lookups(monkeypatch)
    with running(tmp_path, monkeypatch) as (hub, url):
        wanted = []
        monkeypatch.setattr(hub.candles, "want", lambda conn, series, send, days=None: wanted.append([tuple(s) for s in series]))
        wid = hub.open("chart", symbol="SPY")
        p = hub.panels[wid]
        try:
            _browser(hub, url, p, wid, wanted, browser_page)
        finally:
            p.post({"op": "close"})
            p.proc.wait(5)  # (its threads end before the fakes do)


def _browser(hub, url, p, wid, wanted, browser_page):
    until(lambda: getattr(p, "sym", None) == "SPY")
    assert wanted[-1] == [("SPY", "1m")]
    sel = f'.panel[data-id="{wid}"]'
    with browser_page(url) as page:
        page.wait_for_function(f"document.querySelector('{sel}')?.chart")
        state = lambda page=page: page.evaluate(f"document.querySelector('{sel}').chart.state()")

        def shows(cond, live=True, page=page):
            """Wait until the page's state meets cond (the feed kept alive meanwhile); returns it."""
            end = time.time() + 5
            while True:
                live and feed(p, complete=True)
                st = state(page)
                if cond(st):
                    return st
                assert time.time() < end, st
                time.sleep(0.05)

        # no bars yet: a placeholder; the history complete without one: "no trades"
        st = state()
        assert st["n"] == 0 and st["word"] in ("loading", "connecting") and st["last"] is None
        st = shows(lambda st: st["word"] == "no trades")
        assert st["n"] == 0 and st["buttons"]["1m"]["sel"] and not st["buttons"]["1d"]["sel"]
        assert page.text_content(f"{sel} .bar span") == "SPY" and page.input_value(f"{sel} .box input") == "SPY"

        # bars: every one drawn, the flat fill bars too; the last price's label in the live bar's color
        p.on_bars({"op": "bars", "key": "SPY{=1m}", "reset": True, "bars": BARS})
        st = shows(lambda st: st["n"] == 6)
        assert st["shown"] == 6 and st["word"] is None and st["slot"] == 4 and st["follow"] and not st["endOn"]
        assert st["last"] == "1.80" and st["lastColor"] == UP and st["live"]
        assert st["header"] == "O 1.50  H 2.00  L 1.00  C 1.80  V 5" and st["headerColor"] == UP
        assert st["bands"] == 1 and st["axis"] == 8 and len(st["prices"]) == 6  # 09:28, 09:29: extended hours
        assert [c[1] for c in st["candles"]] == [3] * 6 and [c[2] for c in st["candles"]] == ["#b8b8b8", "#b8b8b8", UP, "#b8b8b8", "#b8b8b8", UP]
        assert [b[0] - a[0] for a, b in zip(st["candles"], st["candles"][1:])] == [4] * 5  # 4 px a bar, 3 px bodies: space between
        assert st["buttons"]["-"]["off"] and not st["buttons"]["+"]["off"]  # all history fits
        gen = st["gen"]

        # the live bar changes: only it is sent, the label follows (red: below its open)
        p.on_bars({"op": "bars", "key": "SPY{=1m}", "reset": False, "bars": [[T + 180_000, 1.5, 2, 1, 1.2, 7]]})
        st = shows(lambda st: st["last"] == "1.20")
        assert st["lastColor"] == DN and st["n"] == 6 and st["gen"] == gen

        # the crosshair: the pointer's price at the tick, the bar's time (local) and its OHLCV
        box = page.locator(f"{sel} canvas").bounding_box()
        page.mouse.move(box["x"] + box["width"] - 66, box["y"] + box["height"] / 2)
        st = shows(lambda st: st["cross"])
        assert re.fullmatch(r"\d\.\d\d", st["cross"]["price"]) and re.fullmatch(r"12/0[78]/2026 \d\d:\d\d", st["cross"]["when"])
        assert st["cross"]["i"] == 5 and st["header"] == "O 1.50  H 2.00  L 1.00  C 1.20  V 7"
        page.mouse.move(box["x"] + box["width"] - 66 - 8, box["y"] + box["height"] / 2)
        st = state()
        assert st["cross"]["i"] == 3 and st["header"] == "O 1.50  H 1.50  L 1.50  C 1.50  V 0" and st["headerColor"] == "#b8b8b8"
        page.mouse.move(box["x"] + 5, box["y"] - 40)
        assert shows(lambda st: not st["cross"])["header"].endswith("V 7")

        # a feed not heard from for LATE s: the price and OHLCV dim
        st = shows(lambda st: not st["live"], live=False)
        assert st["lastColor"] == DIM and st["headerColor"] == DIM and st["last"] == "1.20"

        # a second browser, later: the same picture
        from kurumi_trade.web import server
        page2, errors2 = page.context.browser.new_page(viewport={"width": 1470, "height": 800}), []
        page2.on("pageerror", lambda e: errors2.append(str(e)))
        page2.add_init_script(f"localStorage.setItem('kt_token', {server.token()!r})")
        page2.goto(url)
        page2.wait_for_function(f"document.querySelector('{sel}')?.chart")
        st2 = shows(lambda st: st["n"] == 6 and st["live"], page=page2)
        assert st2["last"] == "1.20" and st2["lastColor"] == DN and st2["header"] == "O 1.50  H 2.00  L 1.00  C 1.20  V 7"
        assert not errors2, errors2
        page2.close()
        assert state()["n"] == 6

        # history: more bars than fit; scrolling back leaves the live edge, → returns to it
        many = [[T - (400 - i) * 60_000, 2, 2, 2, 2, 1] for i in range(399)]
        p.cal.until = 0  # (no filling before them)
        p.on_bars({"op": "bars", "key": "SPY{=1m}", "reset": False, "bars": many})
        st = shows(lambda st: st["n"] > 300)
        fits = st["shown"]
        assert st["n"] == 6 + 399 - 1 and fits < st["n"] and not st["buttons"]["-"]["off"] and st["follow"]
        assert st["dates"] and all(re.fullmatch(r"12/0\d/2026", d) for d in st["dates"]) and st["labels"][0] == st["dates"][0]
        page.mouse.move(box["x"] + 100, box["y"] + box["height"] / 2)
        page.mouse.wheel(-41, 0)  # fingers to the right: 10 bars older
        st = shows(lambda st: not st["follow"])
        assert st["endOn"] and st["shown"] == fits and st["last"] is None  # (the last price is outside the prices shown: no line)
        assert st["end"] == T + 180_000 - 10 * 60_000
        page.mouse.click(box["x"] + box["width"] - 8 * 7 - 8 - 10, box["y"] + box["height"] - 10)
        st = shows(lambda st: st["follow"])
        assert not st["endOn"]

        # zoom: + to 6, 8, 12 px a bar and no further; - back
        for slot in (6, 8, 12):
            page.click(f"{sel} .btn:text-is('+')")
            assert state()["slot"] == slot
        assert state()["buttons"]["+"]["off"]
        page.click(f"{sel} .btn:text-is('+')")
        assert state()["slot"] == 12
        for _ in range(3):
            page.click(f"{sel} .btn:text-is('-')")
        st = state()
        assert st["slot"] == 4 and st["shown"] == fits and st["follow"]

        # every bar the session holds, again (reset): the old ones are replaced
        p.on_bars({"op": "bars", "key": "SPY{=1m}", "reset": True, "bars": BARS[1:2]})
        st = shows(lambda st: st["n"] == 1)
        assert st["gen"] != gen and st["last"] == "1.50" and st["lastColor"] == UP

        # another bar size: its button selected, the bars start over; daily bars by their UTC date, the year in the crosshair
        page.click(f"{sel} .btn:text-is('1d')")
        until(lambda: p.period == "1d" and wanted[-1] == [("SPY", "1d")])
        st = shows(lambda st: st["period"] == "1d" and st["buttons"]["1d"]["sel"])
        assert st["n"] == 0 and not st["buttons"]["1m"]["sel"] and st["word"] in ("loading", "no trades")
        day = 86_400_000
        d0 = int(datetime(2026, 12, 8, tzinfo=timezone.utc).timestamp() * 1000)  # (stamped at 00:00 UTC of the trade date)
        p.on_bars({"op": "bars", "key": "SPY{=1d}", "reset": True, "bars": [[d0 - day, 700, 705, 695, 702.255, 1e6], [d0, 702, 712345678.5, 701, 703, 2e6]]})
        st = shows(lambda st: st["n"] == 2)
        assert st["bands"] == 0 and st["last"] == "703.00" and st["prices"][-1] == "7479629…" and all(len(x) <= 8 for x in st["prices"])  # a long price is cut, never rounded
        page.mouse.move(box["x"] + box["width"] - 66, box["y"] + box["height"] / 2)
        st = shows(lambda st: st["cross"])
        assert st["cross"]["when"] == "12/08/2026" and st["header"] == "O 702.…  H 71234567…  L 701.…  C 703.…  V 2000…"  # the fields shrink to the width, with "…"

        # a symbol from the session (the link group): the box, the title and the bars follow; its tick for the prices
        p.post({"op": "set", "symbol": "/ES"})
        until(lambda: p.sym == "/ESZ26:XCME" and wanted[-1] == [("/ESZ26:XCME", "1d")])
        p.on_bars({"op": "bars", "key": "/ESZ26:XCME{=1d}", "reset": True, "bars": [[d0, 7000, 7010.25, 6990, 7005.5, 9]]})
        st = shows(lambda st: st["n"] == 1 and st["last"] == "7005.50")
        assert page.text_content(f"{sel} .bar span") == "/ES 12/18/2026" and page.input_value(f"{sel} .box input") == "/ESZ6"
        assert re.fullmatch(r"\d+\.(00|25|50|75)", st["cross"]["price"])  # the crosshair's price on the 0.25 tick
        assert hub.widgets[wid].state["symbol"] == "/ESZ6" and not hub.widgets[wid].state.get("period")
        assert not page.errors, page.errors


def until(cond, timeout=5.0):
    end = time.time() + timeout
    while not cond():
        assert time.time() < end, "timed out"
        time.sleep(0.02)


def test_body_width_keeps_gap(tmp_path, monkeypatch):
    from webhelp import browser_page, running
    with running(tmp_path, monkeypatch) as (hub, url):
        with browser_page(url) as page:
            levels = [12, 8, 6, 4, 2, 1, 0.5, 0.25]
            got = page.evaluate("ls => import('./panels/chart.js').then(m => ls.map(m.bodyWidth))", levels)
            assert got == [9, 5, 5, 3, 1, 1, 1, 1]
            for slot, w in zip(levels, got):
                assert w == 1 or (w % 2 == 1 and w <= slot - 1)
