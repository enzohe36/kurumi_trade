"""Options widget: the option chain of an underlying (stock, ETF, index, or futures product),
one expiration at a time: calls left, strikes in the middle, puts right.

- Top bar: link-group chip, symbol box (as the chart's) for the underlying, the expiration
  (date, days left, option root; futures: the underlying contract too; "AM" for AM-settled),
  and the underlying's price.
- Link group: a call or put side is one button (as a watchlist row): clicking it selects it, the
  group takes that option (charts chart it, trade windows open it, auto mid by default), and so
  does every ungrouped trade window (none: one opens beside this window). An option
  from the group opens its underlying at its expiration, the option selected. Calls / puts
  light up only while hovered (as orders / portfolio rows); nothing stays highlighted; a plain symbol
  from the group (or typed) opens its chain with nothing selected, and the group takes it.
- Columns per side: vol, oi, iv, delta, bid, ask (calls), mirrored for puts (bid, ask, delta,
  iv, oi, vol). iv in percent; delta and iv are tastytrade's model values. Missing values show
  "-", never 0 (open interest 0 is a real 0).
- Strikes ascending; a line at the underlying's price (its mark) between the strikes, with the
  price boxed on it as a button; in-the-money cells shaded. The chain opens centered on that line (every load: a
  new symbol or option, a restart, a refresh, a new expiration);
  the trackpad scrolls. Scrolled away, the price button stays at the top / bottom edge; clicking
  it centers the chain on the price again.
- Only standard chains (100 shares per contract) are shown: adjusted chains (after splits,
  special dividends) deliver something else and their prices mislead; when an underlying has
  some, "+N adjusted hidden" shows (dim). Expirations that have stopped trading are left
  out (futures: their stop time; equity options: after 16:15 ET on the day, AM-settled ones
  from the day itself).
- Quotes: the REST market-data snapshot (as the trade widget and auto mid) every QUOTE_EVERY s
  for the rows on screen (and a few around them) and the underlying. If a fetch fails or nothing
  new came for STALE_S s, the last values stay, dim (the problem itself is on the controller
  board).

Standalone (development): python3 -m kurumi_trade.widgets.options [SYMBOL]
"""
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
import urllib.parse
from datetime import date, datetime, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from .. import orders, ui
from ..api import ApiError, access_token, request
from ..ui import clip, fit
from .base import Link, parse_args, setup_window
from .symbolbox import SYMBOL_CHARS, SymbolBox, box_widths

CALLS = ["vol", "oi", "iv", "Δ", "bid", "ask"]
PUTS = ["bid", "ask", "Δ", "iv", "oi", "vol"]
SIDE_MAX = {"vol": 7, "oi": 7, "iv": 5, "Δ": 5, "bid": 8, "ask": 8}
SIDE_MIN = {"vol": 3, "oi": 3, "iv": 3, "Δ": 3, "bid": 4, "ask": 4}
STRIKE_MAX, STRIKE_MIN = 9, 5
PAD, GAP, SCROLL_PT = 4, 1, 10.0
QUOTE_EVERY, STALE_S = 2.0, 15
AROUND = 4             # rows quoted beyond the visible ones
CHUNK = 100            # symbols per market-data request
ITM_BG = "#151515"     # in-the-money cells
SPOT_HOVER = ui.SEL_HOVER  # the spot button under the pointer (as a selected button)
ET = ZoneInfo("America/New_York")

DEFAULT_CELLS = (14, 15)  # a new window's size in grid cells (cols, rows)
link = None


def num(v):
    try:
        d = Decimal(str(v))
    except ArithmeticError:
        return None
    return d if d.is_finite() else None


def pos(v):
    d = num(v)
    return d if d is not None and d > 0 else None


def strike_text(k):
    return f"{k.normalize():f}"


def open_expirations(exps, now=None):
    """The expirations still trading at now (aware datetime)."""
    now = now or datetime.now(timezone.utc)
    et = now.astimezone(ET)
    today = et.date().isoformat()
    out = []
    for e in exps:
        if e["stops"] is not None:
            ok = e["stops"] > now
        elif e["date"] != today:
            ok = e["date"] > today
        else:
            ok = e["settlement"] != "AM" and (et.hour, et.minute) < (16, 15)
        if ok:
            out.append(e)
    return out


