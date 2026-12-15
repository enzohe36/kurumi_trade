"""Chart widget: live candles from the tastytrade DXLink stream, drawn on a Tk canvas.

- History: the first view of a series requests the server max (~8000 bars) and appends it to
  a file in the session's shared temp dir (candles/<symbol>_<period>.csv); live bars are
  appended too. Any chart opening the same series reads that file and requests only the gap
  after its last stored bar.
- Toolbar: link group, symbol box (search suggestions), bar size, trade (ungrouped trade
  windows take this symbol) and zoom at the right. A new chart is START_CELLS grid cells, where
  every button shows in full (1 char apart; the symbol box is symbolbox.symbol_px, sized for
  it); narrower, they shrink (as other widgets' columns).
- Trackpad scrolling pans through history.

Standalone (development): python3 -m kurumi_trade.widgets.chart [SYMBOL] [PERIOD] [VISIBLE_BARS]
  SYMBOL        default SPY. /NNQ = front futures contract, /NNQZ6 a contract, BTC/USD crypto,
                .SPY261218C730 an option, or any dxfeed streamer symbol.
  PERIOD        1m (default), 15m, 1h, 1d, 1w
  VISIBLE_BARS  initial zoom; default: the narrowest zoom that still draws candle bodies
"""
import asyncio
import bisect
import fcntl
import math
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from datetime import datetime
from functools import lru_cache

from decimal import Decimal

from .. import dxlink, orders, ui
from ..api import ApiError, access_token
from ..market import (NY, Calendar, future_hours, index_hours, load_holidays, price_decimals, resolve_symbol, symbol_kind,
                      tick_size)
from .base import Link, data_dir, parse_args, setup_window
from .symbolbox import BOX_GAP, FULL_SYMBOL_CHARS, SymbolBox, symbol_px

PERIODS = ["1m", "15m", "1h", "1d", "1w"]
DEFAULT_PERIOD = "1m"  # every chart loads at this bar size (new, restored, refreshed): a bar size
                        # picked lives only while the chart runs, not in the layout
BAR_MIN = 3     # the trade button shrinks to this many chars ("tr…")
MIN_H = 200     # least window height (points)
START_CELLS = (7, 10)  # a new chart's size in grid cells (title bar included); it sets every symbol box's width
OHLCV_MIN = 4   # OHLCV fields shrink to this many chars ("O 7…")
PMIN = {"1m": 1, "15m": 15, "1h": 60, "1d": 1440, "1w": 10080}  # minutes per bar

# Set in main(): one chart per process, so the current instrument lives in module globals.
SYMBOL = CAL = DEC = TICK = None  # streamer symbol, its Calendar, tick decimals and size (None = by price)
NAME = None  # the symbol shown and shared with the link group (instrument())
PERIOD0, VIEW0 = "1m", None
SESSION_DIR = None
cur = None  # Series being shown
link = None  # Link to the main session

# Zoom levels = slot width per bar in points. Tk snaps shapes to whole points, so whole-point
# slots give identical spacing for every bar; fractions below 1 show long history (no merging).
# bar slots (points per bar), most zoomed in first: 12 (9pt candles) is the closest zoom, three
# steps in from the start (4: the smallest slot whose candles have a body)
LEVELS = [12, 8, 6, 4, 2, 1] + [2.0 ** -k for k in range(1, 8)]


def body_width(slot):
    """Body width for a slot: odd (so the 1pt stick has a true center column), at most
    slot - 1 (always >= 1pt of space between bodies), closest to 70% of the slot.
    Slots under 4pt can't fit a 3pt body plus a gap, so bars are plain 1pt sticks."""
    if slot < 4:
        return 1
    return min(range(1, int(slot), 2), key=lambda w: abs(w - 0.7 * slot))


# Tk 8.6 on macOS reports scroll in Cocoa "lines" (deltaX/deltaY), which already carry the
# system scrolling speed + acceleration; Cocoa scrolls 10 pt per line, so this matches native apps.
SCROLL_PT = 10.0  # chart points moved per unit of scroll delta
FLUSH_EVERY = 2.0  # seconds between temp-file appends
FIELDS = ["eventType", "eventSymbol", "time", "open", "high", "low", "close", "volume"]
PROFILE = ["eventType", "eventSymbol", "tradingStatus"]  # HALTED: no trades isn't "no trades"

lock = threading.Lock()
state = {"dirty": True, "status": "connecting..."}
view = {"lvl": None,  # index into LEVELS; None = pick the level nearest VIEW0 bars
        "end": None}  # time of the right-most visible bar; None = follow the live edge
net = {"loop": None, "ws": None, "seen": 0.0, "seen_ms": 0}  # the last message: monotonic s, epoch ms
# halts of the symbol seen live (the feed's Profile tradingStatus HALTED): since: start (ms) of
# the one going on; spans: [(start, end)] ms, never filled (a halt isn't "no trades")
halt = {"since": None, "spans": []}


def halted(t, step):
    """The period [t, t + step) overlaps a halt seen live."""
    return any(a < t + step and t < b for a, b in halt["spans"]) or (
        halt["since"] is not None and t + step > halt["since"])
STALL_S = 45  # no message from the feed for this long: don't extend bars to now


