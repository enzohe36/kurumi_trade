"""The account in the main session: orders, positions, balances and watchlists, kept once and sent to the windows that show them.

Stream: tastytrade's account streamer (a websocket) pushes every order, position and balance change as a full object. While it is up, each of these is also read over REST every CHECK s, in case a push never came (a difference nobody pushed is written to data/stream_misses.log: what changed, no amounts). Net value is the known case: tastytrade recomputes it every few minutes without pushing it. Watchlists aren't pushed at all: read every CHECK s, and at once after an edit.

While the stream is down, orders, positions and balances are read every PACE s instead. Once it is back everything is read again (it doesn't resend what was missed). Without any answer for LATE s (to its pings: one every PACE s) the stream counts as down.

Each kind is read on a thread of its own (Job), so a slow answer holds up nothing else.
"""
import asyncio
import json
import os
import threading
import time
from datetime import datetime
from decimal import Decimal

import websockets

from . import orders
from .api import access_token, request, why
from .paths import DATA_DIR
from .timing import CHECK, LATE, PACE, Backoff, Pulse, age

BEAT = 2 * PACE  # s between our heartbeats: the least tastytrade takes (they keep the connection open)
URL = "wss://streamer.cert.tastyworks.com" if os.getenv("TT_SANDBOX") else "wss://streamer.tastyworks.com"
MISS_LOG = DATA_DIR / "stream_misses.log"


class Stream:
    """The account streamer's connection. on_event(type, object) for each push; on_up() once it is subscribed (every time), on_down() when it is lost. Connects when wanted() first holds and stays up from then on."""

    def __init__(self, on_event, on_up, on_down, wanted):
        self.on_event, self.on_up, self.on_down, self.wanted = on_event, on_up, on_down, wanted
        self.up, self.error = False, None
        self.seen = 0.0      # its last sign of life
        self.down_at = None  # when it was lost, or first wanted (None: up, or not wanted yet)
        self.again = False  # restart(): drop this connection for a new one

    def start(self):
        threading.Thread(target=lambda: asyncio.run(self._run()), daemon=True).start()

    def restart(self):
        """Reconnect now (after a sleep the connection is dead but doesn't know it yet)."""
        self.again = True

    async def _run(self):
        wait = Backoff()
        while True:
            if not self.wanted():
                await asyncio.sleep(0.1)  # (looked at often: a window that wants it shouldn't wait for this)
                continue
            self.again = was = False
            self.down_at = self.down_at or time.time()
            try:
                async with websockets.connect(URL, max_size=None, ping_interval=None, open_timeout=LATE,
                                              close_timeout=LATE) as ws:
                    await self._listen(ws)
            except Exception as e:
                self.error, was = why(e), self.up
                if not was:
                    wait.failed(e)
            if was:  # (it worked until now: again at once)
                wait.ok()
                self.up, self.down_at = False, time.time()
                self.on_down()
            while wait.left() and not self.again:
                await asyncio.sleep(min(0.5, wait.left()))

    async def _listen(self, ws):
        def msg(action, n, **k):  # (the token goes with every message: a renewed one each time)
            return json.dumps({"action": action, "auth-token": f"Bearer {access_token()}", "request-id": n, **k})
        await ws.send(msg("connect", 1, value=[orders.account()]))
        alive = Pulse(ws)
        beat = time.time()
        while True:
            try:
                m = json.loads(await asyncio.wait_for(ws.recv(), PACE / 4))
            except asyncio.TimeoutError:
                m = {}
            if self.again:
                raise ConnectionError("reconnecting")
            await alive.check(heard=bool(m))
            self.seen = alive.seen
            if m.get("status") == "error":
                raise ConnectionError(m.get("message") or "refused")
            if m.get("action") == "connect":
                self.up, self.error, self.down_at = True, None, None
                self.on_up()
            elif isinstance(m.get("data"), dict) and m.get("type"):
                self.on_event(m["type"], m["data"])
            if self.up and age(beat) >= BEAT:
                await ws.send(msg("heartbeat", 2))
                beat = time.time()