def exp_key(e):
    return f"{e['date']} {e['root']}"


def exp_label(e, today, futures):
    d = date.fromisoformat(e["date"])
    text = f"{d:%b} {d.day} {(d - today).days}d {e['root']}"
    if e["settlement"] == "AM":
        text += " AM"
    if futures:
        text += f" {e['underlying']}"
    return text


def link_of(strike, side, ch):
    """The link-group symbol of a chain row's call / put (orders.Instrument.link)."""
    return strike[side] if ch["kind"] == "Future Option" else strike[f"{side}_streamer"]


def side_cells(q, inst):
    """Cell texts of one option (q: its market-data item or None), by column name."""
    if not q:
        return {c: "-" for c in CALLS}
    bid, ask = pos(q.get("bid")), pos(q.get("ask"))
    iv, delta = pos(q.get("volatility")), num(q.get("delta"))
    oi, vol = num(q.get("open-interest")), num(q.get("volume"))
    return {"bid": "-" if bid is None else f"{bid:,.{inst.decimals(bid)}f}",
            "ask": "-" if ask is None else f"{ask:,.{inst.decimals(ask)}f}",
            "iv": "-" if iv is None else f"{iv * 100:.1f}",
            "Δ": "-" if delta is None else f"{delta:.2f}",
            "oi": "-" if oi is None else f"{int(oi):,}",
            "vol": "-" if vol is None else f"{int(vol):,}"}


def fetch(by_kind):
    """symbol -> market-data item. by_kind: QUOTE_KIND key -> [symbols]."""
    out, pairs = {}, [(k, s) for k, syms in by_kind.items() for s in syms]
    for i in range(0, len(pairs), CHUNK):
        by = {}
        for k, s in pairs[i:i + CHUNK]:
            by.setdefault(k, []).append(urllib.parse.quote(s, safe="/"))
        qs = "&".join(f"{k}={','.join(v)}" for k, v in by.items())
        for x in request("GET", f"/market-data/by-type?{qs}", access_token())["data"]["items"]:
            out[x["symbol"]] = x
    return out