class Series:
    """One symbol + bar size: bars in memory + an append-only file in the session's shared temp
    dir (later lines win). Charts showing the same series share the file; appends are locked."""

    def __init__(self, period):
        self.period = period
        self.sym = f"{SYMBOL}{{={period}}}"
        # the feed echoes a period multiplier of 1 without the "1": SPY{=1m} -> SPY{=m}
        self.syms = {self.sym, self.sym.replace("{=1", "{=")}
        self.path = SESSION_DIR / "candles" / f"{SYMBOL.replace('/', '_').replace(':', '_')}_{period}.csv"
        self.bars, self.times, self.pending = {}, [], set()
        self.filled = set()  # times of flat fill bars (minutes with no trades); never saved
        self.step = PMIN[period] * 60_000 if PMIN[period] < 1440 else 0  # 0 = no filling
        self.last_flush = time.monotonic()
        if self.path.exists():  # retrieved earlier this session, by this or another chart
            with open(self.path) as f:
                fcntl.flock(f, fcntl.LOCK_SH)
                lines = f.read().splitlines()
            for line in lines:
                t, *v = line.split(",")
                self._put(int(t), tuple(map(float, v)))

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
        if not self.step:
            return
        i = bisect.bisect_left(self.times, t)
        if new and i > 0:  # gap between the previous bar and this one
            self._fill(self.times[i - 1], t)
        # fill bars after this one carry its close; then fill any gap to the next real bar
        c, j = bar[3], bisect.bisect_left(self.times, t) + 1
        while j < len(self.times) and self.times[j] in self.filled:
            self.bars[self.times[j]] = (c, c, c, c, 0.0)
            j += 1
        if j < len(self.times):
            self._fill(self.times[j - 1], self.times[j])

    def _fill(self, a, b):
        """Flat bars (O=H=L=C = previous close, volume 0) for missing periods between a and b
        that fall inside a trading session; closed hours, weekends and holidays stay gaps."""
        if b - a <= self.step:
            return
        c, pmin = self.bars[a][3], PMIN[self.period]
        for x in range(a + self.step, b, self.step):
            if x not in self.bars and not halted(x, self.step) and CAL.in_session(x, pmin):
                bisect.insort(self.times, x)
                self.filled.add(x)
                self.bars[x] = (c, c, c, c, 0.0)

    def fill_to(self, now):
        """Flat bars from the last bar up to the period of `now` (ms: the feed's last message,
        whose data covers everything before it) when the session is open and the symbol has
        traded since it opened; a trade arriving later replaces them. True if bars were added."""
        if not self.step or not self.times:
            return False
        cur = now - now % self.step
        span = CAL.session_at(now)
        if cur <= self.times[-1] or not span:
            return False
        real = next((t for t in reversed(self.times) if t not in self.filled), None)
        if real is None or real < span[0]:  # no trade yet this session
            return False
        n = len(self.times)
        self._fill(self.times[-1], cur + self.step)
        return len(self.times) != n

    def update(self, t, bar):
        # cash indices: drop the closing value the feed re-sends after hours (flat, no volume)
        if CAL.kind == "index" and self.step and not CAL.in_session(t, PMIN[self.period]):
            return
        self._put(t, bar)
        self.pending.add(t)

    def flush(self, everything=False):
        """Append changed bars; the in-progress last bar waits unless everything=True."""
        last = self.times[-1] if self.times else None
        ts = sorted(t for t in self.pending if everything or t != last)
        if ts:
            try:
                self.path.parent.mkdir(exist_ok=True)
                with open(self.path, "a") as f:
                    fcntl.flock(f, fcntl.LOCK_EX)
                    f.writelines(f"{t},{','.join(repr(x) for x in self.bars[t])}\n" for t in ts)
            except OSError:
                pass  # session dir already removed (main session ended)
            self.pending.difference_update(ts)
        self.last_flush = time.monotonic()


FUTURE_SLACK_MS = 120_000  # tolerated clock skew between this machine and the feed


def valid(ev):
    """Numeric OHLC, and not starting in the future: the feed sometimes sends a stray bar
    stamped hours ahead (e.g. SNDK at the next evening session), which would sit at the
    right edge forever."""
    return isinstance(ev["time"], (int, float)) and all(
        isinstance(ev[k], (int, float)) and not math.isnan(ev[k])
        for k in ("open", "high", "low", "close")) and ev["time"] <= time.time() * 1000 + FUTURE_SLACK_MS


async def subscribe(ws, s):
    # fromTime=0 -> server returns its max (~8000 most recent bars);
    # otherwise start at the last stored bar so it is refreshed and the gap filled.
    from_ms = s.times[-1] if s.times else 0
    state["status"] = f"loading {s.period}"
    state["dirty"] = True
    await dxlink.subscribe(ws, [{"type": "Candle", "symbol": s.sym, "fromTime": from_ms},
                                {"type": "Profile", "symbol": SYMBOL}])


async def switch(period):
    global cur
    if period == cur.period:
        return
    print(f"switch {cur.period} -> {period}", flush=True)
    with lock:
        cur.flush(everything=True)
        cur = Series(period)
        view["lvl"], view["end"] = None, None
        state["dirty"] = True
    if net["ws"] is not None:
        try:
            await subscribe(net["ws"], cur)
        except Exception:
            pass  # reconnect loop will subscribe the current series


def to_tick(p):
    """p at the nearest tick: the listed tick (futures, crypto), else stocks' 0.01 / 0.0001."""
    t = float(TICK) if TICK else (0.01 if abs(p) >= 1 else 0.0001)
    return round(p / t) * t


