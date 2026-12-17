"""Quotes for the main session: every window's prices, the trade windows' bid / ask and auto mid's
book, all from one REST request a second for every symbol any window shows (100 per request,
tastytrade's limit); none while nothing is shown.

Every price has this one source: DXLink's stock quotes are Nasdaq's alone, also in regular hours
(measured 12/17: SPY's spread 1.98 cents against 1.52, the bid too low a third of the time), and a
second source for the rest would gain at most half a second.

Snapshots reads them; Books is the trade windows' and auto mid's view of it: token() / wait_new()
tell which book is the latest, and wait for the next (auto mid reacts to each).
"""
import threading
import time

from .api import why
from .timing import LATE, PACE, Backoff, age

REST_EVERY = PACE  # tastytrade's REST snapshot is taken once a second (updated-at 996-1000 ms apart, measured)
REST_RETRY = 0.15  # a read that got the old snapshot (too early) is retried once this much later
CHUNK = 100        # symbols per market-data request (tastytrade's limit)
POKE_GAP = 0.5     # s at least between reads when windows ask for other symbols (a chain scrolled)
SHOWN = ("bid", "ask", "last", "mark", "prev-close", "is-trading-halted", "volume", "open-interest",
         "volatility")  # what the windows use of a market-data item
MARGIN_UP, MARGIN_DOWN = 0.05, 0.0025  # the read's offset from the due time: up on a miss, down on a hit
                                       # (settles near the earliest read that gets the new snapshot, ~5% misses)
MARGIN_RANGE = (-0.3, 0.5)  # (this Mac's clock vs tastytrade's: measured ~0.1-0.2 s behind)


