"""Mini charts widget: a block for every symbol of one of the account's tastytrade watchlists.

- Top bar: link-group chip and the list (dropdown of the account's watchlists, as the
  watchlist widget's, without its edits).
- Block per symbol, in the list's own order, laid out left to right, top to bottom (as many
  per row as fit, BLOCK_MIN_PX of chart at least, widened to fill the row; the canvas
  scrolls vertically, a row of blocks at a time): a line chart of the symbol's 5m bars over
  the last WINDOW_S of clock time (no grid, no labels), and on its left the symbol, last and
  % change as in the watchlist (same quotes, same rules: futures roots follow their front
  contract, shown /NNQ with the month dim; "-" when unknown; "halted" in red).
- The line: each bar from its open at its start to its close at its end, the current bar to now
  (consecutive bars join close to close). Intervals without a bar inside a session are flat (the
  last close);
  across closed hours, or a session that can't be told (unknown futures hours), the line
  breaks (a gap). While the feed is live and the session open, the last close extends to
  the feed's last message (as the chart's fill bars); it never goes past that message. Scaled to the window's own high / low
  of the line. Green when the last is above the previous close, red below, gray equal or
  unknown; dim while the candle feed isn't live.
- Band: two dim lines at P0 x e^(+-sigma_6h), P0 the line's first price (the chart's left edge):
  the typical size of a move over the window. sigma_6h = sigma_5m x sqrt(n): sigma_5m the
  standard deviation of the symbol's 5m log returns (close to close) over the last HV_DAYS
  trading days, only within sessions (returns across closed hours left out; a 5m interval
  without a trade inside a session a zero return, the close carried); n the window's 5m
  intervals inside a session (72 while open all 6 h). Fewer than HV_MIN returns: no band. The
  chart's scale takes the band in.
- Bars: the main session streams each symbol's 5m bars once (candles.py: for the line and the
  band, from candles.MINI_DAYS ago) and sends them here.
- A block acts as a watchlist row: hover highlight, a click gives its symbol (a futures root:
  its contract) to the group and every ungrouped trade window (none: nothing
  opens); dragged onto a chart, options or trade window, that window takes it.
"""
import math
import statistics
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from datetime import datetime

from .. import candles, orders, ui
from ..api import access_token, why
from ..timing import LATE, PACE, Trouble, age
from ..market import NY, Calendar, future_hours, index_hours, load_holidays
from ..ui import clip
from .base import Link, need_session, parse_args, setup_window
from .symbolbox import list_px
from .watchlist import entries, list_fronts, quoted, row, with_roots

WINDOW_S = 6 * 3600     # the span each chart shows: the last 6 h
BAR_MS = 300_000        # 5m bars: the line and the band
TEXT_CHARS = 8          # symbol, last and % on the left of the chart (as the watchlist's last column)
LINES = 3               # text lines per block: its height
BLOCK_MIN_PX = 100      # least chart width
CHART_GAP = 2           # chars between the text and its chart
BLOCK_GAP = 3           # chars between blocks side by side
PAD, SCROLL_PT = ui.TEXT_INSET - ui.MARGIN, 10.0
EMPTY_S = 10            # subscribed this long, feed live, no bar: "no trades"
HV_DAYS = 20            # the band: 5m returns over the last 20 trading days
HV_MIN = 100            # fewer 5m returns than this: no band
DEFAULT_CELLS = (14, 15)
link = None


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


def calendar(e, feed_sym, insts, holidays):
    """The sessions the line follows for an entry (gaps across closed hours)."""
    kind = e["instrument-type"]
    if kind == "Index":
        return Calendar("index", holidays, index_hours(feed_sym))
    if kind == "Cryptocurrency":
        return Calendar("crypto", holidays)
    if kind == "Future":
        return Calendar("future", holidays, future_hours(feed_sym))
    if kind == "Future Option":
        try:
            return Calendar("future", holidays, future_hours(orders.typed(kind, e["symbol"]).underlying))
        except (LookupError, AttributeError):
            return Calendar("future", holidays)  # hours unknown: only consecutive minutes join
    if kind == "Equity Option":
        return Calendar("option", holidays)
    return Calendar("equity", holidays)


