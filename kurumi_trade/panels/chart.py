"""Chart panel: live candles from the tastytrade DXLink stream, drawn by the page on a canvas (static/panels/chart.js).

- Bars: the session streams every series once, whichever panels show it, and sends this one its history (the server's max, ~8000 bars) and then each change (candles.py). Here they become the series shown (Series: the bars, and flat ones where the trading hours had no trades); the page gets all of it when it (re)loads or a browser asks (its "hello"), then only the bars that changed.
- Top row: link group, symbol box (search suggestions), bar size, trade (a trade panel takes this symbol: the group's, else the ungrouped ones) and zoom at the right. A new chart is CELLS grid cells; narrower than the buttons need, they shrink.
- The page owns what follows the pointer: zoom, panning through history (trackpad), the crosshair, the → button back to the latest bars. Times are shown in the browser's time zone (daily and weekly bars: their UTC date).
- What is true is decided here: the symbol (a root: its front contract), the bars and fill bars, whether they are current (the feed heard from within LATE s), "no trades", the hours shaded as extended, the tick's decimals.
"""
import bisect
import threading
import time
from datetime import datetime
from decimal import Decimal

from .. import candles, orders
from ..api import ApiError, access_token, why
from ..market import (NY, Calendar, hours_of, load_holidays, price_decimals, resolve_symbol, symbol_kind,
                      tick_size)
from ..timing import LATE, PACE, Trouble, age
from .base import Panel
from .symbols import Box

PERIODS = ["1m", "5m", "15m", "1h", "1d"]
DEFAULT_PERIOD = "1m"  # every chart loads at this bar size (new, restored, refreshed): a bar size picked lives only while the chart runs, not in the layout
PMIN = {"1m": 1, "5m": 5, "15m": 15, "1h": 60, "1d": 1440}  # minutes per bar
TICK = 0.1        # s between looks at what changed (the page is sent bars at most 10x/sec)
DELTA_MAX = 500   # more changed bars than this (history coming in): the whole series is sent again
BATCH = 20        # more bars than this in one message from the session: history, taken in in one pass (Series.load)


class Series:
    """One symbol + bar size: its bars, and flat ones where a session had no trades."""

    def __init__(self, symbol, cal, period):
        self.symbol, self.cal, self.period = symbol, cal, period
        self.key = candles.name(symbol, period)  # (as the session's messages name it)
        self.bars, self.times = {}, []
        self.filled = set()  # times of flat fill bars (minutes with no trades)
        self.changed = set()  # times of the bars put or changed since the page was last sent them (Chart.push)
        self.step = PMIN[period] * 60_000 if PMIN[period] < 1440 else 0  # 0 = no filling

    def _put(self, t, bar):
        """Insert/replace a real bar, then keep no-trade gaps filled around it."""
        new = t not in self.bars
        if new:
            if not self.times or t > self.times[-1]:
                self.times.append(t)
            else:
                bisect.insort(self.times, t)
        self.filled.discard(t)  # a real trade replaces a fill bar
        self.bars[t] = bar
        self.changed.add(t)
        if not self.step:
            return
        i = bisect.bisect_left(self.times, t)
        if new and i > 0:  # gap between the previous bar and this one
            self._fill(self.times[i - 1], t)
        # fill bars after this one carry its close; then fill any gap to the next real bar
        c, j = bar[3], bisect.bisect_left(self.times, t) + 1
        while j < len(self.times) and self.times[j] in self.filled:
            self.bars[self.times[j]] = (c, c, c, c, 0.0)
            self.changed.add(self.times[j])
            j += 1
        if j < len(self.times):
            self._fill(self.times[j - 1], self.times[j])

    def _fill(self, a, b):
        """Flat bars (O=H=L=C = previous close, volume 0) for missing periods between a and b that fall inside the symbol's trading hours (hours.HOURS); outside them gaps."""
        if b - a <= self.step:
            return
        c, pmin = self.bars[a][3], PMIN[self.period]
        for x in range(a + self.step, b, self.step):
            if x not in self.bars and self.cal.in_session(x, pmin):
                bisect.insort(self.times, x)
                self.filled.add(x)
                self.bars[x] = (c, c, c, c, 0.0)
                self.changed.add(x)

    def load(self, rows):
        """Many bars at once ([(t, bar)]: history coming in), in one pass: the series update() would make of them bar by bar, in any order. Bar by bar an older part arriving after a newer one cost seconds (its first bar filled the whole gap up to the newer part flat, and each bar after it rewrote what was left of that fill: 2.6 s for 8000 bars in two parts, with every other panel waiting). The flat bars after the last real one (fill_to) come back at the next tick."""
        pmin = PMIN[self.period]
        real = {t: self.bars[t] for t in self.times if t not in self.filled}
        real.update(rows)
        ts = sorted(real)
        if self.cal.kind == "index" and self.step:  # (as update(): the close the feed sends again after hours is dropped)
            last = None
            for t in ts:
                if self.cal.resent(t, pmin, real[t][:4], last):
                    del real[t]
                else:
                    last = real[t][3]
            ts = sorted(real)
        self.bars, self.filled = real, set()
        if self.step:
            for a, b in zip(ts, ts[1:]):
                if b - a > self.step:
                    c = real[a][3]
                    for x in range(a + self.step, b, self.step):
                        if self.cal.in_session(x, pmin):
                            self.filled.add(x)
                            self.bars[x] = (c, c, c, c, 0.0)
        self.times = sorted(self.bars)
        self.changed = set(self.times)

    def fill_to(self, now):
        """Flat bars from the last bar up to the period of `now` (ms: the feed's last message, whose data covers everything before it) inside the symbol's trading hours; a trade arriving later replaces them. True if bars were added."""
        if not self.step or not self.times:
            return False
        cur = now - now % self.step
        if cur <= self.times[-1]:
            return False
        n = len(self.times)
        self._fill(self.times[-1], cur + self.step)
        return len(self.times) != n

    def update(self, t, bar):
        # a cash index outside its hours: the feed sends the close again (flat, no volume), dropped; a bar with another value is drawn (Calendar.resent)
        if self.step and self.cal.kind == "index":
            i = bisect.bisect_left(self.times, t)
            if self.cal.resent(t, PMIN[self.period], bar[:4], self.bars[self.times[i - 1]][3] if i else None):
                return
        self._put(t, bar)


