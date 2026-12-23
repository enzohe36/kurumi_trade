"""Mini charts panel: a block for every symbol of one of the account's tastytrade watchlists.

- Top bar: link-group chip and the list (dropdown of the account's watchlists, as the watchlist panel's, without its edits).
- Block per symbol, in the list's own order, laid out left to right, top to bottom (as many per row as fit, BLOCK_MIN_PX of chart at least, widened to fill the row; the blocks scroll vertically, a row of blocks at a time; the page lays them out, static/panels/minicharts.js, from the sizes sent here: `view`): a line chart of the symbol's 5m bars over the last WINDOW_S of clock time (no grid, no labels), and on its left the symbol, last and % change as in the watchlist (same quotes, same rules: futures roots follow their front contract, shown /NNQ with the month dim; "-" when unknown; "halted" in red).
- The line: closes only: each bar from the last close at its start to its close at its end, the current bar to now (its open only without a close before it). Intervals without a bar inside its trading hours (hours.HOURS, as the chart's) are flat (the last close); across closed hours the line breaks (a gap), and goes on from the last close at the reopening: to the first bar's close when the reopening trades (the gap's jump), else flat until the first trade. While the feed is live and the session open, the last close extends to the feed's last message (as the chart's fill bars); it never goes past that message. Scaled to the window's own high / low of the line. Green when the last is above the previous close, red below, gray equal or unknown; dim while the candle feed isn't live.
- Band: the typical size of the move from P0 by each moment of the window, as a cone: two dim lines at P0 x e^(+-sqrt(v(t))) from the window's start to now, P0 the price at the start (in closed hours the last close). v(t) = n(t) sigma5^2 + each gap's variance at its open: n(t) the 5m intervals of trading hours since the start; nothing of it through a gap, its two sides before and after joined by straight dashed lines, the band wider by the gap after it (cone). sigma5: 5m log returns over the last HV_DAYS trading days, previous-tick inside the trading hours (an interval without a trade a zero return); A gap's variance: sigma_open^2 + n_closed x sigma_closed^2 (Vol.gap_var), fit per symbol from its jumps (a close to the next open) against their closed intervals (fit_gaps), GAP_MIN of them at least. Fewer than HV_MIN returns: no band. The chart's scale takes the band in.
- Bars: the session streams each symbol's 5m bars once (candles.py: for the line and the band, from candles.MINI_DAYS ago) and sends them here (Panel.on_bars, on the thread that reads them).
- A block acts as a watchlist row: hover highlight, a click gives its symbol (a futures root: its contract) to the group and every ungrouped trade panel (none: nothing opens); dragged onto a chart, options or trade panel, that panel takes it.
- The view, in parts: `lists` (the dropdown), `view` (the blocks' order, or the placeholder in their place, and the sizes the page lays them out by), and per symbol `b:<symbol>` (its texts and their colors, the line's color, its last point and the scale: what a quote or a trade changes) and `l:<symbol>` (the window, the line up to its last point and the cone, in data coordinates: times in ms from the window's start, prices; the page maps them to its block's size, so a resize asks for nothing). The window slides with the clock in steps of SLIDE_S, so between steps a trade or a quote sends only the small part; a symbol no longer shown has its parts set to None.
"""
import math
import statistics
import threading
import time
from datetime import datetime, timedelta

from .. import candles, orders
from ..api import access_token, why
from ..market import NY, Calendar, hours_of, indexes, load_holidays
from ..timing import LATE, PACE, Trouble, age
from .base import Panel
from .watchlist import entries, list_fronts, quoted, row, with_roots