class Job:
    """One kind of data read over REST on a thread of its own, while wanted(): every every() s, and when soon() asks. One that fails (work() raises) is missing: read again after timing.Backoff's wait."""

    def __init__(self, work, wanted, every):
        self.work, self.wanted, self.every = work, wanted, every
        self.asked = False    # a read was asked for (soon())
        self.last = 0.0       # time.time() the last one started
        self.ok_at = 0.0      # time.time() the last one answered was asked for
        self.first = None     # time.time() of the first one
        self.wait = Backoff()
        self.error = None     # why the last read failed, None once one succeeds
        self.wake = threading.Event()

    def soon(self):
        self.asked = True
        self.wake.set()

    def step(self):
        """Read if one is due; returns the s to wait before looking again."""
        if not self.wanted():
            return 0.5
        left = 0.0 if self.asked or self.error else self.every() - age(self.last)
        left = max(left, self.wait.left())
        if left > 0:
            return min(0.5, left)  # (0.5: every() changes when the stream goes down)
        self.first = self.first or time.time()
        self.asked, self.last = False, time.time()  # (one asked for during the read stays)
        try:
            self.work()
            self.error, self.ok_at = None, self.last
            self.wait.ok()
        except Exception as e:
            self.error = why(e)
            self.wait.failed(e)
        return 0.0

    def run(self):
        while True:
            self.wake.clear()
            wait = self.step()
            if wait:
                self.wake.wait(wait)


def quantity(p):
    """A position's signed quantity (short < 0)."""
    q = Decimal(str(p.get("quantity") or 0))
    return -q if p.get("quantity-direction") == "Short" else q


