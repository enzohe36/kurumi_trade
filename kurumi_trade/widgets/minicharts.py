"""Mini charts widget: a block for every symbol of one of the account's tastytrade watchlists.

- Top bar: link-group chip and the list (dropdown of the account's watchlists, as the
  watchlist widget's, without its edits).
- Block per symbol, in the list's own order, laid out left to right, top to bottom (as many
  per row as fit, BLOCK_MIN_PX of chart at least, widened to fill the row; the canvas
  scrolls vertically, a row of blocks at a time): a line chart of the symbol's 1m bars over
  the last WINDOW_S of clock time (no grid, no labels), and on its left the symbol, last and
  % change as in the watchlist (same quotes, same rules: futures roots follow their front
  contract, shown /NNQ with the month dim; "-" when unknown; "halted" in red).
- The line: each bar from its open at its start to its close at its end (consecutive minutes
  join close to close). Minutes without a bar inside a session are flat (the last close);
  across closed hours, or a session that can't be told (unknown futures hours), the line
  breaks (a gap). While the feed is live and the session open, the last close extends to
  the feed's last message (as the chart's fill bars). Scaled to the window's own high / low
  of the line. Green when the last is above the previous close, red below, gray equal or
  unknown; dim while the candle feed isn't live.
- Band: two dim lines at P0 x e^(+-sigma_6h), P0 the line's first price (the chart's left edge):
  the typical size of a move over the window. sigma_6h = sigma_5m x sqrt(n): sigma_5m the
  standard deviation of the symbol's 5m log returns (close to close) over the last HV_DAYS
  trading days, only within sessions (returns across closed hours left out; a 5m interval
  without a trade inside a session a zero return, the close carried); n the window's 5m
  intervals inside a session (72 while open all 6 h). Fewer than HV_MIN returns: no band. The
  chart's scale takes the band in.
- Bars: one DXLink connection for the whole list (one subscription message for every
  symbol: 1m from WINDOW_S ago, 5m from HV_FETCH_DAYS ago; a symbol already held only from its
  last bar), kept in memory.
- A block acts as a watchlist row: hover highlight, a click gives its symbol (a futures root:
  its contract) to the group and every ungrouped trade window (none: one opens beside this
  window); dragged onto a chart, options or trade window, that window takes it.

Standalone (development): python3 -m kurumi_trade.widgets.minicharts
"""
import asyncio
import math
import statistics
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from datetime import datetime

from .. import dxlink, orders, shared, ui
from ..api import access_token, request
from ..market import NY, Calendar, future_hours, index_hours, load_holidays
from ..ui import clip
from .base import Link, parse_args, setup_window
from .symbolbox import list_px
from .watchlist import QUOTE_EVERY, LIST_EVERY, STALE_S, entries, list_quotes, row