WINDOW_S = 6 * 3600     # the span each chart shows: the last 6 h
BAR_MS = 300_000        # 5m bars: the line and the band
TEXT_CHARS = 8          # symbol, last and % on the left of the chart (as the watchlist's last column)
LINES = 3               # text lines per block: its height
BLOCK_MIN_PX = 100      # least chart width
CHART_GAP = 2           # chars between the text and its chart
BLOCK_GAP = 3           # chars between blocks side by side
HV_DAYS = 20            # the band: 5m returns over the last 20 trading days
HV_MIN = 100            # fewer 5m returns than this: no band
P0_BACK_MS = 5 * 86400_000  # how far back P0 (the window's start price) is looked for: a long weekend
GAP_MIN = 3             # fewer gaps than this in the history: no gap variance
GAP_SPREAD = 1.5        # gaps whose longest is under this x the shortest: one length (a day-session option's nights), no per-interval part
GAP_BACK_MS = 5 * 86400_000  # how far back the close before a gap the window starts in is looked for: a long weekend
SLIDE_S = 5.0           # the window slides with the clock in steps of this
TICK = 0.2
DRAW_S = 1.0  # s between redraws at least: bars change many times a second across a list, and a redraw sorts every symbol's bars (measured: 4% of a core at every tick, on a server meant to have one)
SIZES = {"chars": TEXT_CHARS, "lines": LINES, "min": BLOCK_MIN_PX, "gap": CHART_GAP, "between": BLOCK_GAP}  # what the page lays the blocks out by


def streamer(e, fronts, insts):
    """The feed symbol of a list entry, or None (a root with no contract, an unknown symbol)."""
    s, kind = e["symbol"], e["instrument-type"]
    if s in fronts:
        return fronts[s].streamer if fronts[s] else None
    if kind == "Future":
        inst = insts.get(s)
        return inst.streamer if inst else None
    if kind == "Cryptocurrency":
        return s if ":" in s else s + ":CXTALP"
    if kind == "Equity Option":
        return orders.short_symbol(s)
    if kind == "Future Option":
        try:
            return orders.typed(kind, s).streamer
        except LookupError:
            return None
    return s


KINDS = {"Index": "index", "Cryptocurrency": "crypto", "Future": "future", "Future Option": "future",
         "Equity Option": "option"}


def calendar(e, feed_sym, insts, holidays, index=False):
    """The trading hours the line follows for an entry (gaps outside them): its row of hours.HOURS, as the chart's. index: the entry is an index whatever its type says (market.indexes: the account has SOX and XAU as "Equity", and as stocks they were flat through nights and weekends). Network: on the fetch thread."""
    kind = "index" if index else KINDS.get(e["instrument-type"], "equity")
    opt = None
    if e["instrument-type"] in ("Equity Option", "Future Option"):
        try:
            opt = orders.option_instrument(e["symbol"])
        except LookupError:  # not listed (expired): the kind's default hours
            return Calendar(kind, holidays)
    try:
        hours, stop = hours_of(feed_sym, kind, access_token(), opt)
    except LookupError:
        hours, stop = None, None
    return Calendar(kind, holidays, hours, stop)


def line_points(bars, cal, start, now, live_ms=None):
    """bars: sorted [(t, open, close)] -> segments [[(t_ms, price), ...]] of the line from start to now (the feed's last message at most), filled as the chart's bars (chart.Series._fill): closes only, as a line chart: a bar is (t, the last close) -> (end, close), so consecutive bars join close to close, and a bar that starts a stretch after a closed span (a trade at a reopening) starts at the close before it, the gap's jump its first stroke, as a stretch whose reopening didn't trade starts flat at that close; a bar's open (what happened inside it) is used only where there is no close before it; the bar across start is cut there (its price then on that way); between trades the last close, flat, through every stretch of trading hours (runs: across a closed span the line breaks and goes on flat from the reopening until the first trade), also from start when the last close is from before the window (bars back to P0_BACK_MS: a thin contract's last trade can be hours back, the band's P0 is that close). live_ms: the feed's last message while live: the last close extends there (nothing past it says there were no trades)."""
    segs, prev = [], None  # prev: (end, close) of the last bar, drawn or from before the window

    def flat(a, b, c):  # flat at c from a to b inside the trading hours
        for st, en in runs(cal, a, b):
            x0, x1 = max(st, a), min(en, b)
            if x1 <= x0:
                continue
            if segs and segs[-1][-1][0] == x0:
                segs[-1].append((x1, c))
            else:
                segs.append([(x0, c), (x1, c)])
    for t, o, c in bars:
        if cal.resent(t, 5, (o, c), prev and prev[1]):  # the close the feed sends again after an index's hours
            continue
        if t > now:
            break
        end = min(t + BAR_MS, now)
        if end <= start:
            prev = (end, c)
            continue
        if prev is not None and max(prev[0], start) < t:  # no trades in between
            flat(max(prev[0], start), t, prev[1])
        if segs and segs[-1][-1][0] == t:  # close to close
            segs[-1].append((end, c))
        else:
            if prev is not None:
                o = prev[1]  # closes only: a stretch starts at the last close (a trade at a reopening: the gap's jump is its first stroke); the open only without one
            if t < start:
                t, o = start, o + (c - o) * (start - t) / (end - t)
            segs.append([(t, o), (end, c)])
        prev = (end, c)
    if live_ms and prev is not None and min(live_ms, now) > max(prev[0], start):
        flat(max(prev[0], start), min(live_ms, now), prev[1])
    return segs


