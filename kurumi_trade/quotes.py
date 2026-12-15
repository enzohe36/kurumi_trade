"""Bid / ask for the main session: the trade windows' quotes and auto mid's book.

Books picks the source per symbol: the live feed (QuoteFeed, DXLink) where orders.streamed()
trusts it and while it is live, else the REST quote (RestQuotes: tastytrade publishes it on a 1 s
grid, so it is read once per slot per symbol, the answer shared by everyone asking meanwhile).
Books.token() / wait_new(): which book is the latest, and waiting for the next (auto mid reacts
to each).

QuoteFeed: live bid / ask over one DXLink connection.

QuoteFeed.watch(streamer_symbol) subscribes; get(symbol) gives the latest (bid, ask, bid size,
ask size) while the feed is live, else None (the caller falls back to the REST snapshot); wait(symbol, seen, timeout)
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

REST_EVERY = 1.0  # tastytrade's REST snapshot is taken once a second (updated-at 996-1000 ms apart, measured)
REST_RETRY = 0.15  # a read that got the old snapshot (too early) is retried once this much later
MARGIN_UP, MARGIN_DOWN = 0.05, 0.0025  # the read's offset from the due time: up on a miss, down on a hit
                                       # (settles near the earliest read that gets the new snapshot, ~5% misses)
MARGIN_RANGE = (-0.3, 0.5)  # (this Mac's clock vs tastytrade's: measured ~0.1-0.2 s behind)
FEED_KEEPALIVE = 5  # DXLink keepalive timeout (s): the server sends one every 2.5 s or so (measured every 2 s)
SEND_KEEPALIVE = 2.0  # s between ours (the server closes the connection after FEED_KEEPALIVE without one)
FIELDS = {"Quote": ["eventType", "eventSymbol", "bidPrice", "askPrice", "bidSize", "askSize"]}
LIVE_S = 5.0  # no message for this long (the server's keepalives come every ~2 s): the feed isn't live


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
        self.quotes = {}    # symbol -> (bid, ask, bid size, ask size), since the current connection's snapshot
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
        """(bid, ask, bid size, ask size) Decimals from the live feed (a size None when missing:
        options before the open send NaN), or None (not live, no quote yet, one side missing)."""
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
                async with dxlink.connect(access_token(), FIELDS, FEED_KEEPALIVE) as ws:
                    with self.lock:  # (ws first: a watch() from now on subscribes by itself)
                        self.ws, self.seen = ws, time.monotonic()
                        syms = list(self.want)
                        self.quotes.clear()
                    if syms:
                        await dxlink.subscribe(ws, [{"type": "Quote", "symbol": s} for s in syms])
                    last_ka = time.monotonic()
                    while True:
                        try:
                            m = await dxlink.recv(ws, 1)
                        except asyncio.TimeoutError:
                            m = {}
                        else:
                            with self.lock:
                                self.seen = time.monotonic()
                        if time.monotonic() - last_ka > SEND_KEEPALIVE:
                            await dxlink.keepalive(ws)
                            last_ka = time.monotonic()
                        if m.get("type") != "FEED_DATA":
                            continue
                        with self.lock:
                            for ev in dxlink.decode(m["data"], FIELDS):
                                sym = ev.get("eventSymbol")
                                if sym in self.want:
                                    self.quotes[sym] = (_price(ev.get("bidPrice")), _price(ev.get("askPrice")),
                                                        _price(ev.get("bidSize")), _price(ev.get("askSize")))
                                    self.versions[sym] = self.versions.get(sym, 0) + 1
                            self.cond.notify_all()
            except Exception:  # reconnect on any failure; meanwhile get() is None (REST fallback)
                with self.lock:
                    self.ws = None
                    self.quotes.clear()
                await asyncio.sleep(3)


class RestQuotes:
    """The REST snapshot (orders.quote), read once per snapshot slot. tastytrade publishes the
    quote on a 1 s grid, and its updated-at is the slot of the last change (a quote that doesn't
    change keeps its updated-at: F after hours, measured), so slots fall at updated-at + k s. The
    next read is due at the next slot + margin (wall clock against tastytrade's times). A read that
    finds the quote unchanged is read again REST_RETRY later: new then, the first read was early
    (margin up MARGIN_UP); unchanged again, the quote didn't change in that slot (seen: the slot is
    known to hold no change). A new quote on schedule: margin down MARGIN_DOWN. So reads land just
    after the slot (measured: reads sent 0.15 s before the due time to 0.05 after mostly got it;
    this Mac's clock is ~0.1-0.2 s behind tastytrade's, so no fixed offset fits every machine). A
    caller asking before the next read is due gets the last answer (shared). No updated-at:
    REST_EVERY spacing.
    get() -> ((bid, ask, bid size, ask size), at): at the quote's updated-at (epoch s, tastytrade's
    clock). seen(inst): the latest slot known to be read (a change in it would show)."""

    margin = 0.0

    def __init__(self):
        self.lock = threading.Lock()
        self.locks = {}  # symbol -> its lock (one read at a time per symbol)
        self.last = {}   # symbol -> [quote, at, due (epoch s), slot read, retrying, seen slot]

    def due_in(self, inst):
        """Seconds until the next read of inst is due (0: now)."""
        hit = self.last.get(inst.symbol)
        return 0.0 if not hit else max(0.0, hit[2] - time.time())

    def seen(self, inst):
        hit = self.last.get(inst.symbol)
        return None if not hit else max(hit[1], hit[5])

    def _next_slot(self, at, after):
        """The first slot (at + k s) whose due time lies after `after`."""
        k = max(1, int((after - self.margin - at) // REST_EVERY) + 1) if REST_EVERY > 0 else 1
        return at + k * REST_EVERY

    def get(self, inst):
        from . import orders
        with self.lock:
            lk = self.locks.setdefault(inst.symbol, threading.Lock())
        with lk:
            hit = self.last.get(inst.symbol)
            if hit and time.time() < hit[2]:
                return hit[0], hit[1]
            q = orders.quote(inst)
            got = time.time()
            at = getattr(q, "at", None)
            q = tuple(q)[:4]
            cls = type(self)
            if at is None:  # (no time: once a second)
                self.last[inst.symbol] = [q, got, got + REST_EVERY, None, False, got]
                return q, got
            if hit is None:
                slot = self._next_slot(at, got)
                self.last[inst.symbol] = [q, at, slot + cls.margin, slot, False, at]
                return q, at
            _, old_at, _, slot, retrying, seen = hit
            if at > old_at:  # a change
                if retrying:  # (the first read of this slot came too early)
                    cls.margin = min(MARGIN_RANGE[1], cls.margin + MARGIN_UP)
                else:
                    cls.margin = max(MARGIN_RANGE[0], cls.margin - MARGIN_DOWN)
                nxt = self._next_slot(at, got)
                self.last[inst.symbol] = [q, at, nxt + cls.margin, nxt, False, max(seen, at)]
                return q, at
            if not retrying and slot is not None:  # unchanged: early, or no change? once more
                self.last[inst.symbol] = [hit[0], old_at, got + REST_RETRY, slot, True, seen]
                return hit[0], old_at
            # (unchanged twice: that slot held no change)
            seen = max(seen, slot) if slot is not None else seen
            nxt = self._next_slot(slot if slot is not None else old_at, got)
            self.last[inst.symbol] = [hit[0], old_at, nxt + cls.margin, nxt, False, seen]
            return hit[0], old_at


class Books:
    """Where a symbol's bid / ask comes from now: the live feed while orders.streamed(inst) and
    the feed is live with a quote for it, else the REST snapshot (RestQuotes)."""

    def __init__(self, feed=None, rest=None):
        self.feed, self.rest = feed, rest or RestQuotes()

    def watch(self, inst):
        if self.feed is not None:
            self.feed.watch(inst.streamer)

    def unwatch(self, inst):
        if self.feed is not None:
            self.feed.unwatch(inst.streamer)

    def _live(self, inst):
        from . import orders
        if self.feed is None or not orders.streamed(inst):
            return None
        return self.feed.get(inst.streamer)

    def book(self, inst):
        """(bid, ask, bid size, ask size) now, and its source: "live" or "rest"."""
        q = self._live(inst)
        if q is not None:
            return q, "live"
        return self.rest.get(inst)[0], "rest"

    def latest(self, inst):
        """The latest book without reading again: the live quote, else the last REST answer
        (None if none yet)."""
        q = self._live(inst)
        if q is not None:
            return q
        hit = self.rest.last.get(inst.symbol)
        return hit[0] if hit else None

    def token(self, inst):
        """Which book is the latest: ("live", update count) or ("rest", snapshot time)."""
        if self._live(inst) is not None:
            return ("live", self.feed.version(inst.streamer))
        hit = self.rest.last.get(inst.symbol)
        return ("rest", hit[1] if hit else None)

    def wait_new(self, inst, token, timeout):
        """Wait up to timeout s for a book newer than token (a live update, or the next REST
        snapshot, read when due); returns the token now."""
        if self._live(inst) is not None:
            if token[0] == "live":
                self.feed.wait(inst.streamer, token[1], timeout)
            return self.token(inst)
        wait = self.rest.due_in(inst)
        if wait > timeout:
            time.sleep(timeout)
            return self.token(inst)
        time.sleep(wait)
        self.rest.get(inst)
        return self.token(inst)