WINDOW_S = 6 * 3600     # the span each chart shows: the last 6 h
BAR_MS = 60_000         # 1m bars
TEXT_CHARS = 8          # symbol, last and % on the left of the chart (as the watchlist's last column)
LINES = 3               # text lines per block: its height
BLOCK_MIN_PX = 100      # least chart width
CHART_GAP = 2           # chars between the text and its chart
BLOCK_GAP = 3           # chars between blocks side by side
PAD, SCROLL_PT = ui.TEXT_INSET - ui.MARGIN, 10.0
STALL_S = 45            # no message from the feed for this long: not live
EMPTY_S = 10            # subscribed this long, feed live, no bar: "no trades"
FIELDS = ["eventType", "eventSymbol", "time", "open", "close"]
HV_BAR_MS = 300_000     # the band: 5m bars
HV_DAYS = 20            # over the last 20 trading days
HV_FETCH_DAYS = 32      # calendar days of 5m bars requested (20 trading days, holidays included)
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
    to now. A bar: (t, open) -> (end, close); a gap inside one session: flat at the last close;
    across a closed span (or hours unknown): a new segment. live_ms: the feed's last message
    while live: the last close extends there if its session is still open."""
    segs, prev = [], None
    for t, o, c in bars:
        if t + BAR_MS <= start or t > now:
            continue
        if cal.kind == "index" and not cal.in_session(t, 1):  # the close the feed re-sends after hours
            continue
        end = min(t + BAR_MS, now)
        if prev is not None and prev[0] == t:  # the next minute: close to close
            segs[-1].append((end, c))
        elif prev is not None and (s := cal.session_at(t)) is not None and s == cal.session_at(prev[0] - 1):
            segs[-1] += [(t, prev[1]), (end, c)]  # no trades in between, same session: flat
        else:
            segs.append([(max(t, start), o), (end, c)])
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
            rets += [(ses, 0.0)] * max(0, round((t - prev[1]) / HV_BAR_MS) - 1)
        prev = (ses, t, c)
    dates = sorted({datetime.fromtimestamp((ses[1] - 1) / 1000, NY).date() for ses, _ in rets})[-days:]
    keep = set(dates)
    r = [x for ses, x in rets if datetime.fromtimestamp((ses[1] - 1) / 1000, NY).date() in keep]
    return statistics.stdev(r) if len(r) >= HV_MIN else None


def session_intervals(cal, start, now):
    """5m intervals of [start, now) inside a session (72 for a 6 h window open throughout)."""
    return sum(1 for t in range(int(start), int(now), HV_BAR_MS) if cal.session_at(t + HV_BAR_MS // 2) is not None)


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
    """1m candles (the line) and 5m candles (the band) of the list's symbols from one DXLink
    connection, in a thread."""

    def __init__(self, on_data):
        self.on_data = on_data
        self.lock = threading.Lock()
        self.bars = {}      # streamer symbol -> {t: (open, close)}, 1m
        self.bars5 = {}     # streamer symbol -> {t: close}, 5m
        self.want = set()   # symbols to subscribe
        self.since = {}     # symbol -> monotonic time it was subscribed
        self.changed = True
        self.seen = None    # monotonic time of the last message (None: not connected)
        self.seen_ms = 0    # its wall time (ms)
        self.err = None
        threading.Thread(target=lambda: asyncio.run(self.run()), daemon=True).start()

    def set_symbols(self, syms):
        syms = set(syms)
        with self.lock:
            if syms != self.want:
                self.want, self.changed = syms, True
                for b in (self.bars, self.bars5):
                    for s in list(b):
                        if s not in syms:
                            del b[s]

    def live(self):
        return self.seen is not None and time.monotonic() - self.seen < STALL_S

    def series(self, sym, start):
        """[(t, open, close)] of sym from start - 1 bar, sorted."""
        with self.lock:
            b = self.bars.get(sym) or {}
            for t in [t for t in b if t < start - BAR_MS]:  # older than the window: dropped
                del b[t]
            return sorted((t, o, c) for t, (o, c) in b.items())

    def series5(self, sym):
        """[(t, close)] of sym's 5m bars, sorted (older than HV_FETCH_DAYS dropped)."""
        with self.lock:
            b = self.bars5.get(sym) or {}
            old = time.time() * 1000 - HV_FETCH_DAYS * 86_400_000
            for t in [t for t in b if t < old]:
                del b[t]
            return sorted(b.items())

    def key5(self, sym):
        """Changes when sym's 5m bars do (a new or updated bar)."""
        with self.lock:
            b = self.bars5.get(sym) or {}
            return (len(b), max(b) if b else None, b[max(b)] if b else None)

    async def subscribe(self, ws):
        with self.lock:
            self.changed = False
            want = sorted(self.want)
            now = int(time.time() * 1000)
            frm, frm5 = now - WINDOW_S * 1000 - BAR_MS, now - HV_FETCH_DAYS * 86_400_000
            add = [{"type": "Candle", "symbol": f"{s}{{=1m}}",
                    "fromTime": max(self.bars[s]) if self.bars.get(s) else frm} for s in want]
            add += [{"type": "Candle", "symbol": f"{s}{{=5m}}",
                     "fromTime": max(self.bars5[s]) if self.bars5.get(s) else frm5} for s in want]
            now = time.monotonic()
            self.since = {s: self.since.get(s, now) for s in want}
        await dxlink.subscribe(ws, add, reset=True)

    async def run(self):
        fields = {"Candle": FIELDS}
        while True:
            try:
                async with dxlink.connect(access_token(), fields) as ws:
                    self.since = {}
                    await self.subscribe(ws)
                    last_ka = time.monotonic()
                    while True:
                        try:
                            m = await dxlink.recv(ws, 1)
                        except asyncio.TimeoutError:
                            m = None
                        else:
                            self.seen, self.seen_ms, self.err = time.monotonic(), int(time.time() * 1000), None
                        if self.changed:
                            await self.subscribe(ws)
                        if time.monotonic() - last_ka > 20:
                            await dxlink.keepalive(ws)
                            last_ka = time.monotonic()
                        if not m or m.get("type") != "FEED_DATA":
                            continue
                        got = False
                        with self.lock:
                            for ev in dxlink.decode(m["data"], fields):
                                s, _, per = ev["eventSymbol"].partition("{")
                                t, o, c = ev["time"], ev["open"], ev["close"]
                                if s not in self.want or not all(isinstance(x, (int, float)) and not math.isnan(x)
                                                                 for x in (t, o, c)):
                                    continue
                                if t > time.time() * 1000 + 120_000:  # a stray bar stamped ahead (as the chart)
                                    continue
                                if per.startswith("=5m"):
                                    self.bars5.setdefault(s, {})[int(t)] = c
                                else:
                                    self.bars.setdefault(s, {})[int(t)] = (o, c)
                                    got = True
                        if got:
                            self.on_data()
            except Exception as e:  # reconnect on any failure
                self.seen, self.err = None, f"{type(e).__name__}: {e}"
                self.on_data()
                await asyncio.sleep(3)