def runs(cal, a, b):
    """[(start, end)] ms of the trading hours overlapping [a, b): the calendar's blocks, those that touch joined (a stock's weekdays are one run), cut at the contract's stop. Between two runs the market is closed: a gap."""
    d0 = datetime.fromtimestamp(a / 1000, NY).date() - timedelta(days=2)
    blocks = sorted(x for k in range((datetime.fromtimestamp(b / 1000, NY).date() - d0).days + 3)
                    for x in cal.sessions(d0 + timedelta(days=k)))
    out = []
    for st, en in blocks:
        if cal.stop is not None:
            en = min(en, cal.stop)
        if en <= st:
            continue
        if out and st <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], en))
        else:
            out.append((st, en))
    return [(st, en) for st, en in out if en > a and st < b]


class Vol:
    """sigma5: the standard deviation of 5m log returns inside the trading hours. A gap's jump variance (gap_var): open2 + n x closed2, n its closed 5m intervals: open2 what every reopening carries however short the gap (the opening auction), closed2 what each closed interval adds."""

    def __init__(self, sigma5, open2=0.0, closed2=0.0):
        self.sigma5, self.open2, self.closed2 = sigma5, open2, closed2

    def gap_var(self, n):
        return self.open2 + n * self.closed2


def fit_gaps(gaps):
    """(open2, closed2) from [(n closed intervals, jump)]: least squares of jump^2 on n, both kept >= 0; gaps all about one length (the longest under GAP_SPREAD x the shortest: a day-session option's nights) can't tell them apart: (mean jump^2, 0). Fewer than GAP_MIN gaps: (0, 0)."""
    if len(gaps) < GAP_MIN:
        return 0.0, 0.0
    xs, ys = [n for n, _ in gaps], [j * j for _, j in gaps]
    my = sum(ys) / len(ys)
    if max(xs) < GAP_SPREAD * min(xs):
        return my, 0.0
    mx = sum(xs) / len(xs)
    b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sum((x - mx) ** 2 for x in xs)
    a = my - b * mx
    if b < 0:
        return my, 0.0
    if a < 0:
        return 0.0, sum(x * y for x, y in zip(xs, ys)) / sum(x * x for x in xs)
    return a, b