def instrument(raw, current=None):
    """Typed symbol -> (streamer symbol, Calendar, tick decimals, tick size, link symbol); Nones
    if it resolves to `current`. The link symbol is what the window shows and the group shares
    (options: orders.Instrument.link). Raises LookupError for unknown symbols. Blocking."""
    access = access_token()
    raw = raw.strip().upper()  # feed symbols are case-sensitive (upper case)
    opt = orders.option_instrument(raw)
    if opt is not None:  # tick tiers from its chain; futures options trade futures hours
        sym, name = opt.streamer, opt.link
        tick = min(step for _, step in opt.ticks) if opt.ticks else Decimal("0.01")
        kind = "future" if opt.type == "Future Option" else "option"
        dec = max(2, -tick.normalize().as_tuple().exponent)
        # trading beyond the regular session (XSP overnight); futures options: the product's hours
        hours = future_hours(opt.underlying) if kind == "future" else orders.session_hours(opt)
    else:
        sym = name = resolve_symbol(raw, access)
        kind = symbol_kind(sym, access)
        tick = tick_size(sym, kind, access)
        dec = None if tick is None else max(0, -tick.normalize().as_tuple().exponent)
        hours = future_hours(sym) if kind == "future" else index_hours(sym) if kind == "index" else None
    if sym == current:
        return None, None, None, None, None
    return sym, Calendar(kind, load_holidays(access), hours), dec, tick, name


async def switch_symbol(raw):
    """Resolve a typed/picked symbol off the event loop, then swap the series and resubscribe."""
    global SYMBOL, CAL, DEC, TICK, NAME, cur
    state["status"] = f"opening {raw}..."
    state["dirty"] = True
    try:
        sym, cal, dec, tick, name = await asyncio.to_thread(instrument, raw, SYMBOL)
    except (LookupError, ApiError, OSError) as e:
        print(f"symbol {raw!r} not found ({e})", flush=True)
        state["status"], state["error"] = "live", (e.reasons() if isinstance(e, ApiError) else str(e)) or "not found"
        return
    if sym is None:  # already showing it
        state["status"], state["error"] = "live", "same"
        return
    print(f"symbol {SYMBOL} -> {sym} ({cal.kind})", flush=True)
    with lock:
        cur.flush(everything=True)
        SYMBOL, CAL, DEC, TICK, NAME = sym, cal, dec, tick, name
        halt["since"], halt["spans"] = None, []
        cur = Series(cur.period)
        view["lvl"], view["end"] = None, None
        state["dirty"] = True
    if net["ws"] is not None:
        try:
            await subscribe(net["ws"], cur)
        except Exception:
            pass  # reconnect loop will subscribe the current series


async def stream():
    net["loop"] = asyncio.get_running_loop()
    fields = {"Candle": FIELDS, "Profile": PROFILE}
    while True:
        try:
            async with dxlink.connect(access_token(), fields) as ws:
                net["ws"] = ws
                await subscribe(ws, cur)  # on reconnect this only fills the gap
                last_ka = time.monotonic()
                while True:
                    try:
                        m = await dxlink.recv(ws, 20)
                    except asyncio.TimeoutError:
                        m = {}
                    else:
                        # any message, keepalives too: the feed is alive, its data complete up to now
                        net["seen"], net["seen_ms"] = time.monotonic(), int(time.time() * 1000)
                    if time.monotonic() - last_ka > 20:
                        await dxlink.keepalive(ws)
                        last_ka = time.monotonic()
                    if m.get("type") != "FEED_DATA":
                        continue
                    with lock:
                        s, got = cur, False
                        for ev in dxlink.decode(m["data"], fields):
                            if ev["eventType"] == "Profile":
                                if ev["eventSymbol"] == SYMBOL:
                                    on, since = ev.get("tradingStatus") == "HALTED", halt["since"]
                                    if on and since is None:
                                        halt["since"] = net["seen_ms"]
                                    elif not on and since is not None:
                                        halt["spans"].append((since, net["seen_ms"]))
                                        halt["since"] = None
                                continue
                            if ev["eventSymbol"] in s.syms and valid(ev):
                                v = ev["volume"] if isinstance(ev["volume"], (int, float)) \
                                    and not math.isnan(ev["volume"]) else 0.0
                                s.update(int(ev["time"]), (ev["open"], ev["high"], ev["low"], ev["close"], v))
                                got = True
                        if got:
                            state["status"], state["dirty"] = "live", True
                        if time.monotonic() - s.last_flush > FLUSH_EVERY:
                            s.flush()
        except Exception as e:  # reconnect on any failure
            net["ws"] = None
            state["status"], state["dirty"] = f"reconnecting ({type(e).__name__})", True
            await asyncio.sleep(3)


# ---------- time-axis labels: calendar-aligned, minutes always multiples of 10 ----------
UNITS = [("m", 10), ("m", 20), ("m", 30), ("m", 60), ("m", 120), ("m", 240), ("m", 360),
         ("m", 720), ("d", 1), ("M", 1), ("M", 3), ("M", 6),
         ("y", 1), ("y", 2), ("y", 5), ("y", 10), ("y", 25)]
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


def unit_ok(u, pmin):
    kind, n = u
    if kind == "m":
        return pmin < 1440 and n % pmin == 0
    if kind == "d":
        return pmin < 1440
    return True