class MiniCharts:
    def __init__(self, root, st):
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
        self.hv = {}                # streamer symbol -> (Feed.key5, sigma_5m or None): the band
        self.ok_at, self.failed, self.err = None, False, None
        self.holidays = None
        self.wake = threading.Event()
        self.reload = None          # a watchlist window changed the lists then (op watchlists): re-read now
        self.dirty = True
        self.feed = Feed(lambda: setattr(self, "dirty", True))
        threading.Thread(target=self.fetch_loop, daemon=True).start()
        root.after(100, self.tick)
        root.after(5000, self.redraw_every)

    def current(self):
        wl = next((w for w in self.lists or [] if w["name"] == self.list), None)
        return entries(wl) if wl else []

    # ---- data (thread) ----
    def fetch_loop(self):
        last_lists = 0.0
        while True:
            try:
                if self.lists is None or self.reload or time.monotonic() - last_lists >= LIST_EVERY:
                    since, self.reload = self.reload, None
                    self.lists = shared.get("/watchlists", LIST_EVERY, since,  # (shared with watchlists)
                                            fetch=lambda: request("GET", "/watchlists", access_token()))[0]["data"]["items"]
                    last_lists = time.monotonic()
                name, ents = self.list, self.current()
                fronts, quotes = list_quotes(ents, self.insts)
                if self.holidays is None:
                    self.holidays = load_holidays(access_token())
                feeds = {}
                for e in ents:
                    s = streamer(e, fronts, self.insts)
                    if s:
                        old = self.feeds.get(e["symbol"])
                        feeds[e["symbol"]] = old if old and old[0] == s else (
                            s, calendar(e, s, self.insts, self.holidays))
                self.feed.set_symbols(s for s, _ in feeds.values())
                self.ents, self.shown, self.fronts, self.quotes, self.feeds = ents, name, fronts, quotes, feeds
                for s, cal in feeds.values():  # the band's sigma, again once the symbol's 5m bars change
                    key = self.feed.key5(s)
                    if self.hv.get(s, (None,))[0] != key:
                        self.hv[s] = (key, five_min_vol(self.feed.series5(s), cal))
                self.ok_at, self.failed = time.time(), False
            except Exception as e:  # network / API: keep the last values, show the failure
                self.failed = True
                self.err = getattr(e, "reasons", None) and e.reasons() or f"{type(e).__name__}: {e}"
            self.dirty = True
            self.wake.wait(QUOTE_EVERY)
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
            text = "no symbols" if self.ok_at and self.list == self.shown else "loading"
            cv.create_text(PAD, self.rh / 2, text=text, anchor="w", font=self.font, fill=ui.DIM)
            return
        n, chart_w = self.layout(w)
        rows = math.ceil(len(ents) / n)
        self.pos, self.top = ui.scroll_rows(self.pos, self.row_h, rows * self.row_h, h, self.top)
        now = time.time() * 1000
        start = now - WINDOW_S * 1000
        live = self.feed.live()
        stale = self.failed or (self.ok_at is not None and time.time() - self.ok_at > STALE_S)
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
            self.draw_line(cv, sym, x + self.text_w + CHART_GAP * self.cw, y, chart_w, start, now, live, color, tag)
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

    def draw_line(self, cv, sym, x, y, cw, start, now, live, color, tag):
        fd = self.feeds.get(sym)
        mid = y + self.block_h / 2
        if not fd:
            return
        s, cal = fd
        segs = line_points(self.feed.series(s, start), cal, start, now, self.feed.seen_ms if live else None)
        if not segs:
            since = self.feed.since.get(s)
            empty = live and since is not None and time.monotonic() - since > EMPTY_S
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
        trade window (none: one opens beside this window)."""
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
            if op == "watchlists":  # a watchlist window changed the lists: re-read now
                self.reload = time.time()
                self.wake.set()
        if not self.ok_at:
            link.health("quotes", f"mini charts: {self.err}" if self.failed else None)
        else:
            stale = self.failed or time.time() - self.ok_at > STALE_S
            link.health("quotes", f"mini charts: {self.err if self.failed else 'no update'}" if stale else None)
        live = self.feed.live()
        link.health("feed", None if live or not self.feeds else
                    f"mini charts candle feed: {self.feed.err or 'no data'}")
        if self.list is None and self.lists:  # first run: the first list
            self.show_list(self.lists[0]["name"])
        if self.dirty:
            self.dirty = False
            self.draw()
        self.root.after(200, self.tick)


def main():
    global link
    wid, a = parse_args(lambda p: None)
    st = a.state if wid is not None else {}
    link = Link(wid)
    root = tk.Tk()
    root.title("mini charts")
    setup_window(root, link, st.get("geometry"), cells=DEFAULT_CELLS)
    w = MiniCharts(root, st)
    link.report(group=w.gbtn.group)
    root.protocol("WM_DELETE_WINDOW", root.destroy)
    root.mainloop()


if __name__ == "__main__":
    main()
