"""Live bid / ask for the main session (auto mid), over one DXLink connection.

QuoteFeed.watch(streamer_symbol) subscribes; get(symbol) gives the latest (bid, ask) while the
feed is live, else None (the caller falls back to the REST snapshot); wait(symbol, seen, timeout)
returns as soon as a quote newer than `seen` (version()) arrives. Quote events come only
when the book changes, so a quiet book is not old: the feed counts as live while the connection
answers (any message, keepalives too, within LIVE_S). After a reconnect, symbols are subscribed
again and their quotes wait for the new snapshot (old ones are dropped, never served).
"""
import asyncio
import math
import threading
import time
from decimal import Decimal

from . import dxlink
from .api import access_token

FIELDS = {"Quote": ["eventType", "eventSymbol", "bidPrice", "askPrice", "bidSize", "askSize"]}
LIVE_S = 30.0  # no message for this long: the feed isn't live (the connection keepalive is 20 s)


def _price(v):
    if not isinstance(v, (int, float)) or math.isnan(v) or v <= 0:
        return None
    return Decimal(repr(v))


class QuoteFeed:
    def __init__(self):
        self.lock = threading.Lock()
        self.cond = threading.Condition(self.lock)  # notified on every quote update
        self.versions = {}  # symbol -> count of updates received
        self.want = {}      # symbol -> watchers (count)
        self.quotes = {}    # symbol -> (bid, ask), since the current connection's snapshot
        self.seen = 0.0     # monotonic time of the last message
        self.loop = self.ws = None
        self.started = False

    def watch(self, sym):
        with self.lock:
            self.want[sym] = self.want.get(sym, 0) + 1
            if not self.started:
                self.started = True
                threading.Thread(target=lambda: asyncio.run(self._run()), daemon=True).start()
            ws, loop = self.ws, self.loop
        if ws and loop:
            asyncio.run_coroutine_threadsafe(dxlink.subscribe(ws, [{"type": "Quote", "symbol": sym}], reset=False), loop)

    def unwatch(self, sym):
        with self.lock:
            n = self.want.get(sym, 0) - 1
            if n > 0:
                self.want[sym] = n
            else:
                self.want.pop(sym, None)
                self.quotes.pop(sym, None)

    def get(self, sym):
        """(bid, ask) Decimals from the live feed, or None (not live, no quote yet, one side missing)."""
        with self.lock:
            if self.ws is None or time.monotonic() - self.seen > LIVE_S:
                return None
            q = self.quotes.get(sym)
        return q if q and q[0] is not None and q[1] is not None else None

    def live(self):
        with self.lock:
            return self.ws is not None and time.monotonic() - self.seen <= LIVE_S

    def version(self, sym):
        """How many quote updates sym has had (compare with wait())."""
        with self.lock:
            return self.versions.get(sym, 0)

    def wait(self, sym, seen, timeout):
        """Block until sym has an update newer than version `seen`, or timeout s; returns the
        current version."""
        end = time.monotonic() + timeout
        with self.cond:
            while self.versions.get(sym, 0) == seen:
                left = end - time.monotonic()
                if left <= 0:
                    break
                self.cond.wait(left)
            return self.versions.get(sym, 0)

    async def _run(self):
        self.loop = asyncio.get_running_loop()
        while True:
            try:
                async with dxlink.connect(access_token(), FIELDS) as ws:
                    with self.lock:  # (ws first: a watch() from now on subscribes by itself)
                        self.ws, self.seen = ws, time.monotonic()
                        syms = list(self.want)
                        self.quotes.clear()
                    if syms:
                        await dxlink.subscribe(ws, [{"type": "Quote", "symbol": s} for s in syms])
                    last_ka = time.monotonic()
                    while True:
                        try:
                            m = await dxlink.recv(ws, 20)
                        except asyncio.TimeoutError:
                            m = {}
                        else:
                            with self.lock:
                                self.seen = time.monotonic()
                        if time.monotonic() - last_ka > 20:
                            await dxlink.keepalive(ws)
                            last_ka = time.monotonic()
                        if m.get("type") != "FEED_DATA":
                            continue
                        with self.lock:
                            for ev in dxlink.decode(m["data"], FIELDS):
                                sym = ev.get("eventSymbol")
                                if sym in self.want:
                                    self.quotes[sym] = (_price(ev.get("bidPrice")), _price(ev.get("askPrice")))
                                    self.versions[sym] = self.versions.get(sym, 0) + 1
                            self.cond.notify_all()
            except Exception:  # reconnect on any failure; meanwhile get() is None (REST fallback)
                with self.lock:
                    self.ws = None
                    self.quotes.clear()
                await asyncio.sleep(3)