def unit_key(u, tm):
    kind, n = u
    if kind == "m":
        return (tm.tm_year, tm.tm_yday, (tm.tm_hour * 60 + tm.tm_min) // n * n)
    if kind == "d":
        return (tm.tm_year, tm.tm_yday)
    if kind == "M":
        return (tm.tm_year, (tm.tm_mon - 1) // n)
    return (tm.tm_year // n,)


def unit_text(u, key, tm):
    kind, n = u
    if kind == "m":
        b = key[2]
        return time.strftime("%m/%d", tm) if b == 0 else f"{b // 60:02d}:{b % 60:02d}"
    if kind == "d":
        return time.strftime("%m/%d", tm)
    if kind == "M":
        m0 = key[1] * n
        return str(key[0]) if m0 == 0 else MONTHS[m0]
    return str(key[0] * n)


@lru_cache(maxsize=65536)
def is_extended(t_ms, pmin):
    """True if an intraday bar lies entirely outside the US regular session of its date
    (9:30-16:00 ET, 13:00 on half days, none on weekends/holidays). A bar that overlaps the
    session at all (e.g. a 9:00 hourly bar) counts as regular."""
    reg = CAL.regular(datetime.fromtimestamp(t_ms / 1000, NY).date())
    return reg is None or not (t_ms < reg[1] and t_ms + pmin * 60_000 > reg[0])


def to_tm(t, period):
    # daily/weekly candles are stamped at 00:00 UTC of the trade date
    return time.gmtime(t / 1000) if PMIN[period] >= 1440 else time.localtime(t / 1000)


AXIS_CHARS = 8  # the price axis: its labels and tags this wide; a longer price is cut with "…" (never rounded)
AXIS_MAX = 10  # the price axis widens with the window, a char per char past its least width, up to this
VOL_FRAC, VOL_ALPHA = 0.18, 0.35  # volume height (fraction of plot) and opacity


class Chart:
    MARGIN = ui.MARGIN
    PAD_L, PAD_R, PAD_T, PAD_B = 0, 76, 26, 22
    END_W = 21  # px: the → button (3 chars)
    BG, FG, HI, DIM, GRID, SEL_BG, UP, DN = ui.BG, ui.FG, ui.HI, ui.DIM, ui.GRID, ui.SEL_BG, ui.UP, ui.DN
    CODE_BG = SEL_BG  # selection-style box behind date labels (like terminal selected text)
    EXT_BG = "#171717"  # background behind extended-hours bars
    XH, XH_BG = "#6e6e6e", "#b8b8b8"
    VUP, VDN = ui.blend(UP, BG, VOL_ALPHA), ui.blend(DN, BG, VOL_ALPHA)
    FLAT = ui.FG  # a bar that closes exactly at its open: neither up nor down
    VFLAT = ui.blend(FLAT, BG, VOL_ALPHA)

    def bar_color(self, o, c, volume=False):
        """Candle convention: green when the close is above the open, red below, neutral gray
        when equal. The live bar's close is the current price (the price line follows it)."""
        if c > o:
            return self.VUP if volume else self.UP
        if c < o:
            return self.VDN if volume else self.DN
        return self.VFLAT if volume else self.FLAT

    def __init__(self, root, group=None):
        self.root = root
        self.font = ui.pick_font(12)
        root.configure(bg=self.BG)
        bar = tk.Frame(root, bg=self.BG)
        bar.pack(fill="x", padx=self.MARGIN, pady=(self.MARGIN, 0))
        self.gbtn = ui.GroupButton(bar, group, self.set_group, self.font)
        self.gbtn.pack(side="left", padx=(0, ui.CHIP_SPACE))
        self.box = SymbolBox(bar, self.font, NAME, self.pick_symbol, lambda: self.cv.focus_set(),
                             width=FULL_SYMBOL_CHARS, px=symbol_px(root, self.font))  # longer: cut with …
        self.box.pack(side="left", ipady=3)
        self.title = None
        self.pvar = tk.StringVar(value=PERIOD0)
        self.cw = tkfont.Font(font=self.font).measure("0")
        # the price axis: 4 px, AXIS_CHARS, and the labels' right end ui.TEXT_INSET from the window edge
        self.set_axis(AXIS_CHARS)
        self.bar = bar
        # at the right: bar sizes | trade (a trade window takes this chart's symbol: the group's,
        # else an ungrouped one, else a new one beside the chart) | zoom
        self.row = ui.ButtonRow(bar, self.font, [
            [(p, lambda p=p: (self.pvar.set(p), self.on_period()), None) for p in PERIODS],
            [("trade", self.trade, BAR_MIN)],
            [("-", lambda: self.zoom(1), None), ("+", lambda: self.zoom(-1), None)]])
        self.row.pack(side="right")
        self.pbtns = {p: self.row.buttons[p] for p in PERIODS}
        self.tbtn, self.zout, self.zin = self.row.buttons["trade"], self.row.buttons["-"], self.row.buttons["+"]
        bar.bind("<Configure>", lambda e: self.fit_bar(), add="+")
        tk.Frame(root, bg=self.GRID, height=1).pack(fill="x", padx=self.MARGIN, pady=(4, 0))  # rule under toolbar
        self.cv = tk.Canvas(root, width=1000, height=520, bg=self.BG, highlightthickness=0)
        self.cv.pack(fill="both", expand=True, padx=self.MARGIN, pady=(0, self.MARGIN))
        self.cv.bind("<Configure>", lambda e: state.__setitem__("dirty", True))
        self.cv.bind("<Motion>", self.on_move)
        self.cv.bind("<Leave>", self.on_leave)
        self.cv.bind("<Button-1>", self.on_click)  # the → button
        # trackpad two-finger scroll pans through history (Tk on macOS: vertical -> <MouseWheel>,
        # horizontal -> <Shift-MouseWheel>; delta follows the system scroll direction)
        self.cv.bind("<MouseWheel>", self.on_scroll)
        self.cv.bind("<Shift-MouseWheel>", self.on_scroll)
        self.scroll_acc = 0.0  # scroll distance (pt) not yet turned into whole bars
        self.text = lambda *a, **k: self.cv.create_text(*a, **{"font": self.font, **k})
        self.mouse = None
        self.geo, self.dec = None, 2
        root.after(100, self.tick)

    def set_axis(self, n):
        """The price axis n chars wide: 4 px, n chars, and the labels' right end ui.TEXT_INSET
        from the window edge."""
        self.axis_chars = n
        self.PAD_R = 4 + n * self.cw + ui.TEXT_INSET - self.MARGIN

    # ---- toolbar sizing ----
    def fit_bar(self):
        """The buttons (ui.ButtonRow) take the room right of the symbol box: the button texts
        2 chars apart in a cluster and 3 between clusters, the first button's outline 2 chars from
        the box, when there is room, else 1, 2 and 1 (cramped; BOX_GAP). The symbol box widens
        into what the buttons leave at their wanted spacing. The window's least width is the row
        at its narrowest."""
        row, cw = self.row, self.cw
        bw = self.bar.winfo_width()
        full = [len(b.label) for b in row.all()]
        chip = self.gbtn.winfo_reqwidth() + ui.CHIP_SPACE
        if bw > 1:  # the symbol box widens into what the buttons, at their wanted spacing, leave
            self.box.grow(bw - chip - BOX_GAP[0] * cw - row.layout(row.SPACE[0] * cw, full)[0])
        least0 = chip + self.box.base_px  # the window's least width: the box at its least
        least_bar = max(least0 + BOX_GAP[1] * cw + row.least, ui.min_width(self.root, START_CELLS[0]) - 2 * self.MARGIN)
        axis = max(AXIS_CHARS, min(AXIS_MAX, AXIS_CHARS + (bw - least_bar) // cw)) if bw > 1 else self.axis_chars
        if axis != self.axis_chars:  # past the least width: a char wider per char, up to AXIS_MAX
            self.set_axis(axis)
            state["dirty"] = True  # redrawn at the next tick (once there are bars)
        row.fit(bw - chip - self.box.entry.box.winfo_reqwidth(), box=True)
        # only when it changes: setting minsize makes Tk (macOS) set the window's frame again from
        # its origin before the drag, so doing it on every Configure of a left-edge drag sent the
        # right edge running
        least = (max(least0 + BOX_GAP[1] * cw + row.least + 2 * self.MARGIN, ui.min_width(self.root, START_CELLS[0])),
                 MIN_H)  # never narrower than a new chart
        if least != getattr(self, "least", None):
            self.least = least
            self.root.minsize(*least)

    def ohlcv(self, fields, w):
        """The OHLCV row for a canvas w wide: each field at full width, or shrunk in proportion
        down to OHLCV_MIN chars with "…", as the orders widget's columns."""
        avail = (w - 2 * self.PAD_L) // self.cw - 2 * (len(fields) - 1)
        widths = ui.fit([len(f) for f in fields], [OHLCV_MIN] * len(fields), avail)
        return "  ".join(ui.clip(f, n).ljust(n) for f, n in zip(fields, widths)).rstrip()

    def pick_symbol(self, sym):
        if net["loop"]:
            asyncio.run_coroutine_threadsafe(switch_symbol(sym), net["loop"])

    # ---- controls ----
    def on_period(self):
        if net["loop"]:
            asyncio.run_coroutine_threadsafe(switch(self.pvar.get()), net["loop"])  # (not saved)

    # ---- main session ----
    def set_group(self, group):
        self.gbtn.set(group)
        link.report(group=self.gbtn.group)

    def on_session(self, m):
        """Apply a message from the main session (group sync, external control)."""
        if m.get("op") == "close":
            self.close()
            return False
        if m.get("op") != "set":
            return True
        if "group" in m:
            self.set_group(m["group"])
        if m.get("period") in PERIODS and m["period"] != self.pvar.get():
            self.pvar.set(m["period"])
            self.on_period()
        if m.get("symbol") and net["loop"]:
            self.box.pending(m["symbol"])
            asyncio.run_coroutine_threadsafe(switch_symbol(m["symbol"]), net["loop"])
        return True

    def close(self):
        with lock:
            cur.flush(everything=True)
        self.root.destroy()

    def plot_w(self):
        return self.cv.winfo_width() - self.PAD_L - self.PAD_R

    def fit(self, lvl):
        """How many bars fit across the plot at a zoom level."""
        return int(self.plot_w() // LEVELS[lvl])

    def level(self):
        if view["lvl"] is None:  # first draw / new bar size
            if VIEW0 is None:  # smallest slot that still has a body wider than the stick
                view["lvl"] = max(k for k, sl in enumerate(LEVELS) if body_width(sl) > 1)
            else:              # level whose bar count is nearest the requested VIEW0
                view["lvl"] = min(range(LEVELS.index(1) + 1), key=lambda k: abs(self.fit(k) - VIEW0))
        return view["lvl"]

    def window(self, nall):
        """(start, end) indices of the visible bars; call with lock held."""
        n = self.fit(self.level())
        end = nall if view["end"] is None else bisect.bisect_right(cur.times, view["end"])
        end = min(nall, max(end, min(n, nall)))  # keep the view full at the oldest end
        return max(0, end - n), end

    def trade(self):
        def done(r):
            if not r.get("ok"):
                ui.drop_note(self.bar, self.font, r.get("error", "failed"))
        if NAME:
            link.request({"op": "link_symbol", "symbol": NAME, "sync": False, "trade": True}, done)

    def zoom(self, direction):  # +1 = zoom out (more bars), -1 = zoom in; right edge stays put
        with lock:
            nall = len(cur.times)
        lvl = self.level()
        if direction > 0 and (lvl == len(LEVELS) - 1 or self.fit(lvl) >= nall):
            return
        view["lvl"] = max(0, min(len(LEVELS) - 1, lvl + direction))
        state["dirty"] = True

    def on_scroll(self, e):
        """Content follows the fingers: positive delta reveals older bars on the left."""
        self.scroll_acc += e.delta * SCROLL_PT
        bars = int(self.scroll_acc / LEVELS[self.level()])  # whole bars at the current zoom
        if bars:
            self.scroll_acc -= bars * LEVELS[self.level()]
            self.pan_bars(-bars)

    def pan_bars(self, k):  # k < 0 = back in time, k > 0 = forward
        with lock:
            nall = len(cur.times)
            if not nall:
                return
            start, end = self.window(nall)
            end = max(min(end - start, nall), end + k)
            view["end"] = None if end >= nall else cur.times[end - 1]  # None = follow live
        self.draw()  # redraw now, not on the next tick, so scrolling feels smooth

    def update_buttons(self):
        with lock:
            nall = len(cur.times)
        lvl = self.level()
        states = {
            self.zout: lvl == len(LEVELS) - 1 or self.fit(lvl) >= nall,  # all history fits
            self.zin: lvl == 0,
        }
        for btn, off in states.items():
            if btn.disabled != off:
                btn._set(disabled=off)
        sel = self.pvar.get()
        for p, b in self.pbtns.items():
            if b.selected != (p == sel):
                b._set(selected=(p == sel))

    def tick(self):
        for m in link.poll():
            if not self.on_session(m):
                return  # window closed
        self.root.after(100, self.tick)  # redraw at most 10x/sec; rescheduled first so an error can't stop it
        st = state["status"]  # health: the feed connecting / reconnecting / loading, or silent
        link.health("feed", None if st == "live" else f"feed: {st}")
        silent = st == "live" and net["seen"] and time.monotonic() - net["seen"] > STALL_S
        link.health("stall", f"feed: no messages for over {STALL_S} s" if silent else None)
        if self.title != NAME:  # window title + symbol box follow the current symbol
            self.title = NAME
            self.root.title(orders.option_label(NAME) or NAME)
            self.box.show(NAME)
            link.report(symbol=NAME)  # the session syncs the link group
        if state.get("error") == "same":  # already showing it
            state["error"] = None
            self.box.show(NAME)
        elif state.get("error"):  # unknown symbol: the reason under the box
            reason, state["error"] = state["error"], None
            self.box.failed(reason)
        # minutes passing without trades: flat bars up to now, only while the feed is live (a
        # dropped or stalled feed isn't "no trades")
        # (up to the feed's last message, not the clock: past it nothing says there were no trades;
        # a halted symbol isn't trading, so its minutes stay gaps)
        if state["status"] == "live" and time.monotonic() - net["seen"] < STALL_S and cur:
            with lock:
                if cur.fill_to(net["seen_ms"]):
                    state["dirty"] = True
        link.health("hours", None if CAL.known else f"{NAME}: trading hours unknown, no fill bars")
        if state["dirty"]:
            state["dirty"] = False
            self.draw()
        self.update_buttons()

    def on_move(self, e):
        self.mouse = (e.x, e.y)
        self.paint_end_button()
        self.draw_crosshair()

    def on_leave(self, _):
        self.mouse = None
        self.paint_end_button()
        self.draw_crosshair()

    # ---- → button: at the right end of the time axis, back to the latest bars ----
    def draw_end_button(self, w, h):
        """At the right end of the time axis, just left of the price axis (the time labels stop
        short of it; the lowest price label reaches into the corner below the price axis). The top
        buttons' color; grayed out (does nothing) while the view follows the live edge, as the
        zoom buttons at their limit."""
        x1, y0 = w - self.PAD_R, h - self.PAD_B
        self.end_rect = (x1 - self.END_W, y0 + 2, x1, h - 2)
        self.cv.create_rectangle(*self.end_rect, fill=self.BG, outline="", tags="endbox")
        self.text((self.end_rect[0] + self.end_rect[2]) / 2, (self.end_rect[1] + self.end_rect[3]) / 2,
                  text="→", anchor="center", tags="endtext")
        self.paint_end_button()

    def end_enabled(self):
        return view["end"] is not None  # paged back

    def on_end(self):
        r = getattr(self, "end_rect", None)
        return bool(r and self.mouse and r[0] <= self.mouse[0] <= r[2] and r[1] <= self.mouse[1] <= r[3])

    def paint_end_button(self):
        on = self.end_enabled()  # paged back: the top buttons' color and hover; else grayed out
        hover = on and self.on_end()
        self.cv.itemconfigure("endbox", fill=ui.HOVER if hover else self.BG)
        self.cv.itemconfigure("endtext", fill=(ui.HI if hover else ui.FG) if on else ui.DIM)

    def on_click(self, e):
        self.mouse = (e.x, e.y)
        if self.on_end() and self.end_enabled():
            self.go_live()

    def go_live(self):
        """Back to the latest bars: the view follows the live edge again (zoom unchanged)."""
        with lock:
            view["end"] = None
        self.scroll_acc = 0.0
        self.draw()

    # ---- drawing ----
    def draw(self):
        cv = self.cv
        cv.delete("all")
        self.end_rect = None  # the → button, once drawn
        w, h = cv.winfo_width(), cv.winfo_height()
        pw, ph = w - self.PAD_L - self.PAD_R, h - self.PAD_T - self.PAD_B
        if pw < 50 or ph < 50:
            return
        with lock:
            s = cur
            nall = len(s.times)
            slot = LEVELS[self.level()]
            idx0, idx1 = self.window(nall)
            sl = [(t, s.bars[t]) for t in s.times[idx0:idx1]]
            last = (s.times[-1], s.bars[s.times[-1]]) if nall else None
            period = s.period
        # progress (connecting, loading, reconnecting) as a word; the details are on the board
        status = "" if state["status"] == "live" else f"   [{state['status'].split(' (')[0]}]"
        live = state["status"] == "live" and not (net["seen"] and time.monotonic() - net["seen"] > STALL_S)
        if not sl:
            self.geo = None
            self.text(self.PAD_L, 8, anchor="nw", fill=self.FG, text=status.strip())
            return

        cands = [[t, *bar] for t, bar in sl]  # every bar, no subsampling

        lo = min(cd[3] for cd in cands)
        hi = max(cd[2] for cd in cands)
        span = (hi - lo) or 1
        lo, hi = lo - span * 0.30, hi + span * 0.05  # extra room at the bottom for volume
        y = lambda p: self.PAD_T + (hi - p) / (hi - lo) * ph
        step = slot
        bw = body_width(slot)
        right = self.PAD_L + pw  # bars are right-aligned; every slot is exactly `slot` wide
        n = len(cands)
        bx = [right - (n - i) * slot + (slot - bw) // 2 for i in range(n)]  # body left edges
        sx = [x + (bw - 1) // 2 for x in bx]                                # 1pt stick columns
        self.geo = dict(w=w, h=h, lo=lo, hi=hi, ph=ph, step=step, cands=cands, period=period,
                        left=right - n * slot, sx=sx)

        # extended hours: one gray band per run of consecutive out-of-session bars
        if PMIN[period] < 1440:
            ext = [is_extended(cd[0], PMIN[period]) for cd in cands]
            left, i = right - n * slot, 0
            while i < n:
                if ext[i]:
                    j = i
                    while j + 1 < n and ext[j + 1]:
                        j += 1
                    x0 = self.PAD_L if i == 0 else round(left + i * slot)  # cover the leftover sliver
                    cv.create_rectangle(x0, self.PAD_T, round(left + (j + 1) * slot),
                                        self.PAD_T + ph, fill=self.EXT_BG, width=0)
                    i = j + 1
                else:
                    i += 1

        self.dec = price_decimals(last[1][3], DEC, CAL.kind)  # same decimals everywhere in this frame
        fp = lambda x: f"{x:.{self.dec}f}"
        for j in range(6):  # price grid, drawn first so volume bars cover it
            p = lo + (hi - lo) * j / 5
            cv.create_line(self.PAD_L, y(p), w - self.PAD_R, y(p), fill=self.GRID, dash=(1, 3))
            self.text(w - self.PAD_R + 4, y(p), anchor="w", text=ui.clip(fp(p), self.axis_chars), fill=self.FG, tags="axis")

        # volume bars: over the grid, under the candles; colors pre-blended
        # with the background to look semi-transparent (Tk canvas has no alpha)
        vmax = max(cd[5] for cd in cands) or 1
        vh = ph * VOL_FRAC
        base = round(self.PAD_T + ph)
        for x0, (_, o, _, _, c, v) in zip(bx, cands):
            if v > 0:
                col = self.bar_color(o, c, volume=True)
                cv.create_rectangle(x0, round(base - v / vmax * vh), x0 + bw, base, fill=col, width=0)

        # candles: everything is a borderless rectangle, which Tk fills exactly
        for x0, x1, (t, o, hh, ll, c, _) in zip(bx, sx, cands):
            col = self.bar_color(o, c)
            cv.create_rectangle(x1, round(y(hh)), x1 + 1, round(y(ll)) + 1, fill=col, width=0)  # stick
            if bw > 1:
                yt = round(y(max(o, c)))
                cv.create_rectangle(x0, yt, x0 + bw, max(round(y(min(o, c))), yt + 1),
                                    fill=col, width=0)                                     # body
        self.draw_time_labels(cands, step, w, h, period)

        _, (o, hh, ll, c, v) = last  # live last bar, even when paged back
        col = self.bar_color(o, c) if live else self.DIM  # feed down / silent: the price isn't current
        fields = [f"O {fp(o)}", f"H {fp(hh)}", f"L {fp(ll)}", f"C {fp(c)}", f"V {v:.0f}"]
        self.text(self.PAD_L, 8, anchor="nw", fill=col,
                  text=self.ohlcv(fields + ([status.strip()] if status else []), w))
        if lo <= c <= hi:  # last-price line only when it falls inside the visible range
            cv.create_line(self.PAD_L, y(c), w - self.PAD_R, y(c), fill=col, dash=(2, 3))
            cv.create_rectangle(w - self.PAD_R, y(c) - 9, w, y(c) + 9, fill=col, outline=col)
            self.text(w - self.PAD_R + 4, y(c), anchor="w", text=ui.clip(fp(c), self.axis_chars), fill=self.BG)
        self.draw_end_button(w, h)
        self.draw_crosshair()

    def draw_time_labels(self, cands, step, w, h, period):
        tms = [to_tm(cd[0], period) for cd in cands]
        max_labels = max(1, (w - self.PAD_L - self.PAD_R) / 70)
        units = [u for u in UNITS if unit_ok(u, PMIN[period])]
        for u in units:
            keys = [unit_key(u, tm) for tm in tms]
            if sum(a != b for a, b in zip(keys, keys[1:])) <= max_labels:
                break
        intraday = PMIN[period] < 1440
        day = lambda tm: (tm.tm_year, tm.tm_yday)
        GAP = 55  # min distance between label centers
        lo_x, hi_x = self.PAD_L + 20, w - self.PAD_R - self.END_W - 20  # clear of the → button
        placed = {}  # bar index -> text

        def place(i, text):
            xc = self.geo["sx"][i] + 0.5
            if lo_x <= xc <= hi_x and all(abs(xc - (self.geo["sx"][j] + 0.5)) >= GAP for j in placed):
                placed[i] = text

        if intraday:  # first bar of each new day (midnight or after a session break): the date
            for i in range(1, len(cands)):
                if day(tms[i]) != day(tms[i - 1]):
                    place(i, time.strftime("%m/%d", tms[i]))
        for i in range(1, len(cands)):  # regular unit boundaries fill the remaining space
            if keys[i] != keys[i - 1] and i not in placed:
                place(i, unit_text(u, keys[i], tms[i]))
        if intraday and placed:  # the left-most label always says which day the frame starts on
            i0 = min(placed)
            placed[i0] = time.strftime("%m/%d", tms[i0])
        for i, text in placed.items():
            date = intraday and "/" in text  # MM/DD labels: inline-code style box
            it = self.text(self.geo["sx"][i] + 0.5, h - self.PAD_B + 4, anchor="n",
                           fill=self.HI if date else self.FG, tags="axis", text=text)
            if date:
                x0, y0, x1, y1 = self.cv.bbox(it)
                box = self.cv.create_rectangle(x0 - 1, y0 - 1, x1 + 1, y1 + 1, fill=self.CODE_BG,
                                               width=0, tags="axis")
                self.cv.tag_lower(box, it)

    def draw_crosshair(self):
        cv, g = self.cv, self.geo
        cv.delete("xh")
        cv.itemconfigure("axis", state="normal")
        if not g or not self.mouse:
            return
        mx, my = self.mouse
        w, h = g["w"], g["h"]
        if not (self.PAD_L <= mx <= w - self.PAD_R and self.PAD_T <= my <= h - self.PAD_B):
            return
        cands = g["cands"]
        i = min(len(cands) - 1, max(0, int((mx - g["left"]) // g["step"])))
        xc = g["sx"][i]  # a 1pt line at whole-point x covers exactly the stick column
        price = g["hi"] - (my - self.PAD_T) / g["ph"] * (g["hi"] - g["lo"])
        price = to_tick(price)  # the pointer's price, at the nearest tick
        fp = lambda x: f"{x:.{self.dec}f}"
        t, o, hh, ll, c, v = cands[i]

        cv.create_line(xc, self.PAD_T, xc, h - self.PAD_B, fill=self.XH, dash=(2, 4), tags="xh")
        cv.create_line(self.PAD_L, my, w - self.PAD_R, my, fill=self.XH, dash=(2, 4), tags="xh")
        cv.create_rectangle(w - self.PAD_R, my - 9, w, my + 9, fill=self.XH_BG, outline=self.XH_BG, tags="xh")
        self.text(w - self.PAD_R + 4, my, anchor="w", text=ui.clip(fp(price), self.axis_chars), fill=self.BG, tags="xh")
        fmt = "%m/%d/%Y" if PMIN[g["period"]] >= 1440 else "%m/%d %H:%M"  # (dates: MM/DD, the year MM/DD/YYYY)
        tl = time.strftime(fmt, to_tm(t, g["period"]))
        cv.create_rectangle(xc - 50, h - self.PAD_B, xc + 50, h, fill=self.XH_BG, outline=self.XH_BG, tags="xh")
        self.text(xc, h - self.PAD_B / 2, text=tl, fill=self.BG, tags="xh")
        for box in ((w - self.PAD_R, my - 9, w, my + 9), (xc - 50, h - self.PAD_B, xc + 50, h)):
            for it in cv.find_overlapping(*box):
                if "axis" in cv.gettags(it):
                    cv.itemconfigure(it, state="hidden")
        col = self.bar_color(o, c)
        cv.create_rectangle(0, 0, w - self.PAD_R, self.PAD_T - 2, fill=self.BG, outline=self.BG, tags="xh")
        self.text(self.PAD_L, 8, anchor="nw", fill=col, tags="xh",
                  text=self.ohlcv([f"O {fp(o)}", f"H {fp(hh)}", f"L {fp(ll)}", f"C {fp(c)}", f"V {v:.0f}"], w))


def main():
    global SYMBOL, CAL, DEC, TICK, NAME, PERIOD0, VIEW0, SESSION_DIR, cur, link

    def standalone_args(p):
        p.add_argument("symbol", nargs="?", default="SPY")
        p.add_argument("period", nargs="?", default="1m", choices=PERIODS)
        p.add_argument("bars", nargs="?", type=int)
    wid, a = parse_args(standalone_args)
    st = a.state if wid is not None else {"symbol": a.symbol, "period": a.period}
    PERIOD0 = DEFAULT_PERIOD if wid is not None else st["period"]  # (a saved bar size is ignored)
    VIEW0 = a.bars if wid is None else None
    try:
        SYMBOL, CAL, DEC, TICK, NAME = instrument(st.get("symbol") or "SPY")
    except (LookupError, ApiError, OSError) as e:
        sys.exit(f"chart: {e}")
    print(f"chart {SYMBOL}: {CAL.kind} sessions", flush=True)
    SESSION_DIR = data_dir()
    link = Link(wid)
    cur = Series(PERIOD0)
    threading.Thread(target=lambda: asyncio.run(stream()), daemon=True).start()
    root = tk.Tk()
    root.title(orders.option_label(NAME) or NAME)  # the window's title: just the symbol (options in words)
    setup_window(root, link, st.get("geometry") or default_size(root))
    chart = Chart(root, st.get("group"))
    link.report(period=None, group=chart.gbtn.group)  # (drops a bar size saved before)
    root.protocol("WM_DELETE_WINDOW", chart.close)
    root.mainloop()


def default_size(root):
    """A new chart's size: START_CELLS grid cells, title bar included."""
    return "{}x{}".format(*ui.cells_size(root, *START_CELLS))


if __name__ == "__main__":
    main()
