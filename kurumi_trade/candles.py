"""Chart bars in the main session: every chart's and mini chart's, streamed once and passed on.

- A series is a symbol at a bar size. However many windows show it, it is subscribed once; it is
  dropped when the last one closes or changes.
- Connections (Line): DXLink takes SERIES_MAX Candle series each. One is filled before the next is
  opened (LINES_MAX at most: tastytrade allows five, the fifth left for anything else the user
  runs); a place freed is used again, a series never moves, a connection left without any closes.
  Past that a series waits, charts before mini charts, and its window is told why.
- A window says which series it shows (want()) and gets each one's bars held here ("reset"), then
  the changes: {"op": "bars", "key", "reset", "bars": [[t, open, high, low, close, volume], ...]},
  and after them {"op": "feed", "series": {key: {"seen", "error", "halt"}}}: the time (ms) the bars
  are complete up to (the connection's last sign of life), why there is no more, and the symbol's
  halts seen live. It comes at least every PACE s while the connection is alive, so a window knows
  its bars are old once that is LATE s ago, whatever broke.
- A lost connection is opened again at once, then after timing.Backoff's waits, and each series is
  asked for from its last bar on.
"""
import asyncio
import math
import re
import threading
import time

from . import dxlink
from .api import why
from .timing import CHECK, PACE, Backoff, Pulse, age

SERIES_MAX = 100  # Candle subscriptions per connection (tastytrade's limit)
LINES_MAX = 4     # connections (tastytrade's limit: 5)
MINI = "5m"       # the mini charts' bar size (no chart has it)
MINI_DAYS = 32    # calendar days of them asked for (the volatility band: 20 trading days, holidays included)
FIELDS = {"Candle": ["eventType", "eventSymbol", "time", "open", "high", "low", "close", "volume"],
          "Profile": ["eventType", "eventSymbol", "tradingStatus"]}  # HALTED: no trades isn't "no trades"
SEND_EVERY = 0.1  # s between messages to one window (charts draw ten times a second)
SLACK_MS = 120_000  # tolerated clock skew between this machine and the feed
FULL = f"no room: {SERIES_MAX * LINES_MAX} charts and mini chart symbols at most"


def name(symbol, period):
    return f"{symbol}{{={period}}}"


def echo(key):
    """As the feed names it: a multiplier of 1 is left out (SPY{=1m} -> SPY{=m})."""
    return re.sub(r"\{=1(?=[a-z])", "{=", key)


def number(x):
    return isinstance(x, (int, float)) and not math.isnan(x)


def bar(ev):
    """(t, (open, high, low, close, volume)) of a Candle event, or None: prices missing, or a stray
    bar stamped in the future (the feed sends some, hours ahead, e.g. SNDK at the next evening
    session: it would sit at the right edge forever)."""
    if not all(number(ev[k]) for k in ("time", "open", "high", "low", "close")):
        return None
    if ev["time"] > time.time() * 1000 + SLACK_MS:
        return None
    return int(ev["time"]), (ev["open"], ev["high"], ev["low"], ev["close"], ev["volume"] if number(ev["volume"]) else 0.0)


class Series:
    def __init__(self, symbol, period, order):
        self.symbol, self.period, self.order = symbol, period, order
        self.bars = {}     # t (ms) -> (open, high, low, close, volume)
        self.line = None   # the connection it is on (None: waiting for a place)

    def start(self):
        """What to ask for: from the last bar held on (it is refreshed), else all the server has
        (0: about 8000 bars) or the mini charts' days."""
        if self.bars:
            return max(self.bars)
        return 0 if self.period != MINI else int((time.time() - MINI_DAYS * 86400) * 1000)