class Options:
    def __init__(self, root, st):
        self.root, self.font = root, ui.pick_font(12)
        root.configure(bg=ui.BG)
        fnt = tkfont.Font(font=self.font)
        self.cw, self.rh = fnt.measure("0"), fnt.metrics("linespace") + 4
        self.bar = bar = tk.Frame(root, bg=ui.BG)
        bar.pack(fill="x", padx=ui.MARGIN, pady=(ui.MARGIN, 0))
        self.gbtn = ui.GroupButton(bar, st.get("group"), self.set_group, self.font)
        self.gbtn.pack(side="left", padx=(0, 4))
        _, long_ = box_widths(root, self.font)  # symbol box and expirations: long
        self.box = SymbolBox(bar, self.font, st.get("symbol"), self.open_symbol, lambda: self.cv.focus_set(),
                             width=SYMBOL_CHARS, px=long_)
        self.box.pack(side="left", padx=(0, 12), ipady=3)
        self.exp = st.get("expiration")
        self.dd = ui.Dropdown(bar, self.font, [], self.exp, self.pick_exp, hint="+ contract")
        # a long box: a long label is cut with "…" in the box; the list shows every label in full
        self.dd.configure(width=long_)
        self.dd.pack_propagate(False)
        self.dd.pack(side="left", padx=(0, 12), fill="y")
        self.price_l = tk.Label(bar, text="", font=self.font, bg=ui.BG, fg=ui.FG, padx=0, anchor="w")
        self.price_l.pack(side="left")
        # text after the price (information, dim): adjusted chains hidden
        self.note = tk.Label(bar, text="", font=self.font, bg=ui.BG, fg=ui.DIM, padx=PAD)  # "+N adjusted hidden"
        tk.Frame(root, bg=ui.GRID, height=1).pack(fill="x", padx=ui.MARGIN, pady=(4, 0))
        root.minsize(self.width_for(SIDE_MIN, STRIKE_MIN) + 2 * ui.MARGIN, 160)
        self.cv = tk.Canvas(root, bg=ui.BG, highlightthickness=0, width=self.width_for(SIDE_MAX, STRIKE_MAX),
                            height=420)
        self.cv.pack(fill="both", expand=True, padx=ui.MARGIN, pady=(4, ui.MARGIN))
        self.cv.bind("<Configure>", lambda e: self.draw())
        self.cv.bind("<MouseWheel>", self.on_scroll)
        # a redraw deletes the hovered items without a <Leave>: the pointer's moves and leaving
        # the canvas end a hover that no longer matches what is under the pointer
        self.cv.bind("<Motion>", lambda e: self.check_hover(), add="+")
        self.cv.bind("<Leave>", lambda e: self.check_hover(gone=True), add="+")
        self.owners = {}           # canvas tag -> the call / put it belongs to (this draw)
        self.top, self.pos, self.center = 0, 0.0, True  # pos: where the fingers scrolled to (ui.scroll_rows)
        self.selected = None       # the selected option's link symbol (orders.Instrument.link)
        self.hover = None
        # shared with the fetch thread
        self.symbol = None         # the underlying shown (chain key: SPY, /ES)
        self.chain = None          # orders.chain() of it
        self.loading = None        # (seq, result or exception) from a chain load
        self.seq = 0
        self.want = {}             # QUOTE_KIND key -> [symbols] to quote (rows on screen, underlying)
        self.quotes = {}
        self.ok_at, self.failed, self.err = None, False, None
        self.stale = False  # the quotes are old: dim
        self.wake = threading.Event()
        self.dirty = True
        threading.Thread(target=self.fetch_loop, daemon=True).start()
        self.open_symbol(st.get("symbol") or "SPY")
        root.after(100, self.tick)

    def width_for(self, side, strike):
        chars = 2 * sum(side.values()) + strike + GAP * (2 * len(CALLS))
        return 2 * PAD + chars * self.cw

    # ---- underlying / expiration ----
    def open_symbol(self, raw):
        """An underlying (its chain, nothing selected) or an option (its underlying's chain at
        its expiration, the option selected)."""
        raw = raw.strip().upper()
        self.seq += 1
        seq = self.seq
        self.box.pending(raw)

        def work():
            try:
                opt = orders.instrument(raw) if (raw.startswith(".") or orders.OCC.match(raw)
                                                 or orders.FUT_OPTION.match(raw)) else None
                self.loading = (seq, raw, orders.chain(opt.underlying if opt else raw), opt)
            except Exception as e:
                self.loading = (seq, raw, e, None)
        threading.Thread(target=work, daemon=True).start()

    def show_chain(self, raw, ch, opt=None):
        self.chain, self.symbol, self.quotes = ch, ch["underlying"], {}
        self.box.show(ch["underlying"])
        self.root.title(f"options {ch['underlying']}")
        if opt is not None:
            self.exp = opt.expiration
        exps = open_expirations(ch["expirations"])
        if not any(exp_key(e) == self.exp for e in exps):
            self.exp = exp_key(exps[0]) if exps else None
        self.set_exp(self.exp)
        self.show_note()
        self.selected = opt.link if opt is not None and self.exp == opt.expiration else None
        link.report(symbol=self.selected or ch["underlying"], expiration=self.exp)

    def select(self, sym):
        """A call / put clicked: selected here, and the link group takes it."""
        if sym != self.selected:
            self.selected = sym
            self.dirty = True
            link.report(symbol=sym, expiration=self.exp)

    def trade(self, symbol):
        """A call / put click: every ungrouped trade window takes the contract, default form
        (none: one opens beside this window)."""
        def done(r):
            if not r.get("ok"):
                self.flash(r.get("error", "failed"))
        link.request({"op": "link_symbol", "symbol": symbol, "sync": False, "trade": True, "free": True}, done)

    def expiration(self):
        if not self.chain:
            return None
        return next((e for e in self.chain["expirations"] if exp_key(e) == self.exp), None)

    def pick_exp(self, key):
        self.set_exp(key)
        link.report(expiration=key)

    def set_exp(self, key):
        self.exp, self.top, self.pos, self.center = key, 0, 0.0, True
        self.dd.set(key)
        self.want = {}
        self.wake.set()
        self.dirty = True

    def refresh_choices(self):
        if not self.chain:
            self.dd.choices = []
            return
        today = datetime.now(ET).date()
        fut = self.chain["kind"] == "Future Option"
        exps = open_expirations(self.chain["expirations"])
        self.dd.choices = [(exp_key(e), exp_label(e, today, fut)) for e in exps]
        if exps and self.exp not in dict(self.dd.choices):  # this one stopped trading
            self.set_exp(exp_key(exps[0]))
            link.report(expiration=self.exp)
        self.dd.set(self.exp)

    # ---- data (thread) ----
    def fetch_loop(self):
        while True:
            want = self.want
            if want:
                try:
                    self.quotes = {**self.quotes, **fetch(want)}
                    self.ok_at, self.failed = time.time(), False
                except Exception as e:
                    self.failed = True
                    self.err = getattr(e, "reasons", None) and e.reasons() or f"{type(e).__name__}: {e}"
                self.dirty = True
            self.wake.wait(QUOTE_EVERY)
            self.wake.clear()

    def under_price(self, e):
        q = self.quotes.get(e["underlying"])
        if not q:
            return None
        return pos(q.get("mark")) or pos(q.get("last"))

    # ---- drawing ----
    def on_scroll(self, e):
        if not e.delta:
            return
        self.pos -= e.delta * SCROLL_PT
        self.center = False
        self.draw()

    def draw(self):
        cv = self.cv
        cv.delete("all")
        self.owners = {}
        w, h = cv.winfo_width(), cv.winfo_height()
        e = self.expiration()
        if e is None:
            if self.chain is not None:
                cv.create_text(PAD, self.rh / 2, text="no open expirations", anchor="w", font=self.font, fill=ui.DIM)
            self.price_l.configure(text="")
            return
        inst = orders.Instrument(self.chain["kind"], "", ticks=e["ticks"])
        s = self.under_price(e)
        stext = "-" if s is None else self.price_text(s, e)
        self.price_l.configure(text=f"{e['underlying']} {stext}")
        avail = (w - 2 * PAD) // self.cw - GAP * 2 * len(CALLS)
        mx = [SIDE_MAX[c] for c in CALLS] + [STRIKE_MAX] + [SIDE_MAX[c] for c in PUTS]
        mn = [SIDE_MIN[c] for c in CALLS] + [STRIKE_MIN] + [SIDE_MIN[c] for c in PUTS]
        widths = fit(mx, mn, avail)
        xs, x = [], PAD
        for n in widths:
            xs.append(x)
            x += (n + GAP) * self.cw
        strikes = e["strikes"]
        # rows: strikes, and the price line between the strikes below / above it; the header
        # row stays at the top, the rows scroll under it
        rows = []
        atm = None
        for st in strikes:
            if s is not None and atm is None and st["strike"] > s:
                atm = len(rows)
                rows.append(("price", None))
            rows.append(("strike", st))
        if s is not None and atm is None:
            atm = len(rows)
            rows.append(("price", None))
        body = h - self.rh  # below the header
        if self.center and atm is not None and h > 1:
            self.pos, self.center = atm * self.rh - (body - self.rh) / 2, False
        self.pos, self.top = ui.scroll_rows(self.pos, self.rh, len(rows) * self.rh, body, self.top)
        first = int(self.top // self.rh)
        last = int((self.top + body) // self.rh)
        lo, hi = max(0, first - AROUND), min(len(rows), last + AROUND + 1)
        kind = orders.QUOTE_KIND[self.chain["kind"]]
        syms = [st[k] for t, st in rows[lo:hi] if t == "strike" for k in ("call", "put")]
        if not syms and atm is None:  # price unknown yet: the middle strikes
            mid = len(strikes) // 2
            syms = [st[k] for st in strikes[max(0, mid - 10):mid + 10] for k in ("call", "put")]
        want = {orders.QUOTE_KIND[e["underlying_type"]]: [e["underlying"]]}
        want.setdefault(kind, []).extend(syms)
        if want != self.want:
            self.want = want
            self.wake.set()
        cols = CALLS + ["strike"] + PUTS
        for k, (t, st) in enumerate(rows):
            y = self.rh + k * self.rh - self.top
            if y + self.rh <= self.rh or y > h:
                continue
            ym = y + self.rh / 2
            if t == "price":  # the line; its spot button is drawn last (spot_button)
                cv.create_line(0, ym, w, ym, fill=ui.GRID)
                continue
            k_ = st["strike"]
            for side, names, i0 in (("call", CALLS, 0), ("put", PUTS, len(CALLS) + 1)):
                sym = st[side]
                q = self.quotes.get(sym)
                cells = side_cells(q, inst)
                itm = s is not None and (k_ < s if side == "call" else k_ > s)
                lsym = link_of(st, side, self.chain)
                bg = ITM_BG if itm else ui.BG
                # the whole side: a click selects this option (tag: no spaces allowed)
                stag = f"s{k}{side}"
                x0 = xs[i0] - GAP * self.cw / 2 if i0 else 0
                x1 = xs[i0 + len(names) - 1] + widths[i0 + len(names) - 1] * self.cw + GAP * self.cw / 2
                srect = cv.create_rectangle(x0, y, x1 if i0 == 0 else w, y + self.rh, fill=bg, outline="", tags=stag)
                texts = [self.text(xs[i0 + j], widths[i0 + j], ym, cells[c], ui.DIM if self.stale else ui.FG,
                                   True, tag=stag) for j, c in enumerate(names)]
                parts = {"srect": srect, "texts": texts, "bg": bg}
                # the whole side is one button (as a watchlist row): selected here, the link
                # group takes the contract, and every ungrouped trade window (auto mid by default)
                self.hoverable(stag, lsym, None, parts, lambda l_=lsym: (self.select(l_), self.trade(l_)))
            i = len(CALLS)
            self.text(xs[i], widths[i], ym, strike_text(k_), ui.HI, False, center=True)
        if atm is not None:
            i = len(CALLS)
            self.spot_button(xs[i], widths[i], self.rh + atm * self.rh - self.top, stext, h)
        # the header, over rows scrolled up under it
        cv.create_rectangle(0, 0, w, self.rh, fill=ui.BG, outline="")
        for i, c in enumerate(cols):
            self.text(xs[i], widths[i], self.rh / 2, c, ui.DIM, i != len(CALLS), center=i == len(CALLS))

    def check_hover(self, gone=False):
        if not isinstance(self.hover, tuple):
            return
        cur = self.cv.find_withtag("current")
        tags = self.cv.gettags(cur[0]) if cur and not gone else ()
        if not any(self.owners.get(t) == self.hover[0] for t in tags):
            self.hover = None
            self.draw()

    def hoverable(self, tag, lsym, part, parts, on_click):
        """Hover over a call / put (as the orders and portfolio rows): while the pointer is on any
        of its cells, its background and text light up. Nothing stays highlighted after."""
        cv = self.cv
        self.owners[tag] = lsym

        def paint():
            on = isinstance(self.hover, tuple) and self.hover[0] == lsym
            cv.itemconfigure(parts["srect"], fill=ui.HOVER if on else parts["bg"])
            for i in parts["texts"]:  # old quotes stay dim
                cv.itemconfigure(i, fill=ui.DIM if self.stale else ui.HI if on else ui.FG)

        def enter(e):
            self.hover = (lsym, part)
            paint()

        def leave(e):
            if self.hover == (lsym, part):
                self.hover = None
            paint()
        cv.tag_bind(tag, "<Enter>", enter)
        cv.tag_bind(tag, "<Leave>", leave)
        cv.tag_bind(tag, "<Button-1>", lambda e: on_click())
        paint()  # a redraw under the pointer keeps the highlight

    def spot_button(self, x, n, y, stext, h):
        """The underlying's price, boxed like selected text, on its line between the strikes; when
        that line is scrolled out of view it stays at the top / bottom edge. Clicking it centers
        the chain on the price again."""
        cv = self.cv
        y = max(self.rh, min(y, h - self.rh))
        text = clip(stext, n)
        tw = len(text) * self.cw
        x0 = x + (n * self.cw - tw) / 2
        box = cv.create_rectangle(x0 - 4, y + 1, x0 + tw + 4, y + self.rh - 1, fill=ui.SEL_BG, outline="",
                                  tags="spot")
        cv.create_text(x0, y + self.rh / 2, text=text, anchor="w", font=self.font, fill=ui.HI, tags="spot")
        cv.itemconfigure(box, fill=SPOT_HOVER if self.hover == "spot" else ui.SEL_BG)

        def hover(on):
            self.hover = "spot" if on else None
            cv.itemconfigure(box, fill=SPOT_HOVER if on else ui.SEL_BG)
        cv.tag_bind("spot", "<Enter>", lambda e: hover(True))
        cv.tag_bind("spot", "<Leave>", lambda e: hover(False))
        cv.tag_bind("spot", "<Button-1>", lambda e: self.recenter())

    def recenter(self):
        self.center = True
        self.draw()

    @staticmethod
    def price_text(s, e):
        """The underlying's price: cents for stocks / indexes, as quoted for futures."""
        return f"{s:,.2f}" if e["underlying_type"] != "Future" else f"{s.normalize():,f}"

    def text(self, x, n, ym, text, fg, right, center=False, tag=None):
        text = clip(text, n)
        if center:
            x, anchor = x + n * self.cw / 2, "center"
        elif right:
            x, anchor = x + n * self.cw, "e"
        else:
            anchor = "w"
        return self.cv.create_text(x, ym, text=text, anchor=anchor, font=self.font, fill=fg, tags=tag or ())

    def show_note(self):
        """The adjusted chains hidden, if any, after the price (plain dim text)."""
        text = f"+{self.chain['hidden']} adjusted hidden" if self.chain and self.chain["hidden"] else ""
        if text:
            self.note.configure(text=text)
        ui.show_text(self.note, bool(text))

    def flash(self, text):
        """A failed action: the reason drops down under the top row until the next click / key."""
        ui.drop_note(self.bar, self.font, text)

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
            if op == "raise":
                ui.raise_windows(m.get("below"))
            elif op == "set":
                if "group" in m:
                    self.set_group(m["group"])
                if m.get("symbol"):
                    self.open_symbol(m["symbol"])
        if self.loading:
            (seq, raw, res, opt), self.loading = self.loading, None
            if seq == self.seq:
                if isinstance(res, Exception):
                    self.box.failed(res.reasons() if isinstance(res, ApiError) else str(res))
                else:
                    self.show_chain(raw, res, opt)
        if self.ok_at:
            stale = self.failed or time.time() - self.ok_at > STALE_S
            link.health("quotes", f"option quotes: {self.err if self.failed else 'no update'}" if stale else None)
            if stale != self.stale:  # old quotes: dim (the board says why)
                self.stale, self.dirty = stale, True
                self.price_l.configure(fg=ui.DIM if stale else ui.FG)
        elif self.failed:
            link.health("quotes", f"option quotes: {self.err}")
        if self.dirty:
            self.dirty = False
            self.refresh_choices()
            self.draw()
        self.root.after(200, self.tick)


def main():
    global link

    def standalone_args(p):
        p.add_argument("symbol", nargs="?", default="SPY")
    wid, a = parse_args(standalone_args)
    st = a.state if wid is not None else {"symbol": a.symbol}
    link = Link(wid)
    root = tk.Tk()
    root.title("options")
    setup_window(root, link, st.get("geometry"), cells=DEFAULT_CELLS)
    Options(root, st)
    root.protocol("WM_DELETE_WINDOW", root.destroy)
    root.mainloop()


if __name__ == "__main__":
    main()