def line_points(bars, cal, start, now, live_ms=None):
    """bars: sorted [(t, open, close)] -> segments [[(t_ms, price), ...]] of the line from start
    to now (the feed's last message at most). A bar: (t, open) -> (end, close), the one across
    start cut there (its price then on the way from open to close); a gap inside one session: flat at the last close;
    across a closed span (or hours unknown): a new segment. live_ms: the feed's last message
    while live: the last close extends there if its session is still open."""
    segs, prev = [], None
    for t, o, c in bars:
        if t + BAR_MS <= start or t > now:
            continue
        if cal.kind == "index" and not cal.in_session(t, 1):  # the close the feed re-sends after hours
            continue
        end = min(t + BAR_MS, now)
        if prev is not None and prev[0] == t:  # the next bar: close to close
            segs[-1].append((end, c))
        elif prev is not None and (s := cal.session_at(t)) is not None and s == cal.session_at(prev[0] - 1):
            segs[-1] += [(t, prev[1]), (end, c)]  # no trades in between, same session: flat
        else:
            if t < start:
                t, o = start, o + (c - o) * (start - t) / (end - t)
            segs.append([(t, o), (end, c)])
        prev = (end, c)
    if segs and live_ms and prev and live_ms > prev[0]:
        s = cal.session_at(min(live_ms, now) - 1)
        if s is not None and s == cal.session_at(prev[0] - 1):
            segs[-1].append((min(live_ms, now), prev[1]))
    return segs


def five_min_vol(bars, cal, days=HV_DAYS):
    """sigma of 5m log returns, close to close, within sessions over the last `days` trading
    days (the trade date a session ends on). bars: sorted [(t, close)]. A 5m interval without a
    trade inside a session is a zero return (the close carried); returns across closed hours are
    left out. None with fewer than HV_MIN returns."""
    rets, prev = [], None  # (session, return)
    for t, c in bars:
        ses = cal.session_at(t)
        if ses is None or not c > 0:
            continue
        if prev and prev[0] == ses:
            rets.append((ses, math.log(c / prev[2])))
            rets += [(ses, 0.0)] * max(0, round((t - prev[1]) / BAR_MS) - 1)
        prev = (ses, t, c)
    dates = sorted({datetime.fromtimestamp((ses[1] - 1) / 1000, NY).date() for ses, _ in rets})[-days:]
    keep = set(dates)
    r = [x for ses, x in rets if datetime.fromtimestamp((ses[1] - 1) / 1000, NY).date() in keep]
    return statistics.stdev(r) if len(r) >= HV_MIN else None