class Viewer:
    """One window: its series, and a thread that sends it what is new (a slow window holds up no
    other)."""

    def __init__(self, hub, send):
        self.hub, self.send = hub, send
        self.keys, self.pending = set(), {}  # pending: key -> times changed, or None: every bar
        self.wake, self.gone = threading.Event(), False
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while True:
            self.wake.wait()
            self.wake.clear()
            with self.hub.lock:
                if self.gone:
                    return
                todo, self.pending = self.pending, {}
                msgs = []
                for key, ts in todo.items():
                    bars = self.hub.series[key].bars
                    rows = [[t, *bars[t]] for t in sorted(bars if ts is None else ts)]
                    if rows:
                        msgs.append({"op": "bars", "key": key, "reset": ts is None, "bars": rows})
                msgs.append({"op": "feed", "series": {k: self.hub.status(k) for k in self.keys}})
            for m in msgs:
                self.send(m)
            time.sleep(SEND_EVERY)


class Line:
    """One connection and the series on it."""

    def __init__(self, hub):
        self.hub = hub
        self.keys, self.sent = set(), set()  # its series; those the server has been asked for
        self.wake = asyncio.Event()          # keys changed (set on the loop's thread)
        self.seen, self.error = 0.0, None    # time.time() of its last sign of life; why it is down

    async def run(self):
        wait = Backoff()
        while not self.done():
            worked = False
            try:
                async with dxlink.connect(FIELDS) as ws:
                    worked = True
                    await self.listen(ws)
                    return
            except Exception as e:
                self.error = why(e)
                if worked:  # (it worked until now: again at once)
                    wait.ok()
                else:
                    wait.failed(e)
            self.hub.tell(self)
            while wait.left() and self.keys:
                await asyncio.sleep(min(0.25, wait.left()))

    def done(self):
        """Without any series left it closes."""
        with self.hub.lock:
            if not self.keys and self in self.hub.lines:
                self.hub.lines.remove(self)
            return not self.keys

    async def listen(self, ws):
        self.sent = set()
        await self.ask(ws, reset=True)
        pulse, beat = Pulse(ws), time.time()
        self.seen, self.error = pulse.seen, None
        self.hub.tell(self)
        get, change = asyncio.ensure_future(ws.recv()), asyncio.ensure_future(self.wake.wait())
        try:
            while True:
                await asyncio.wait({get, change}, timeout=PACE / 4, return_when=asyncio.FIRST_COMPLETED)
                if change.done():
                    self.wake.clear()
                    change = asyncio.ensure_future(self.wake.wait())
                    if self.done():
                        return
                    await self.ask(ws)
                m = None
                if get.done():
                    m = dxlink.parse(get.result())
                    get = asyncio.ensure_future(ws.recv())
                alive = await pulse.check(heard=m is not None)
                self.seen = pulse.seen
                if m and m.get("type") == "FEED_DATA":
                    self.hub.take(self, dxlink.decode(m["data"], FIELDS))
                elif alive:
                    self.hub.tell(self)
                if age(beat) >= CHECK / 3:
                    beat = time.time()
                    await dxlink.keepalive(ws)
        finally:
            get.cancel()
            change.cancel()

    async def ask(self, ws, reset=False):
        """Bring the server's subscriptions in line with keys: first what goes, then what comes."""
        with self.hub.lock:
            gone, new = self.sent - self.keys, self.keys - self.sent
            self.sent = set(self.keys)
            series = {k: self.hub.series[k] for k in new}
            left = {s.symbol for k, s in self.hub.series.items() if k in self.keys and s.period != MINI}
            add = [{"type": "Candle", "symbol": k, "fromTime": s.start()} for k, s in series.items()]
        add += [{"type": "Profile", "symbol": s} for s in {s.symbol for s in series.values() if s.period != MINI}]
        drop = [{"type": "Candle", "symbol": k} for k in gone]
        drop += [{"type": "Profile", "symbol": s} for s in {k.partition("{")[0] for k in gone if not k.endswith(f"{{={MINI}}}")}
                 - left]
        if drop:
            await dxlink.unsubscribe(ws, drop)
        if add or reset:
            await dxlink.subscribe(ws, add, reset=reset)