def five_min_vol(bars, cal, now=None, days=HV_DAYS):
    """The band's volatility from bars (sorted [(t, open, close)]) over the last `days` trading days (the date a run of trading hours ends on), or None with fewer than HV_MIN returns. Inside the hours the price is the last trade's (previous-tick): every 5m interval is a return, a zero one without a trade, before a run's first trade and after its last too; a trade in a run's first interval counts from its open, and the jump from the close before to that open is the gap's; without one the jump is zero, and the move counts in the interval of the first trade. The gaps' jumps against their closed intervals give open2 and closed2 (fit_gaps). Complete intervals up to now only."""
    if not bars:
        return None
    now = int(now if now is not None else bars[-1][0] + BAR_MS)
    at = {t: (o, c) for t, o, c in bars}
    rets, gaps, last, prev_end = [], [], None, None  # (date, r), (date, n closed, jump), the last close, the run before's end
    for st, en in runs(cal, bars[0][0], now):
        day = datetime.fromtimestamp((en - 1) / 1000, NY).date()
        opening = True  # the run's first interval: a trade there opens the run, its open the gap's end
        for x in range(st - st % BAR_MS, min(en, now), BAR_MS):
            if not (st <= x + BAR_MS // 2 < en) or x + BAR_MS > now:
                continue
            got = at.get(x)
            if opening and last is not None and prev_end is not None:  # no trade at the open: the price there is the close before
                gaps.append((day, (st - prev_end) / BAR_MS, math.log(got[0] / last) if got and got[0] > 0 else 0.0))
            if got and got[0] > 0 and got[1] > 0:
                o, c = got
                rets.append((day, math.log(c / (o if opening or last is None else last))))
                last = c
            elif last is not None:
                rets.append((day, 0.0))
            opening = False
        prev_end = en
    keep = set(sorted({d for d, _ in rets})[-days:])
    r = [x for d, x in rets if d in keep]
    if len(r) < HV_MIN:
        return None
    return Vol(statistics.stdev(r), *fit_gaps([(n, j) for d, n, j in gaps if d in keep]))


def cone(vol, cal, p0, start, now):
    """The band: one [(t, low, high)] per stretch of trading hours from start to now, P0 x e^(-+sqrt(v(t))), v(t) the variance of the move from P0 by t, as the vol's equation has it: sigma5^2 per 5m of trading hours, and at each reopening the whole variance of the gap before it (Vol.gap_var: the opening jump and closed2 per closed 5m, from the close before, also one before the window). Nothing of the band itself is drawn through a gap (there is no price there to be inside a band): the page joins a stretch's end to the next one's start with two straight dashed lines, and the band goes on after the gap wider by it. A window that starts inside a gap: a first stretch of one point, P0 at the close before (a time before the window; P0 is that close), so the dashed lines run from there to the reopening as through any gap, and the window shows their part from its left edge on, already apart. A gap going on now: the same dashed lines, on their way from the band's end at the gap's start to where it will be at the reopening (the calendar's next run, looked for GAP_BACK_MS ahead; the gap's whole variance), cut at now: a last stretch of one point there; none when nothing reopens (a contract that stopped) or the window has no stretch of trading hours (closed all through: nothing to join). None without a vol or P0."""
    if vol is None or not p0:
        return None
    start, now = int(start), int(now)
    rs = runs(cal, start - GAP_BACK_MS, now + GAP_BACK_MS)  # (the run before the window: where a gap it starts in began; the one after now: where a gap going on ends)
    v, segs, closed_at = 0.0, [], None  # closed_at: the end of the run before (None: none known)
    for st, en in rs:
        if en <= start:
            closed_at = en
            continue
        if st >= now:
            break
        if st > start:  # a gap before this run, all or its end inside the window
            since = closed_at if closed_at is not None else start
            v += vol.gap_var((st - since) / BAR_MS)
            if not segs:
                segs.append([(since, p0, p0)])  # (before the window: the page cuts the dashed lines at its left edge)
        a, b = max(st, start), min(en, now)
        pts = [(t, v + vol.sigma5 ** 2 * (t - a) / BAR_MS) for t in list(range(a, b, BAR_MS)) + [b]]
        segs.append([(t, p0 * math.exp(-math.sqrt(x)), p0 * math.exp(math.sqrt(x))) for t, x in pts])
        v, closed_at = pts[-1][1], en
    nxt = next((st for st, _ in rs if st >= now), None)
    if nxt is not None and segs and len(segs[-1]) > 1 and closed_at < now:  # a gap going on now, after a stretch in the window
        x = v + vol.gap_var((nxt - closed_at) / BAR_MS)
        k = (now - closed_at) / (nxt - closed_at)  # how far along the straight lines now is
        _, lo, hi = segs[-1][-1]
        segs.append([(now, lo + (p0 * math.exp(-math.sqrt(x)) - lo) * k, hi + (p0 * math.exp(math.sqrt(x)) - hi) * k)])
    return segs


def price_at(bars, start):
    """The price at start: inside a bar, on its way from the close before (none: its open) to its close, as the line draws it; else the last close before it (closed hours); None without one. bars: sorted [(t, open, close)]."""
    p = None
    for t, o, c in bars:
        if t >= start:
            break
        p = c if t + BAR_MS <= start else (o if p is None else p) + (c - (o if p is None else p)) * (start - t) / BAR_MS
    return p


def sig(p):
    """A price for the page: 8 significant digits (a cut bar's or the cone's would be 17 long)."""
    return float(f"{p:.8g}")


class Feed:
    """The 5m candles (the line and the band) of the list's symbols, as the session sends them; want(series): asks the session for them (Link.want_candles); on_data(soon): something changed; soon: a series' state did (its history all here, live or not), which is drawn at once."""

    def __init__(self, want, on_data=lambda soon: None):
        self.want_candles, self.on_data = want, on_data
        self.lock = threading.Lock()
        self.bars = {}      # streamer symbol -> {t: (open, close)}
        self.want = set()
        self.since = {}     # symbol -> time.time() it was asked for
        self.seen = {}      # symbol -> up to when its bars are complete (ms)
        self.errors = {}    # symbol -> why there is no more, or None
        self.complete = set()  # symbols whose history has all come since they were asked for (candles.py)

    def set_symbols(self, syms):
        syms = set(syms)
        with self.lock:
            if syms == self.want:
                return
            self.want, now = syms, time.time()
            self.since = {s: self.since.get(s, now) for s in syms}
            for d in (self.bars, self.seen, self.errors):
                for s in d.keys() - syms:
                    del d[s]
            self.complete &= syms
        self.want_candles([(s, candles.MINI) for s in syms], candles.MINI_DAYS)

    def take(self, m):
        """A message of the session's (Link.want_candles), on the thread that read it."""
        soon = m["op"] != "bars"
        with self.lock:
            if m["op"] == "bars":
                s = m["key"].partition("{")[0]
                if s not in self.want:
                    return
                b = {} if m["reset"] else self.bars.setdefault(s, {})
                b.update({t: (o, c) for t, o, _, _, c, _ in m["bars"]})
                self.bars[s] = b
            else:
                was = ({s: self._live(s) for s in self.want}, set(self.complete))
                for k, f in m["series"].items():
                    s = k.partition("{")[0]
                    if s in self.want:
                        self.seen[s], self.errors[s] = f["seen"], f["error"]
                        (self.complete.add if f.get("complete") else self.complete.discard)(s)
                if was == ({s: self._live(s) for s in self.want}, self.complete):
                    return
        self.on_data(soon)

    def _live(self, sym):
        return age(self.seen.get(sym, 0) / 1000) <= LATE

    def live(self, sym):
        """Whether sym's bars are current: the feed was heard from within LATE s."""
        with self.lock:
            return self._live(sym)

    def problem(self):
        """Why some symbol's bars are old, or None."""
        with self.lock:
            for s in sorted(self.want):
                if not self._live(s) and age(self.since[s]) > LATE:
                    return self.errors.get(s) or f"no answer for {LATE:g} s"

    def series(self, sym, start=0):
        """[(t, open, close)] of sym from start - 1 bar, sorted (bars older than candles.MINI_DAYS dropped)."""
        with self.lock:
            b = self.bars.get(sym) or {}
            old = (time.time() - candles.MINI_DAYS * 86400) * 1000
            for t in [t for t in b if t < old]:
                del b[t]
            return sorted((t, o, c) for t, (o, c) in b.items() if t >= start - BAR_MS)

    def key(self, sym):
        """Changes when sym gets a new bar."""
        with self.lock:
            b = self.bars.get(sym)
            return (len(b), max(b)) if b else None


class MiniCharts(Panel):
    WANT = ("watchlists",)
    CELLS = (14, 14)
    LEAST = (4, 4)  # one block: BLOCK_MIN_PX of chart, the text and the gap left of it, the insets (186 px)

    def setup(self):
        self.title("mini charts")
        self.list = self.state.get("list")
        # filled by the threads, read by the panel's thread
        self.lists = None
        self.ents, self.shown = [], None  # the entries of list `shown` (the fetch thread's last pass)
        self.quotes, self.insts, self.fronts = {}, {}, {}
        self.feeds = {}             # symbol -> (streamer symbol, Calendar)
        self.hv = {}                # streamer symbol -> (Feed.key, Vol or None): the band
        self.ok_at, self.err = None, Trouble()
        self.holidays = None
        self.wake = threading.Event()
        self.items = {}             # the session's last quotes (symbol -> market-data fields)
        self.dirty = True
        self.stale = False          # the quotes are old: last and % dim (the board says why)
        self.soon = False           # the next draw doesn't wait for DRAW_S: what is shown changed (a list, its symbols, a series all here), not just a price
        self.feed, self.was_live = Feed(self.link.want_candles, self.on_data), set()
        self.frame = None           # (start, now) ms of the window drawn, stepped every SLIDE_S
        self.drawn = set()          # the symbols whose parts are out
        threading.Thread(target=self.fetch_loop, daemon=True).start()
        self.tick()

    def cleanup(self):
        self.wake.set()

    def on_bars(self, m):
        self.feed.take(m)

    def on_data(self, soon):
        """The feed's (on the thread that read it): new bars, or (soon) a series' state: drawn at once, and the fetch thread woken for its band."""
        self.dirty = True
        if soon:
            self.soon = True
            self.wake.set()

    def current(self):
        wl = next((w for w in self.lists or [] if w["name"] == self.list), None)
        return entries(wl) if wl else []

    # ---- data (thread) ----
    def fetch_loop(self):
        while not self.closed:
            try:
                name, ents = (self.list if self.lists is not None else None), self.current()  # (no lists yet: nothing is shown, "loading", not an empty list's "no symbols")
                fronts = list_fronts(ents, self.insts)
                self.link.want_quotes(quoted(ents, fronts))
                days = load_holidays(access_token())
                if days != self.holidays:
                    self.holidays, self.feeds = days, {}
                feeds = {}
                new = [e["symbol"] for e in ents if e["instrument-type"] == "Equity" and e["symbol"] not in self.feeds]
                idx = indexes(new, access_token()) if new else set()  # (one request for the list's new stocks, not one each)
                for e in ents:
                    s = streamer(e, fronts, self.insts)
                    if s:
                        old = self.feeds.get(e["symbol"])
                        feeds[e["symbol"]] = old if old and old[0] == s else (
                            s, calendar(e, s, self.insts, self.holidays, e["symbol"] in idx))
                self.feed.set_symbols(s for s, _ in feeds.values())
                if (ents, name, fronts, set(feeds)) != (self.ents, self.shown, self.fronts, set(self.feeds)):
                    self.soon = True
                self.ents, self.shown, self.fronts, self.feeds = ents, name, fronts, feeds
                for s, cal in feeds.values():  # the band's sigma, again with every new 5m bar; only from a history that has all come (while it loads: none yet, or the one it had)
                    key = self.feed.key(s)
                    if self.hv.get(s, (None,))[0] != key and s in self.feed.complete:
                        self.hv[s] = (key, five_min_vol(self.feed.series(s), cal, time.time() * 1000))
                self.err.set(None)
            except Exception as e:  # network / API: keep the last values, show the failure
                self.err.set(why(e))
            self.dirty = True
            self.wake.wait(PACE)
            self.wake.clear()

    # ---- the view ----
    def draw(self):
        names = [x["name"] for x in self.lists or []]
        self.put("lists", {"names": names, "list": self.list})
        ents, word = [], None
        if self.lists is None:
            word = "loading"
        elif self.list not in names:
            word = "no watchlists" if not names else "pick a list"
        else:
            ents = self.ents if self.ents and self.list == self.shown else []
            if not ents:
                word = "no symbols" if not self.err.error and self.list == self.shown else "loading"
        now = int(time.time() * 1000)
        if self.frame is None or not 0 <= now - self.frame[1] < SLIDE_S * 1000:  # the window slides with the clock
            self.frame = (now - WINDOW_S * 1000, now)
        start, upto = self.frame
        out = {}
        for e in ents:
            sym = e["symbol"]
            cells, chg, halted = row(e, self.quotes.get(sym), self.insts.get(sym))
            color = "fg" if not chg else "up" if chg > 0 else "dn"
            f = self.fronts.get(sym)
            name, tail = cells[0], ""
            if f and f.symbol.startswith(name) and len(f.symbol) <= TEXT_CHARS:  # a root: /NNQ, then Z6 dim
                tail = f.symbol[len(name):]
            pct_fg = "dn" if halted or (chg is not None and chg < 0) else "up" if chg else "fg"
            b = {"c": [name, tail, cells[1], cells[2]], "fg": ["dim", "dim"] if self.stale else ["fg", pct_fg],
                 "s": f.symbol if f else sym}
            more, line = self.chart(sym, color, start, upto, now)
            out[sym] = ({**b, **more}, line)
        for sym in self.drawn - set(out):  # no longer shown: the page drops them
            self.put("b:" + sym, None)
            self.put("l:" + sym, None)
        for sym, (b, line) in out.items():  # (before the order that names them)
            self.put("l:" + sym, line)
            self.put("b:" + sym, b)
        self.drawn = set(out)
        self.put("view", {"word": word, "order": [e["symbol"] for e in ents], **SIZES})

    def chart(self, sym, color, start, upto, now):
        """A block's chart for the window start .. upto (ms), at `now` (the step's time or up to SLIDE_S later: a new bar shows at once): (what goes into its `b:` part, its `l:` part). No feed symbol: nothing. No line: the word in its place. Else `line` (its color: by the % change, dim while its bars aren't live), `end` (its last point: [ms, price]), `lo` / `hi` (the scale: the line's and the band's), and the `l:` part: `start`, `now` (the window), `segs` (the line without that last point, each segment [ms from start, price, ...]) and `cone` ([ms from start, low, high, ...] or None)."""
        fd = self.feeds.get(sym)
        if not fd:
            return {}, None
        s, cal = fd
        live = self.feed.live(s)
        seen = self.feed.seen.get(s) or now  # (a feed that stopped: no line past its last sign of life)
        bars = self.feed.series(s, start - P0_BACK_MS)
        segs = line_points(bars, cal, start, min(now, seen), seen if live else None)
        if not segs:
            empty = live and s in self.feed.complete  # its history has all come: no trade in the window
            return {"word": "no trades" if empty else "loading"}, None
        segs = [[(int(t - start), sig(p)) for t, p in seg] for seg in segs]
        vol = self.hv.get(s, (None, None))[1]
        bd = cone(vol, cal, price_at(bars, start), start, upto) if vol else None
        # the band's stretches as [t, low, high, ...] each, times from the window's start
        bd = {"segs": [[v for t, lo, hi in seg for v in (int(t - start), sig(lo), sig(hi))] for seg in bd]} if bd else None
        ps = [p for seg in segs for _, p in seg] + [p for seg in (bd["segs"] if bd else []) for p in seg[1::3] + seg[2::3]]  # the scale takes the band in
        end = segs[-1].pop()
        return ({"line": color if live else "dim", "end": [end[0] + start, end[1]], "lo": min(ps), "hi": max(ps)},
                {"start": start, "now": upto, "segs": [[v for pt in seg for v in pt] for seg in segs], "cone": bd})

    def ev_row(self, m):
        """A block click, as a watchlist row's: the group takes the symbol, and every ungrouped trade panel (none: nothing opens)."""
        sym = m.get("k")
        if any(e["symbol"] == sym for e in self.ents):
            f = self.fronts.get(sym)
            self.pick(f.symbol if f else sym, trade=True, free=True)  # a futures root: its contract

    def ev_list(self, m):
        if any(w["name"] == m.get("name") for w in self.lists or []):
            self.show_list(m["name"])

    def show_list(self, name):
        self.list = name
        self.link.report(list=name)
        self.wake.set()
        self.dirty = True

    # ---- the session ----
    def on_session(self, m):
        op = m.get("op")
        if op == "lists" and m["items"] != self.lists:  # (a symbol from the group: nothing to show)
            self.lists = m["items"]
            self.wake.set()
            self.dirty = True
        elif op == "quotes":
            self.items, self.ok_at = m["items"], time.time()

    def tick(self):
        link = self.link
        link.health("quotes", f"mini charts: {self.err.text()}" if self.err.text() else None)
        quotes = with_roots(self.items, self.fronts)
        if quotes != self.quotes:
            self.quotes, self.dirty = quotes, True
        stale = bool(self.err.text()) or bool(self.ok_at and link.quoted) and age(self.ok_at) > LATE
        if stale != self.stale:  # old quotes: dim
            self.stale, self.dirty = stale, True
        err = self.feed.problem()
        link.health("feed", f"mini charts candle feed: {err}" if err else None)
        live = {s for s, _ in list(self.feeds.values()) if self.feed.live(s)}
        if live != self.was_live:  # (its line dims, or is current again)
            self.was_live, self.dirty = live, True
        if self.list is None and self.lists:  # first run: the first list
            self.show_list(self.lists[0]["name"])
        now = time.time()
        # drawn once a second at most (the quotes come that often; every symbol's line is worked out again), at once when what is shown changed (soon: loading isn't held up), and as the window slides with the clock
        if self.frame is None or (self.dirty and (self.soon or now - getattr(self, "drawn_at", 0.0) >= DRAW_S)) or now * 1000 - self.frame[1] >= SLIDE_S * 1000:
            self.dirty, self.soon, self.drawn_at = False, False, now
            self.draw()
        self.after(TICK, self.tick)


PANEL = MiniCharts
