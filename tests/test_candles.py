"""The session's chart streams: one subscription per series, connections filled one by one."""
import asyncio
import json
import time
from contextlib import asynccontextmanager

import pytest

from kurumi_trade import candles
from kurumi_trade.candles import Candles


class Server:
    """DXLink: every connection and what it was asked for, in order."""

    def __init__(self):
        self.all, self.refuse = [], None

    @asynccontextmanager
    async def connect(self, fields):
        if self.refuse:
            raise self.refuse
        ws = Socket()
        self.all.append(ws)
        try:
            yield ws
        finally:
            ws.open = False

    def up(self):
        return [w for w in self.all if w.open]


class Socket:
    def __init__(self):
        self.box, self.open, self.subs, self.log, self.most, self.answers = asyncio.Queue(), True, {}, [], 0, True
        self.loop = asyncio.get_running_loop()

    async def send(self, raw):
        m = json.loads(raw)
        self.log.append(m)
        for x in m.get("remove", []):
            del self.subs[x["type"], x["symbol"]]
        if m.get("reset"):
            self.subs.clear()
        for x in m.get("add", []):
            assert (x["type"], x["symbol"]) not in self.subs, "subscribed twice"
            self.subs[x["type"], x["symbol"]] = x.get("fromTime")
        self.most = max(self.most, len(self.candles()))

    def candles(self):
        return {s for t, s in self.subs if t == "Candle"}

    async def recv(self):
        x = await self.box.get()
        if isinstance(x, Exception):
            raise x
        return x

    async def ping(self):
        f = self.loop.create_future()
        if self.answers:
            f.set_result(0.05)
        return f

    def push(self, x):
        self.loop.call_soon_threadsafe(self.box.put_nowait, x)

    def bars(self, sym, *bars, flags=0):
        flat = [v for t, c in bars for v in ("Candle", sym, t, c, c, c, c, 1, flags)]
        self.push(json.dumps({"type": "FEED_DATA", "channel": 1, "data": ["Candle", flat]}))


class Window:
    def __init__(self):
        self.msgs = []

    def __call__(self, m):
        self.msgs.append(m)

    def bars(self, key):
        out = {}
        for m in list(self.msgs):
            if m["op"] == "bars" and m["key"] == key:
                out = {} if m["reset"] else out
                out.update({t: c for t, _, _, _, c, _ in m["bars"]})
        return out

    def feed(self, key):
        return next((m["series"][key] for m in reversed(list(self.msgs)) if m["op"] == "feed" and key in m["series"]), None)


def until(cond, timeout=4):
    end = time.time() + timeout
    while not cond() and time.time() < end:
        time.sleep(0.005)
    assert cond()


@pytest.fixture
def server(monkeypatch):
    s = Server()
    monkeypatch.setattr(candles.dxlink, "connect", s.connect)
    monkeypatch.setattr(candles, "SEND_EVERY", 0.01)
    return s