def session_intervals(cal, start, now):
    """5m intervals of [start, now) inside a session (72 for a 6 h window open throughout)."""
    return sum(1 for t in range(int(start), int(now), BAR_MS) if cal.session_at(t + BAR_MS // 2) is not None)


def band(segs, sigma, cal, start, now):
    """(low, high) of the band, or None: P0 x e^(-+sigma_5m x sqrt(n))."""
    if not segs or not sigma:
        return None
    n = session_intervals(cal, start, now)
    if not n:
        return None
    s, p0 = sigma * math.sqrt(n), segs[0][0][1]
    return p0 * math.exp(-s), p0 * math.exp(s)


class Feed:
    """The 5m candles (the line and the band) of the list's symbols, as the session sends them;
    on_data(): something changed."""

    def __init__(self, on_data=lambda: None):
        self.on_data = on_data
        self.lock = threading.Lock()
        self.bars = {}      # streamer symbol -> {t: (open, close)}
        self.want = set()
        self.since = {}     # symbol -> time.time() it was asked for
        self.seen = {}      # symbol -> up to when its bars are complete (ms)
        self.errors = {}    # symbol -> why there is no more, or None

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
        link.want_candles([(s, candles.MINI) for s in syms])

    def take(self, m):
        """A message of the session's (Link.want_candles)."""
        with self.lock:
            if m["op"] == "bars":
                s = m["key"].partition("{")[0]
                if s not in self.want:
                    return
                b = {} if m["reset"] else self.bars.setdefault(s, {})
                b.update({t: (o, c) for t, o, _, _, c, _ in m["bars"]})
                self.bars[s] = b
            else:
                was = {s: self._live(s) for s in self.want}
                for k, f in m["series"].items():
                    s = k.partition("{")[0]
                    if s in self.want:
                        self.seen[s], self.errors[s] = f["seen"], f["error"]
                if was == {s: self._live(s) for s in self.want}:
                    return
        self.on_data()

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
        """[(t, open, close)] of sym from start - 1 bar, sorted (bars older than candles.MINI_DAYS
        dropped)."""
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


class MiniCharts:
    def __init__(self, root, st, feed):
        self.root, self.font = root, ui.pick_font(12)
        root.configure(bg=ui.BG)
        fnt = tkfont.Font(font=self.font)
        self.cw, self.rh = fnt.measure("0"), fnt.metrics("linespace") + 4
        self.list = st.get("list")
        bar = tk.Frame(root, bg=ui.BG)
        bar.pack(fill="x", padx=ui.MARGIN, pady=(ui.MARGIN, 0))
        self.bar = bar
        self.gbtn = ui.GroupButton(bar, st.get("group"), self.set_group, self.font)
        self.gbtn.pack(side="left", padx=(0, ui.CHIP_SPACE))
        self.dd = ui.Dropdown(bar, self.font, [], self.list, self.show_list, hint="watchlist")
        self.dd.pack_propagate(False)
        self.dd.configure(width=list_px(root, self.font))  # as the watchlist's list box
        self.dd.pack(side="left", fill="y")
        tk.Frame(root, bg=ui.GRID, height=1).pack(fill="x", padx=ui.MARGIN, pady=(4, 0))
        self.text_w = TEXT_CHARS * self.cw
        self.block_h = LINES * self.rh
        self.row_h = self.block_h + self.rh // 2  # a row of blocks and the space under it
        root.minsize(BLOCK_MIN_PX + (CHART_GAP + TEXT_CHARS) * self.cw + 2 * (PAD + ui.MARGIN), ui.min_height(root))
        self.cv = tk.Canvas(root, bg=ui.BG, highlightthickness=0, width=400, height=240)
        self.cv.pack(fill="both", expand=True, padx=ui.MARGIN, pady=(4, ui.MARGIN))
        self.cv.bind("<Configure>", lambda e: self.draw())
        self.cv.bind("<MouseWheel>", self.on_scroll)
        self.carry = ui.Carry(self.cv, self.font, self.drop)
        self.top, self.pos, self.hover = 0, 0.0, None
        # filled by the threads, read by the Tk thread
        self.lists = None
        self.ents, self.shown = [], None  # the entries of list `shown` (the fetch thread's last pass)
        self.quotes, self.insts, self.fronts = {}, {}, {}
        self.feeds = {}             # symbol -> (streamer symbol, Calendar)
        self.hv = {}                # streamer symbol -> (Feed.key, sigma_5m or None): the band
        self.ok_at, self.err = None, Trouble()
        self.holidays = None
        self.wake = threading.Event()
        self.items = {}             # the session's last quotes (symbol -> market-data fields)
        self.dirty = True
        self.feed, self.was_live = feed, set()
        feed.on_data = lambda: setattr(self, "dirty", True)
        threading.Thread(target=self.fetch_loop, daemon=True).start()
        root.after(100, self.tick)
        root.after(5000, self.redraw_every)

    def current(self):
        wl = next((w for w in self.lists or [] if w["name"] == self.list), None)
        return entries(wl) if wl else []

    # ---- data (thread) ----
    def fetch_loop(self):
        while True:
            try:
                name, ents = self.list, self.current()
                fronts = list_fronts(ents, self.insts)
                link.want_quotes(quoted(ents, fronts))
                days = load_holidays(access_token())
                if days != self.holidays:
                    self.holidays, self.feeds = days, {}
                feeds = {}
                for e in ents:
                    s = streamer(e, fronts, self.insts)
                    if s:
                        old = self.feeds.get(e["symbol"])
                        feeds[e["symbol"]] = old if old and old[0] == s else (
                            s, calendar(e, s, self.insts, self.holidays))
                self.feed.set_symbols(s for s, _ in feeds.values())
                self.ents, self.shown, self.fronts, self.feeds = ents, name, fronts, feeds
                for s, cal in feeds.values():  # the band's sigma, again with every new 5m bar
                    key = self.feed.key(s)
                    if self.hv.get(s, (None,))[0] != key:
                        self.hv[s] = (key, five_min_vol([(t, c) for t, _, c in self.feed.series(s)], cal))
                self.err.set(None)
            except Exception as e:  # network / API: keep the last values, show the failure
                self.err.set(why(e))
            self.dirty = True
            self.wake.wait(PACE)
            self.wake.clear()

    # ---- drawing ----
    def on_scroll(self, e):
        if not e.delta:
            return
        self.pos -= e.delta * SCROLL_PT
        self.draw()

    def layout(self, w):
        """(blocks per row, chart width) for a canvas w wide."""
        avail = w - 2 * PAD
        side = (CHART_GAP + TEXT_CHARS) * self.cw
        gap = BLOCK_GAP * self.cw
        n = max(1, int((avail + gap) // (BLOCK_MIN_PX + side + gap)))
        return n, max(1, (avail - (n - 1) * gap) / n - side)

    def draw(self):
        cv = self.cv
        cv.delete("all")
        w, h = cv.winfo_width(), cv.winfo_height()
        names = [x["name"] for x in self.lists or []]
        self.dd.choices = [(n, n) for n in names]
        self.dd.set(self.list)
        if self.lists is None:
            return
        if self.list not in names:
            msg = "no watchlists" if not names else "pick a list"
            cv.create_text(PAD, self.rh / 2, text=msg, anchor="w", font=self.font, fill=ui.DIM)
            return
        ents = self.ents if self.ents and self.list == self.shown else []
        if not ents:
            text = "no symbols" if not self.err.error and self.list == self.shown else "loading"
            cv.create_text(PAD, self.rh / 2, text=text, anchor="w", font=self.font, fill=ui.DIM)
            return
        n, chart_w = self.layout(w)
        rows = math.ceil(len(ents) / n)
        self.pos, self.top = ui.scroll_rows(self.pos, self.row_h, rows * self.row_h, h, self.top)
        now = time.time() * 1000
        start = now - WINDOW_S * 1000
        stale = bool(self.err.text()) or bool(self.ok_at and link.quoted) and age(self.ok_at) > LATE
        block_w = chart_w + (CHART_GAP + TEXT_CHARS) * self.cw
        for k, e in enumerate(ents):
            r, c = divmod(k, n)
            y = r * self.row_h - self.top
            if y + self.block_h < 0 or y > h:
                continue
            x = PAD + c * (block_w + BLOCK_GAP * self.cw)
            sym, tag = e["symbol"], f"b{k}"
            pad = self.cw / 2  # the hover background reaches a little past the block
            rect = cv.create_rectangle(x - pad, y, x + block_w + pad, y + self.block_h, fill=ui.BG, outline="",
                                       tags=tag)
            cells, chg, halted = row(e, self.quotes.get(sym), self.insts.get(sym))
            color = ui.FG if not chg else ui.UP if chg > 0 else ui.DN
            self.draw_line(cv, sym, x + self.text_w + CHART_GAP * self.cw, y, chart_w, start, now, color, tag)
            tx = x  # the text left of the chart
            f = self.fronts.get(sym)
            name = cells[0]
            if f and f.symbol.startswith(name) and len(f.symbol) <= TEXT_CHARS:  # a root: /NNQ, then Z6 dim
                cv.create_text(tx, y + self.rh / 2, text=name, anchor="w", font=self.font, fill=ui.FG, tags=tag)
                cv.create_text(tx + len(name) * self.cw, y + self.rh / 2, text=f.symbol[len(name):], anchor="w",
                               font=self.font, fill=ui.DIM, tags=tag)
            else:
                cv.create_text(tx, y + self.rh / 2, text=clip(name, TEXT_CHARS), anchor="w", font=self.font,
                               fill=ui.FG, tags=tag)
            pct_fg = ui.DN if halted or (chg is not None and chg < 0) else ui.UP if chg else ui.FG
            for i, (text, fg) in enumerate([(cells[1], ui.FG), (cells[2], pct_fg)], 1):
                cv.create_text(tx + self.text_w, y + (i + 0.5) * self.rh, text=clip(text, TEXT_CHARS), anchor="e",
                               font=self.font, fill=ui.DIM if stale else fg, tags=tag)
            f_sym = f.symbol if f else sym
            ui.clickable_row(cv, tag, rect, sym, self, lambda s=sym: self.select(s), carry=(self.carry, f_sym))

    def draw_line(self, cv, sym, x, y, cw, start, now, color, tag):
        fd = self.feeds.get(sym)
        mid = y + self.block_h / 2
        if not fd:
            return
        s, cal = fd
        live = self.feed.live(s)
        seen = self.feed.seen.get(s) or now  # (a feed that stopped: no line past its last sign of life)
        segs = line_points(self.feed.series(s, start), cal, start, min(now, seen), seen if live else None)
        if not segs:
            since = self.feed.since.get(s)
            empty = live and since is not None and age(since) > EMPTY_S
            cv.create_text(x + cw / 2, mid, text="no trades" if empty else "loading", font=self.font,
                           fill=ui.DIM, tags=tag)
            return
        ps = [p for seg in segs for _, p in seg]
        bd = band(segs, self.hv.get(s, (None, None))[1], cal, start, now)
        lo, hi = min(ps + list(bd or ())), max(ps + list(bd or ()))  # the scale takes the band in
        top, bot = y + 2, y + self.block_h - 2

        def py(p):
            return mid if hi == lo else bot - (p - lo) / (hi - lo) * (bot - top)
        span = now - start
        for p in bd or ():  # under the line
            cv.create_line(x, py(p), x + cw, py(p), fill=ui.DIM, width=1, tags=tag)
        fill = color if live else ui.DIM
        for seg in segs:
            pts = [v for t, p in seg for v in (x + (t - start) / span * cw, py(p))]
            if len(pts) >= 4:
                cv.create_line(*pts, fill=fill, width=1, tags=tag)

    def redraw_every(self):
        """The window slides with the clock: redraw at least every 5 s."""
        self.dirty = True
        self.root.after(5000, self.redraw_every)

    def select(self, sym):
        """A block click, as a watchlist row's: the group takes the symbol, and every ungrouped
        trade window (none: nothing opens)."""
        f = self.fronts.get(sym)
        link.request({"op": "link_symbol", "symbol": f.symbol if f else sym, "trade": True, "free": True},
                     lambda r: r.get("ok") or self.flash(r.get("error", "failed")))

    def drop(self, symbol, pid):
        link.request({"op": "drop", "symbol": symbol, "pid": pid},
                     lambda r: r.get("ok") or self.flash(r.get("error", "failed")))

    def flash(self, text):
        ui.drop_note(self.bar, self.font, text)

    def show_list(self, name):
        self.list, self.top, self.pos = name, 0, 0.0
        self.dd.set(name)
        link.report(list=name)
        self.wake.set()
        self.dirty = True

    # ---- main session ----
    def set_group(self, group):
        self.gbtn.set(group)
        link.report(group=self.gbtn.group)

    def tick(self):
        for m in link.poll():
            op = m.get("op")
            if op == "close":
                self.root.destroy()
                return
            if op == "set" and "group" in m:  # (a symbol from the group: nothing to show)
                self.set_group(m["group"])
            if op == "lists" and m["items"] != self.lists:
                self.lists = m["items"]
                self.wake.set()
                self.dirty = True
            if op == "quotes":
                self.items, self.ok_at = m["items"], time.time()
        link.health("quotes", f"mini charts: {self.err.text()}" if self.err.text() else None)
        quotes = with_roots(self.items, self.fronts)
        if quotes != self.quotes:
            self.quotes, self.dirty = quotes, True
        err = self.feed.problem()
        link.health("feed", f"mini charts candle feed: {err}" if err else None)
        live = {s for s, _ in list(self.feeds.values()) if self.feed.live(s)}
        if live != self.was_live:  # (its line dims, or is current again)
            self.was_live, self.dirty = live, True
        if self.list is None and self.lists:  # first run: the first list
            self.show_list(self.lists[0]["name"])
        if self.dirty:
            self.dirty = False
            self.draw()
        self.root.after(200, self.tick)


def main():
    global link
    wid, a = parse_args(lambda p: None)
    need_session(wid)
    st = a.state
    feed = Feed()
    link = Link(wid, want=["watchlists"], on_bars=feed.take)
    root = tk.Tk()
    root.title("mini charts")
    setup_window(root, link, st.get("geometry"), cells=DEFAULT_CELLS)
    w = MiniCharts(root, st, feed)
    link.report(group=w.gbtn.group)
    root.protocol("WM_DELETE_WINDOW", root.destroy)
    root.mainloop()


if __name__ == "__main__":
    main()