class Snapshots:
    """Every quote, from one request a second for all the symbols wanted: the books' (watch(): a
    trade window's or auto mid's symbol) and the windows' (want(owner, {QUOTE_KIND value:
    [symbols]})). Each read is on a thread of its own: one that gets no answer doesn't hold up
    the next, and the newest answer stands. After a failure: timing.Backoff.

    tastytrade publishes a quote on a 1 s grid, each symbol with its own offset (stocks nearly
    all at the same one, options each their own, measured), so the read is timed to one symbol, the
    lead: auto mid's, else the trade window's symbol asked for last. The others are up to 1 s
    older. updated-at is the slot of the last change, so slots fall at updated-at + k s; the read
    is due at the next slot + margin (wall clock against tastytrade's). A read that finds the
    lead unchanged is read again REST_RETRY later: new then, the first was early (margin up
    MARGIN_UP); unchanged again, the quote is quiet and isn't read twice again until it changes.
    New on schedule: margin down MARGIN_DOWN. So reads land just after the slot (measured: 0.2 s
    old on arrival, against 0.57 s untimed).

    Over 100 symbols: the books' and the first windows' in the first request; the rest in
    requests of their own, on another thread, so they don't hold up the next timed one."""

    def __init__(self, fetch=None):
        from . import orders
        self.fetch = fetch or (lambda pairs: orders.market_data(pairs))
        self.cond = threading.Condition()
        self.leads = {}   # symbol -> [inst, watchers, first, order asked]
        self.lists = {}   # owner -> [(kind, symbol)]
        self.asked = 0
        self.items = {}   # symbol -> its last market-data item (None: tastytrade has none)
        self.sent = {}    # symbol -> time.time() its last read was asked for
        self.reads = {}   # symbol -> reads so far
        self.since = {}   # symbol -> when late() first saw it wanted
        self.cycle = 0    # answers so far (wait_cycle())
        self.poked = False   # a symbol without a quote is wanted: read now
        self.slot = None     # the lead's timing: {"sym", "at", "slot", "retry", "quiet"}
        self.due = 0.0       # time.time() the next read is due
        self.last = 0.0      # time.time() the last one was sent
        self.wait_for = Backoff()  # nothing is read until it is over (after a failure)
        self.margin, self.error = 0.0, None
        self.rest_busy = False
        self.started = False

    # ---- what is wanted ----
    def _poke(self):  # (cond held)
        self.poked = True
        if not self.started:
            self.started = True
            threading.Thread(target=self.run, daemon=True).start()
        self.cond.notify_all()

    def watch(self, inst, first=False):
        """Keep inst's bid / ask (Books). first: time the reads to it (auto mid)."""
        with self.cond:
            self.asked += 1
            old = self.leads.get(inst.symbol)
            self.leads[inst.symbol] = [inst, (old[1] if old else 0) + 1, first or bool(old and old[2]), self.asked]
            self._poke()

    def unwatch(self, inst):
        with self.cond:
            e = self.leads.get(inst.symbol)
            if e:
                e[1] -= 1
                if e[1] <= 0:
                    del self.leads[inst.symbol]

    def want(self, owner, by_kind):
        """The symbols owner shows now ({QUOTE_KIND value: [symbols]}), in place of the last."""
        pairs = [(k, s) for k, syms in by_kind.items() for s in syms]
        with self.cond:
            self.lists[owner] = pairs
            if any(age(self.sent.get(s, float("-inf"))) > LATE for _, s in pairs):
                self._poke()

    def drop(self, owner):
        with self.cond:
            self.lists.pop(owner, None)

    def wanted(self):
        """([(kind, symbol)] wanted now, the books' first, the lead's first of all; the lead's
        symbol or None)."""
        from . import orders
        with self.cond:
            leads = sorted(self.leads.values(), key=lambda e: (not e[2], -e[3]))
            lists = [list(p) for p in self.lists.values()]
        leads = [e[0] for e in leads]
        pairs = dict.fromkeys([(orders.QUOTE_KIND[i.type], i.symbol) for i in leads] + [p for li in lists for p in li])
        return list(pairs), leads[0].symbol if leads else None

    # ---- reading ----
    def _next_slot(self, at, after):
        """The first slot (at + k s) whose due time lies after `after`."""
        k = max(1, int((after - self.margin - at) // REST_EVERY) + 1)
        return at + k * REST_EVERY

    def _schedule(self, lead, sent, got, timed):
        """When the next read is due, after one sent at `sent` and answered at `got`. timed: it was
        sent when due (one asked for in between says nothing about the margin)."""
        item = self.items.get(lead) if lead else None
        at = item and self._at(item)
        if at is None:
            self.slot, self.due = None, sent + REST_EVERY
            return
        s = self.slot if self.slot and self.slot["sym"] == lead else None
        if s is None or at > s["at"]:  # a change (or a new lead)
            if s and timed:
                if s["retry"] or at <= s["slot"] - REST_EVERY / 2:  # (the read before came too early)
                    self.margin = min(MARGIN_RANGE[1], self.margin + MARGIN_UP)
                else:
                    self.margin = max(MARGIN_RANGE[0], self.margin - MARGIN_DOWN)
            s = {"sym": lead, "at": at, "slot": self._next_slot(at, got), "retry": False, "quiet": False}
        elif not timed and not s["retry"]:
            s["slot"] = self._next_slot(at, got)
        elif not s["retry"] and not s["quiet"]:  # unchanged: early, or no change? once more
            s["retry"], self.slot, self.due = True, s, got + REST_RETRY
            return
        else:  # no change in that slot
            s.update(retry=False, quiet=True, slot=self._next_slot(at, got))
        self.slot, self.due = s, s["slot"] + self.margin

    @staticmethod
    def _at(item):
        from . import orders
        return orders.stamp(item)

    def _store(self, pairs, items, sent):
        by = {x["symbol"]: x for x in items}
        with self.cond:
            for _, s in pairs:
                if sent < self.sent.get(s, 0.0) <= time.time():  # (an answer overtaken by a later read's)
                    continue
                self.items[s], self.sent[s] = by.get(s), sent
                self.reads[s] = self.reads.get(s, 0) + 1
            self.cycle += 1
            self.cond.notify_all()

    def _rest(self, pairs):
        """The symbols past the first request's, on their own thread."""
        try:
            for i in range(0, len(pairs), CHUNK):
                sent = time.time()
                self._store(pairs[i:i + CHUNK], self.fetch(pairs[i:i + CHUNK]), sent)
        except Exception as e:  # (the windows dim meanwhile)
            self._failed(e)
        finally:
            self.rest_busy = False

    def _failed(self, e):
        with self.cond:
            self.error = why(e)
            self.wait_for.failed(e)
            self.due, self.slot = self.wait_for.until, None
            self.cond.notify_all()

    def step(self, pairs, lead, timed=True):
        """One round: read pairs (wanted()) and set when the next is due."""
        self.last = sent = time.time()
        self.due = sent + REST_EVERY  # (without an answer by then: the next one goes out all the same)
        if len(pairs) > CHUNK and not self.rest_busy:
            self.rest_busy = True
            threading.Thread(target=self._rest, args=(pairs[CHUNK:],), daemon=True).start()
        try:
            self._store(pairs[:CHUNK], self.fetch(pairs[:CHUNK]), sent)
        except Exception as e:
            self._failed(e)
            return
        with self.cond:
            self.error = None
            self.wait_for.ok()
            if self.last == sent:  # (else a later read is on its way: it sets the next)
                self._schedule(lead, sent, time.time(), timed)
                self.cond.notify_all()

    def run(self):
        """Read forever (daemon thread, started by the first symbol wanted)."""
        while True:
            pairs, lead = self.wanted()
            with self.cond:
                if not pairs:
                    self.poked = False
                    self.error = None
                    self.cond.wait(1.0)
                    continue
                now = time.time()
                hold = self.wait_for.left()
                if self.due - now > 2 * REST_EVERY and not hold:  # (the clock was set back)
                    self.due = now
                due = min(self.due, self.last + POKE_GAP) if self.poked else self.due
                if (left := max(due - now, hold)) > 0:
                    self.cond.wait(min(left, 1.0))
                    continue
                timed, self.poked = not self.poked, False
                self.last, self.due = now, now + REST_EVERY
            threading.Thread(target=self.step, args=(pairs, lead, timed), daemon=True).start()

    def late(self):
        """Why the quotes wanted are old (none read for LATE s), or None."""
        pairs, _ = self.wanted()
        with self.cond:
            now = time.time()
            self.since = {s: self.since.get(s, now) for _, s in pairs}
            old = any(age(max(self.sent.get(s, 0.0), t)) > LATE for s, t in self.since.items())
            return (self.error or f"no answer for {LATE:g} s") if old else None

    # ---- the books' side ----
    def get(self, inst):
        """inst's quote now (orders.Quote), read at most LATE s ago; waits up to LATE s for one,
        then raises."""
        from . import orders
        end = time.time() + LATE
        with self.cond:
            while True:
                sent = self.sent.get(inst.symbol)
                if sent is not None and age(sent) <= LATE:
                    item = self.items.get(inst.symbol)
                    if item is None:
                        raise LookupError(f"no quote for {inst.symbol}")
                    return orders.quote_of(item)
                left = end - time.time()
                if left <= 0:
                    raise OSError(self.error or "no quote")
                self.cond.wait(left)

    def latest(self, inst):
        """The last quote read, however old, or None (none, or a side missing)."""
        from . import orders
        with self.cond:
            item = self.items.get(inst.symbol)
        try:
            return orders.quote_of(item) if item else None
        except (KeyError, ArithmeticError):
            return None

    def at(self, inst):
        """The updated-at of inst's last quote: a new one, a new quote."""
        with self.cond:
            item = self.items.get(inst.symbol)
        return self._at(item) if item else None

    def wait(self, inst, at, timeout):
        """Wait up to timeout s for a quote of inst other than the one updated `at`."""
        end = time.time() + timeout
        with self.cond:
            while True:
                item = self.items.get(inst.symbol)
                left = end - time.time()
                if (self._at(item) if item else None) != at or left <= 0:
                    return
                self.cond.wait(left)

    def wait_read(self, inst, n, timeout):
        """Wait up to timeout s for the read after the n-th of inst (reads.get), changed or not."""
        end = time.time() + timeout
        with self.cond:
            while self.reads.get(inst.symbol, 0) <= n and (left := end - time.time()) > 0:
                self.cond.wait(left)

    # ---- the windows' side ----
    def wait_cycle(self, seen, timeout):
        """Wait up to timeout s for an answer after the seen-th; returns how many came so far."""
        with self.cond:
            if self.cycle == seen:
                self.cond.wait(timeout)
            return self.cycle

    def shown(self, owner):
        """{symbol: its quote (the SHOWN fields; None: tastytrade has none)} of everything owner
        wants, or None while any of it isn't there or is older than LATE (so a window never
        takes old quotes for new ones)."""
        with self.cond:
            pairs = self.lists.get(owner)
            if not pairs or any(age(self.sent.get(s, 0.0)) > LATE for _, s in pairs):
                return None
            return {s: (it := self.items.get(s)) and {k: it[k] for k in SHOWN if k in it} for _, s in pairs}


class Books:
    """The bid / ask of the symbols watched (trade windows, auto mid), from Snapshots."""

    def __init__(self, rest=None):
        self.rest = rest or Snapshots()

    def watch(self, inst, first=False):
        self.rest.watch(inst, first)

    def unwatch(self, inst):
        self.rest.unwatch(inst)

    def book(self, inst):
        """(bid, ask, bid size, ask size) now, at most LATE s old (Snapshots.get)."""
        return tuple(self.rest.get(inst))[:4]

    def latest(self, inst):
        """The last one read, without waiting (None: none yet)."""
        q = self.rest.latest(inst)
        return None if q is None else tuple(q)[:4]

    def token(self, inst):
        """Which quote is the latest (its updated-at)."""
        return self.rest.at(inst)

    def wait_new(self, inst, token, timeout):
        """Wait up to timeout s for a quote other than token's; returns the token now."""
        self.rest.wait(inst, token, timeout)
        return self.token(inst)