NOW = int(time.time() // 60 * 60_000)


def test_a_series_is_streamed_once_for_all_its_windows(server):
    c, a, b = Candles(), Window(), Window()
    c.want("a", [("SPY", "1m")], a)
    until(lambda: server.all and server.all[0].candles() == {"SPY{=1m}"})
    ws = server.all[0]
    assert ws.subs["Candle", "SPY{=1m}"] == 0 and set(ws.subs) == {("Candle", "SPY{=1m}")}  # all the history
    ws.bars("SPY{=m}", (NOW - 60_000, 1.0), (NOW, 2.0))  # (as the feed names it)
    until(lambda: a.bars("SPY{=1m}") == {NOW - 60_000: 1.0, NOW: 2.0})
    c.want("b", [("SPY", "1m")], b)  # another window: from what is held
    until(lambda: b.bars("SPY{=1m}") == {NOW - 60_000: 1.0, NOW: 2.0})
    ws.bars("SPY{=m}", (NOW, 3.0))
    until(lambda: a.bars("SPY{=1m}")[NOW] == b.bars("SPY{=1m}")[NOW] == 3.0)
    assert a.msgs[-1]["op"] == "feed" or a.msgs[-2]["op"] == "feed"
    c.drop("a")
    time.sleep(0.1)
    assert ws.candles() == {"SPY{=1m}"} and sum("add" in m for m in ws.log) == 1
    c.drop("b")  # the last one: the connection closes
    until(lambda: not server.up() and not c.lines and not c.series)


def test_connections_are_filled_one_by_one_and_places_used_again(server, monkeypatch):
    monkeypatch.setattr(candles, "SERIES_MAX", 3)
    monkeypatch.setattr(candles, "LINES_MAX", 2)
    c, mini, chart = Candles(), Window(), Window()
    syms = [f"S{i}" for i in range(4)]
    c.want("mini", [(s, "5m") for s in syms], mini, days=32)
    until(lambda: len(server.up()) == 2 and sorted(len(w.candles()) for w in server.up()) == [1, 3])
    assert not any(t == "Profile" for w in server.up() for t, _ in w.subs)
    c.want("mini", [(s, "5m") for s in syms[1:] + ["S4", "S5", "S6", "S7"]], mini, days=32)  # 7: one too many
    until(lambda: sorted(len(w.candles()) for w in server.up()) == [3, 3])
    until(lambda: mini.feed("S7{=5m}"))
    assert "no room" in mini.feed("S7{=5m}")["error"] and mini.feed("S1{=5m}")["error"] is None
    c.want("chart", [("SPY", "1m")], chart)
    until(lambda: chart.feed("SPY{=1m}"))
    assert "no room" in chart.feed("SPY{=1m}")["error"]
    c.want("mini", [(s, "5m") for s in syms[2:] + ["S4", "S5", "S6", "S7"]], mini, days=32)  # one place: the chart first
    until(lambda: any("SPY{=1m}" in w.candles() for w in server.up()))
    assert not any("S7{=5m}" in w.candles() for w in server.up())
    assert max(w.most for w in server.all) == 3  # never over the limit, not for a moment
    c.drop("mini")
    until(lambda: len(server.up()) == 1 and server.up()[0].candles() == {"SPY{=1m}"})
    c.drop("chart")
    until(lambda: not server.up())


def test_a_lost_connection_goes_on_from_the_last_bar(server):
    c, w = Candles(), Window()
    c.want("w", [("SPY", "1m")], w)
    until(lambda: server.all and server.all[0].subs)
    server.all[0].bars("SPY{=m}", (NOW - 60_000, 1.0), (NOW, 2.0))
    until(lambda: len(w.bars("SPY{=1m}")) == 2)
    t0 = time.time()
    server.all[0].push(ConnectionError("gone"))
    until(lambda: len(server.all) == 2 and server.all[1].subs)
    assert time.time() - t0 < 0.5  # at once
    assert server.all[1].subs["Candle", "SPY{=1m}"] == NOW
    server.all[1].answers = False  # silent: lost after LATE s
    seen = time.time()
    until(lambda: len(server.all) == 3)
    assert 1.5 < time.time() - seen < 3.5
    server.refuse = OSError("down")
    server.all[2].push(ConnectionError("gone"))
    until(lambda: (w.feed("SPY{=1m}") or {}).get("error") == "OSError: down")
    server.refuse = None
    until(lambda: w.feed("SPY{=1m}")["error"] is None)  # tried again by itself
    c.drop("w")


def test_the_feed_message_comes_every_second(server):
    c, w = Candles(), Window()
    c.want("w", [("SPY", "1m")], w)
    time.sleep(3.3)  # nothing trades: its pings are answered
    seen = [m["series"]["SPY{=1m}"]["seen"] for m in w.msgs if m["op"] == "feed"]
    assert len(set(seen)) >= 3 and time.time() * 1000 - seen[-1] < 1500
    c.drop("w")


def test_stray_bars(server):
    c, w = Candles(), Window()
    c.want("w", [("SPY", "1m")], w)
    until(lambda: server.all and server.all[0].subs)
    ws = server.all[0]
    ws.bars("SPY{=m}", (NOW + 3_600_000, 9.0), (NOW, "NaN"), (NOW - 60_000, 1.0))
    until(lambda: w.bars("SPY{=1m}"))
    assert w.bars("SPY{=1m}") == {NOW - 60_000: 1.0}
    c.drop("w")


def test_an_empty_history_is_complete_and_a_new_ask_waits_for_its_end(server):
    c, w = Candles(), Window()
    c.want("w", [("X", "1m")], w)
    until(lambda: server.all and server.all[0].subs)
    ws = server.all[0]
    until(lambda: w.feed("X{=1m}") is not None)
    assert w.feed("X{=1m}")["complete"] is False  # nothing yet: loading
    ws.bars("X{=m}", (NOW, "NaN"), flags=0x04 | 0x10 | 0x02)  # the feed's answer for a symbol that never traded
    until(lambda: w.feed("X{=1m}")["complete"])
    assert w.bars("X{=1m}") == {}
    ws.push(ConnectionError("lost"))  # asked for again on a new connection: not complete until its answer ends
    until(lambda: len(server.up()) == 1 and server.up()[0] is not ws and server.up()[0].subs)
    until(lambda: w.feed("X{=1m}")["complete"] is False)
    server.up()[0].bars("X{=m}", (NOW - 60_000, 1.0), (NOW, 2.0, ), flags=0)
    server.up()[0].bars("X{=m}", (NOW - 120_000, 1.0), flags=0x08)  # the snapshot's end
    until(lambda: w.feed("X{=1m}")["complete"] and w.bars("X{=1m}"))
    c.drop("w")


def test_the_feeds_names():
    assert [candles.echo(candles.name("X", p)) for p in ("1m", "15m", "1h", "1d", "5m")] == [
        "X{=m}", "X{=15m}", "X{=h}", "X{=d}", "X{=5m}"]


def test_a_series_goes_as_far_back_as_the_window_that_needs_most(server):
    """Mini charts ask for their days, a chart for everything: a series a mini chart started is asked for once more, whole, when a chart shows it too."""
    c, mini, chart, other = Candles(), Window(), Window(), Window()
    c.want("mini", [("SPY", "5m")], mini, days=32)
    until(lambda: server.all and server.all[0].candles() == {"SPY{=5m}"})
    ws = server.all[0]
    assert abs(ws.subs["Candle", "SPY{=5m}"] - (time.time() - 32 * 86400) * 1000) < 5000  # 32 days back
    ws.bars("SPY{=5m}", (NOW - 300_000, 1.0), (NOW, 2.0), flags=candles.SNAPSHOT_END)
    until(lambda: mini.feed("SPY{=5m}") and mini.feed("SPY{=5m}")["complete"])
    c.want("chart", [("SPY", "5m")], chart)  # a chart: what is held at once, and all the history asked for
    until(lambda: chart.bars("SPY{=5m}") == {NOW - 300_000: 1.0, NOW: 2.0})
    until(lambda: ws.subs.get(("Candle", "SPY{=5m}")) == 0)
    assert [("remove" in m, "add" in m) for m in ws.log if "remove" in m or "add" in m] == [(False, True), (True, False), (False, True)]  # dropped, then asked for again (never subscribed twice)
    until(lambda: not chart.feed("SPY{=5m}")["complete"] and not mini.feed("SPY{=5m}")["complete"])  # its history is coming again
    ws.bars("SPY{=5m}", (NOW - 600_000, 0.5), (NOW, 2.0), flags=candles.SNAPSHOT_END)
    until(lambda: chart.bars("SPY{=5m}").get(NOW - 600_000) == 0.5 and mini.bars("SPY{=5m}").get(NOW - 600_000) == 0.5 and chart.feed("SPY{=5m}")["complete"])
    n = len(ws.log)
    c.want("other", [("SPY", "5m")], other, days=32)  # another mini chart: nothing asked for
    c.want("chart", [("SPY", "5m")], chart)
    time.sleep(0.1)
    assert len([m for m in ws.log[n:] if "add" in m or "remove" in m]) == 0