def instrument(raw, current=None):
    """Typed symbol -> (streamer symbol, Calendar, tick decimals, tick size, link symbol); Nones if it resolves to `current`. The link symbol is what the panel shows and the group shares (options: orders.Instrument.link). Raises LookupError for unknown symbols. Blocking."""
    access = access_token()
    raw = raw.strip().upper()  # feed symbols are case-sensitive (upper case)
    opt = orders.option_instrument(raw)
    if opt is not None:  # tick tiers from its chain; futures options trade futures hours
        sym, name = opt.streamer, opt.link
        tick = min(step for _, step in opt.ticks) if opt.ticks else Decimal("0.01")
        kind = "future" if opt.type == "Future Option" else "option"
        dec = max(2, -tick.normalize().as_tuple().exponent)
        hours, stop = hours_of(sym, kind, access, opt)
    else:
        sym = name = resolve_symbol(raw, access)
        kind = symbol_kind(sym, access)
        tick = tick_size(sym, kind, access)
        dec = None if tick is None else max(0, -tick.normalize().as_tuple().exponent)
    if sym == current:
        return None, None, None, None, None
    if opt is None:
        hours, stop = hours_of(sym, kind, access)
    return sym, Calendar(kind, load_holidays(access), hours, stop), dec, tick, name


def is_extended(cal, t_ms, pmin):
    """True if an intraday bar lies entirely outside the US regular session of its date (9:30-16:00 ET, 13:00 on half days, none on weekends/holidays). A bar that overlaps the session at all (e.g. a 9:00 hourly bar) counts as regular."""
    reg = cal.regular(datetime.fromtimestamp(t_ms / 1000, NY).date())
    return reg is None or not (t_ms < reg[1] and t_ms + pmin * 60_000 > reg[0])


def word(busy, on, asked, complete, nall):
    """The placeholder where the bars will be while there are none: progress or empty (details on the board)."""
    return ("opening" if busy else "connecting" if not on and age(asked) > LATE else
            "no trades" if on and complete and not nall else "loading")