class Candles:
    def __init__(self):
        self.lock = threading.RLock()
        self.series, self.lines, self.viewers = {}, [], {}
        self.halts = {}  # symbol -> [since (ms) or None, [(start, end) ms]]: halts seen live
        self.loop, self.n = None, 0

    # ---- the windows' side ----
    def want(self, owner, series, send):
        """owner shows these [(symbol, period)] now, and nothing else; send(message): to it."""
        with self.lock:
            v = self.viewers.get(owner)
            if v is None:
                v = self.viewers[owner] = Viewer(self, send)
            keys = {name(*x): x for x in map(tuple, series)}
            new = keys.keys() - v.keys
            v.keys = set(keys)
            v.pending = {k: ts for k, ts in v.pending.items() if k in keys}
            for k in keys:
                if k not in self.series:
                    self.n += 1
                    self.series[k] = Series(*keys[k], self.n)
                if k in new:
                    v.pending[k] = None
            self._settle()
            v.wake.set()

    def drop(self, owner):
        with self.lock:
            v = self.viewers.pop(owner, None)
            if v:
                v.gone = True
                v.wake.set()
                self._settle()

    def status(self, key):
        s = self.series[key]
        return {"seen": int(s.line.seen * 1000) if s.line else 0, "error": s.line.error if s.line else FULL,
                "halt": self.halts.get(s.symbol) or [None, []]}

    # ---- which series are on which connection ----
    def _settle(self):
        """Drop the series nobody shows, then give those waiting a place. (lock held)"""
        shown = set().union(*(v.keys for v in self.viewers.values()))
        changed = set()
        for k in [k for k in self.series if k not in shown]:
            s = self.series.pop(k)
            if s.line:
                s.line.keys.discard(k)
                changed.add(s.line)
        for sym in self.halts.keys() - {s.symbol for s in self.series.values()}:
            del self.halts[sym]
        waiting = [(s.period == MINI, s.order, k) for k, s in self.series.items() if s.line is None]
        for *_, k in sorted(waiting):
            line = next((x for x in self.lines if len(x.keys) < SERIES_MAX), None)
            if line is None:
                if len(self.lines) >= LINES_MAX:
                    break
                line = Line(self)
                self.lines.append(line)
                self._on_loop(lambda x=line: self._start(x))
            line.keys.add(k)
            self.series[k].line = line
            changed.add(line)
        for line in changed:
            self._on_loop(line.wake.set)

    def _on_loop(self, f):
        if self.loop is None:
            self.loop = asyncio.new_event_loop()
            threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.loop.call_soon_threadsafe(f)

    def _start(self, line):
        line.task = self.loop.create_task(line.run())

    # ---- the connections' side ----
    def tell(self, line):
        """The line was heard from, or lost: its windows get the feed message."""
        with self.lock:
            for v in self.viewers.values():
                if v.keys & line.keys:
                    v.wake.set()

    def take(self, line, events):
        with self.lock:
            names = {echo(k): k for k in line.keys}
            for ev in events:
                if ev["eventType"] == "Profile":
                    self._halt(ev["eventSymbol"], ev.get("tradingStatus") == "HALTED", int(line.seen * 1000))
                    continue
                key = names.get(ev["eventSymbol"]) or (ev["eventSymbol"] if ev["eventSymbol"] in line.keys else None)
                got = bar(ev) if key else None
                if got is None or self.series[key].bars.get(got[0]) == got[1]:
                    continue
                self.series[key].bars[got[0]] = got[1]
                for v in self.viewers.values():
                    if key in v.keys and v.pending.get(key, ()) is not None:
                        v.pending.setdefault(key, set()).add(got[0])
        self.tell(line)

    def _halt(self, symbol, on, now):
        h = self.halts.get(symbol)
        if on and (h is None or h[0] is None):
            self.halts[symbol] = [now, h[1] if h else []]
        elif not on and h and h[0] is not None:
            self.halts[symbol] = [None, [*h[1], (h[0], now)]]