class Account:
    """feed: the session's OrderFeed. wanted(name): whether a window (or auto mid) needs "orders", "account" (positions and balances) or "watchlists". on_change(): positions or balances changed (message()); on_lists(): the watchlists were read (lists); on_orders_age(): the orders held got old, or current again (orders_ok())."""

    def __init__(self, feed, wanted, on_change, on_lists, on_orders_age=lambda: None):
        self.on_orders_age = on_orders_age
        self.feed, self.wanted, self.on_change, self.on_lists = feed, wanted, on_change, on_lists
        self.positions = orders.Store(lambda p: (p["instrument-type"], p["symbol"]))
        self.balances = orders.Store(lambda b: "balances")
        self.since = float("inf")  # when the stream last came up (inf: it is down)
        self.read_at = {}  # kind -> when its last REST read was asked for
        self.lists = None  # {"items": the account's watchlists, "sent": when they were asked for}
        self.stream = Stream(self.event, self.came_up, self.went_down,
                             lambda: wanted("orders") or wanted("account"))

        def live():  # pushed (and checked), or read
            return CHECK if self.stream.up else PACE
        self.jobs = {
            "orders": Job(self.read_orders, lambda: wanted("orders"), live),
            "positions": Job(self.read_positions, lambda: wanted("account"), live),
            "balances": Job(self.read_balances, lambda: wanted("account"), live),
            "watchlists": Job(self.read_lists, lambda: wanted("watchlists"), lambda: CHECK)}

    def nudge(self):
        """A window just said what it wants: the reads look now, not at their next half second."""
        for j in self.jobs.values():
            j.wake.set()

    def start(self):
        threading.Thread(target=self.feed.run, daemon=True).start()
        for j in self.jobs.values():
            threading.Thread(target=j.run, daemon=True).start()
        self.stream.start()
        threading.Thread(target=self.watch_age, daemon=True).start()

    def watch_age(self):
        """Tell the windows when what they show gets old, and when it is current again."""
        was = None
        while True:
            now = (self.message()["ok"], self.orders_ok())
            if was is not None and now[0] != was[0]:
                self.on_change()
            if was is not None and now[1] != was[1]:
                self.on_orders_age()
            was = now
            time.sleep(PACE / 4)

    def orders_ok(self):
        return self.stream.up or not self.late("orders")

    def soon(self, *names):
        for n in names or self.jobs:
            self.jobs[n].soon()

    def restart(self):
        """After a sleep: a new stream, everything read again."""
        self.stream.restart()
        self.soon()

    # ---- the stream ----
    def came_up(self):  # (what changed before it was up isn't sent again)
        self.since = time.time()
        self.soon("orders", "positions", "balances")

    def went_down(self):
        self.since = float("inf")
        for n in ("orders", "positions", "balances"):  # (pushed until then)
            self.jobs[n].ok_at = max(self.jobs[n].ok_at, self.stream.seen)
        self.soon("orders", "positions", "balances")
        self.on_change()

    def event(self, kind, d):
        try:
            if kind == "Order":
                self.feed.push(d)
            elif kind == "CurrentPosition":
                if self.positions.push(d, gone=not quantity(d)):
                    self.on_change()
            elif kind == "AccountBalance":
                if self.balances.push(d):
                    self.on_change()
            elif kind == "ComplexOrder":  # (a bracket: its sides come as orders)
                self.soon("orders")
        except Exception as e:  # not understood: read it all instead
            print(f"account stream {kind}: {why(e)}", flush=True)
            self.soon("orders", "positions", "balances")

    # ---- REST ----
    def read_orders(self):
        t0 = time.time()
        missed = self.feed.refresh()
        if self.feed.error:
            raise self.feed.failure
        self.check("order", t0, missed, self.feed.store, lambda o: o and (
            o["status"], sum(Decimal(str(f["quantity"])) for lg in o["legs"] for f in lg.get("fills", []))),
            skip=lambda old, new: new is None and old["status"] in orders.DONE)  # (yesterday's)

    def read_positions(self):
        t0 = time.time()
        items = request("GET", f"/accounts/{orders.account()}/positions", access_token())["data"]["items"]
        missed = self.positions.answer([p for p in items if quantity(p)], t0)
        self.on_change()
        self.check("position", t0, missed, self.positions, lambda p: p and quantity(p))

    def read_balances(self):
        t0 = time.time()
        b = request("GET", f"/accounts/{orders.account()}/balances", access_token())["data"]["items"]
        b = next((x for x in b if x.get("currency") == "USD"), b[0])  # (one per currency)
        missed = self.balances.answer([b], t0)
        self.on_change()
        # (net value isn't compared: tastytrade recomputes it without a push, measured)
        self.check("balances", t0, missed, self.balances, lambda b: b and tuple(
            b.get(k) for k in ("cash-balance", "equity-buying-power", "derivative-buying-power")))

    def read_lists(self):
        sent = time.time()
        items = request("GET", "/watchlists", access_token())["data"]["items"]
        self.lists = {"items": items, "sent": sent}
        self.on_lists()

    def check(self, what, t0, changes, store, brief, skip=lambda old, new: False):
        """changes: [(key, was, is)] the REST read asked for at t0 brought. Those the stream should have pushed (it was up since before the read before) and still hasn't LATE s later are logged (what, not amounts)."""
        before, self.read_at[what] = self.read_at.get(what, 0.0), t0
        if before < self.since:
            return
        left = [(k, o, n) for k, o, n in changes or [] if brief(o) != brief(n) and not (o and skip(o, n))]
        if not left:
            return

        def late():
            for k, o, n in left:
                if store.pushed(k) < t0 - LATE:
                    text = f"{what} {k if what != 'balances' else ''}".strip()
                    if what == "order":
                        text += f": {o['status'] if o else 'unknown'} -> {n['status'] if n else 'gone'}"
                    self.log_miss(text)
        t = threading.Timer(LATE, late)
        t.daemon = True
        t.start()

    @staticmethod
    def log_miss(text):
        line = f"{datetime.now():%Y-%m-%d %H:%M:%S} {text}"
        print(f"account stream missed: {line}", flush=True)
        try:
            with open(MISS_LOG, "a") as f:
                f.write(line + "\n")
        except OSError:
            pass

    # ---- for the windows and the board ----
    def message(self):
        """What the portfolio and trade windows get: positions and balances (None: not loaded yet), ok False while they are old (no stream, and not read for LATE s)."""
        pos, bal = self.positions.list(), self.balances.list()
        ok = self.stream.up or not any(self.late(n) for n in ("positions", "balances"))
        return {"op": "account", "positions": pos, "balances": bal and bal[0], "ok": ok}

    def late(self, name):
        """Whether what is held of it is old: read every second, and not for LATE s; or, every minute, LATE s past that."""
        j = self.jobs[name]
        every = j.every()
        return age(j.ok_at or j.first or time.time()) > LATE + (every if every > PACE else 0.0)

    def problems(self):
        """{key: text} of what isn't working, for data some window wants."""
        out = {}
        for name, need in (("orders", "orders"), ("positions", "account"), ("balances", "account"),
                           ("watchlists", "watchlists")):
            if self.late(name) and self.wanted(need):
                out[name] = f"{name}: {self.jobs[name].error or f'no answer for {LATE:g} s'}"
        down = self.stream.down_at
        if down and age(down) > LATE and self.stream.error and self.stream.wanted():
            out["stream"] = f"account stream: {self.stream.error} (read every second meanwhile)"
        return out