class Chart(Panel):
    CELLS = (7, 10)
    LEAST = (7, 7)  # the top row at its narrowest; 200 px or so of height

    def setup(self):
        raw = self.state.get("symbol") or "SPY"
        # the instrument shown: streamer symbol, its Calendar, tick decimals and size (None = by price), and the symbol shown and shared with the link group (instrument()); None until the first one is looked up
        self.sym = self.cal = self.dec = self.tick_size = self.name = None
        self.period = DEFAULT_PERIOD  # (a saved bar size is ignored)
        self.cur = None  # Series being shown
        self.lock = threading.Lock()  # the series: its bars come on the thread that reads them (on_bars)
        # the series shown: when it was asked for (s), up to when its bars are complete (ms: the feed's last sign of life), why there is no more, whether its history has all come (none and complete: it has never traded)
        self.net = {"asked": 0.0, "seen": 0, "error": None, "complete": False}
        self.words = None  # the symbol in words, for the title (open_symbol)
        self.opening, self.busy = 0, False  # symbols opened so far; one is being looked up
        # what the page has: gen names the Series object its bars are of (another: every bar is sent again), vid the symbol and bar size (another: the page's zoom and place in history start over)
        self.gen = self.vid = 0
        self.full_due = True  # the whole series is to be sent to every page (a new one, new holidays)
        self.hol_err = Trouble()  # (keep_holidays())
        self.title(raw.upper())
        self.box = Box(self, "box", "", self.open_symbol, size="chart")
        self.put("period", self.period)
        self.link.report(period=None)  # (drops a bar size saved before)
        threading.Thread(target=self.keep_holidays, daemon=True).start()
        self.box.pending(raw)
        self.open_symbol(raw)
        self.tick()

    def live(self):
        """Whether the bars are current: the feed was heard from within LATE s."""
        return age(self.net["seen"] / 1000) <= LATE

    # ---- the series ----
    def show(self):
        """Have the current series streamed (and no other)."""
        self.net.update(asked=time.time(), seen=0, error=None, complete=False)
        self.link.want_candles([(self.sym, self.cur.period)])

    def new_series(self):
        """Call with the lock held: an empty series of the symbol and bar size now; the page starts over."""
        self.cur = Series(self.sym, self.cal, self.period)
        self.gen, self.vid, self.full_due = self.gen + 1, self.vid + 1, True

    def on_bars(self, m):
        """The session's messages about the series shown (on the thread that reads them). "reset": every bar the session holds, so the series starts over from them (a new one for the page too)."""
        with self.lock:
            cur = self.cur
            if cur is None:
                return
            if m["op"] == "bars":
                if m["key"] == cur.key:
                    if m.get("reset") and cur.times:
                        cur = self.cur = Series(cur.symbol, cur.cal, cur.period)
                        self.gen, self.full_due = self.gen + 1, True
                    if len(m["bars"]) > BATCH:  # history: in one pass
                        cur.load([(t, tuple(bar)) for t, *bar in m["bars"]])
                    else:
                        for t, *bar in m["bars"]:
                            cur.update(t, tuple(bar))
            elif (f := m["series"].get(cur.key)):
                self.net["seen"], self.net["error"], self.net["complete"] = f["seen"], f["error"], f.get("complete", False)

    def switch(self, period):
        if period not in PERIODS or period == self.period:
            return
        self.period = period
        self.put("period", period)
        if self.sym is None:  # (the first symbol is still being looked up: it opens at this bar size)
            return
        with self.lock:
            self.new_series()
        self.show()

    def open_symbol(self, raw):
        """Look up a typed / picked symbol (on a thread of its own), then show it; the last one asked for counts."""
        self.opening = gen = self.opening + 1
        self.busy = True

        def work():
            got = self.until_answered(lambda: instrument(raw, self.sym), lambda: gen == self.opening,
                                      "symbol", f"opening {raw}")
            if got and got[4]:
                self.words = orders.spelled(got[4])  # the title's (an option or a futures contract in words), read here, off the panel's thread
            return got

        def done(got, e):
            if gen != self.opening:  # (another one picked meanwhile)
                return
            self.busy = False
            if e is not None:  # unknown symbol: the reason under the box
                self.box.failed((why(e) if isinstance(e, ApiError) else str(e)) or "not found")
                return
            if got is None or got[0] is None:  # (already showing it)
                self.box.show(self.name)
                return
            self.sym, self.cal, self.dec, self.tick_size, self.name = got
            with self.lock:
                self.new_series()
            self.show()
            # title + symbol box follow the current symbol
            self.title(orders.option_label(self.name) or (gen == self.opening and self.words) or self.name)
            self.box.show(self.name)
            self.link.report(symbol=self.name)  # the session syncs the link group
        self.work(work, done)

    def keep_holidays(self):
        """Keep the holiday lists current (thread; api.Reads asks tastytrade only once they are old)."""
        while True:
            time.sleep(PACE)
            if self.closed:
                return
            try:
                days = load_holidays(access_token())
                self.hol_err.set(None)
            except Exception as e:  # (the last ones stand)
                self.hol_err.set(why(e))
                continue
            cal = self.cal
            if cal is not None and cal.set_holidays(days):
                self.full_due = True  # (the hours shaded as extended may differ)

    # ---- the session and the page ----
    def on_session(self, m):
        """Apply a message from the session (group sync, external control)."""
        if m.get("op") != "set":
            return
        if m.get("period") in PERIODS:
            self.switch(m["period"])
        if m.get("symbol"):
            self.box.pending(m["symbol"])
            self.open_symbol(m["symbol"])

    def ev_period(self, m):
        self.switch(m.get("period"))  # (not saved)

    def ev_trade(self, m):
        """The trade button: a trade panel takes this chart's symbol: the group's, else the ungrouped ones; none: nothing opens."""
        if self.name:
            self.pick(self.name, sync=False, trade=True)

    def ev_hello(self, m):
        """A browser built its view: every bar, to that one only (the others have them: ~300 KB at 8000 bars). What changed since the last push goes to all of them first, so the one asking, which then gets everything, misses nothing and the others nothing either."""
        self.push()
        with self.lock:
            cur, gen, vid = self.cur, self.gen, self.vid
            b = [x for t in (cur.times if cur else []) for x in self.row(cur, t)]
            period = cur.period if cur else self.period
        self.emit("bars", to=m.get("from"), gen=gen, vid=vid, full=True, period=period, pmin=PMIN[period], b=b)

    def row(self, cur, t):
        """A bar as the page gets it: t (ms), open, high, low, close, volume, 1 if it lies in extended hours (shaded)."""
        pmin = PMIN[cur.period]
        return [t, *cur.bars[t], 1 if pmin < 1440 and is_extended(cur.cal, t, pmin) else 0]

    def push(self):
        """Send the page what it doesn't have: the whole series when it is another one (or asked for), else the bars that changed. Rows flat in one list, 7 numbers a bar (row())."""
        with self.lock:
            cur, gen, vid = self.cur, self.gen, self.vid
            if cur is None:
                times, full, self.full_due = [], self.full_due, False
            else:
                full = self.full_due or len(cur.changed) > DELTA_MAX
                times = cur.times if full else sorted(cur.changed)
                self.full_due = False
                cur.changed.clear()
            b = [x for t in times for x in self.row(cur, t)]
            period = cur.period if cur else self.period
        if full:
            self.emit("bars", gen=gen, vid=vid, full=True, period=period, pmin=PMIN[period], b=b)
        elif b:
            self.emit("bars", gen=gen, b=b)

    def tick(self):
        self.after(TICK, self.tick)  # rescheduled first so an error can't stop it
        on = self.live()
        late = self.cur is not None and not on and age(self.net["asked"]) > LATE
        self.link.health("feed", f"feed: {self.net['error'] or f'no answer for {LATE:g} s'}" if late else None)
        self.link.health("holidays", f"holidays: {self.hol_err.text()}" if self.hol_err.text() else None)
        # minutes passing without trades: flat bars up to now, only while the feed is live (a dropped or stalled feed isn't "no trades") (up to the feed's last message, not the clock: past it nothing says there were no trades)
        with self.lock:
            cur = self.cur
            if on and cur is not None:
                cur.fill_to(self.net["seen"])
            nall = len(cur.times) if cur else 0
            last = cur.bars[cur.times[-1]][3] if nall else None
        self.push()
        # live: the price is current (else the page draws it dim); word: the placeholder while there are no bars; dec: the decimals of every price in the frame; tick: the tick the crosshair's price goes to (None: stocks' 0.01 / 0.0001)
        self.put("status", {"live": on, "word": word(self.busy, on, self.net["asked"], self.net["complete"], nall) if self.cur or self.busy else "",
                            "dec": price_decimals(last, self.dec, self.cal.kind) if last is not None else 2 if self.dec is None else self.dec,
                            "tick": float(self.tick_size) if self.tick_size else None})


PANEL = Chart
