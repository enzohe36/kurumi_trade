"""Options widget: the option chain of an underlying (stock, ETF, index, or futures product), one expiration at a time: calls left, strikes in the middle, puts right.

- Top bar: link-group chip, symbol box for the underlying, the expiration ("SPY 12/08 Tue 0d": option root, date, weekday, days left; exp_label). The underlying's price is the spot button on the chain.
- Dragged onto a chart, options or trade window, a call / put side gives it the option, and its link group follows (ui.Carry, session op drop; clicks act on release).
- Link group: a call or put side is one button (as a watchlist row): clicking it selects it, the group takes that option (charts chart it, trade windows open it, auto mid by default), and so does every ungrouped trade window (none: nothing opens). An option from the group opens its underlying at its expiration, the option selected. Calls / puts light up only while hovered (as orders / portfolio rows); nothing stays highlighted; a plain symbol from the group (or typed) opens its chain with nothing selected, and the group takes it as it came (a contract, /MCLF7, stays that contract: the chain's own name, /MCL, would switch the group to the front contract). A symbol without options (from the group or typed) empties the chain: "no options", nothing of the last chain kept.
- Spot (the price line's button, in the money shading, P(T)): the underlying's own price; an index's own value is old while it isn't calculated (SPX outside 09:30-16:00 while its options trade overnight), so then the options' implied price (implied_spot: put-call parity at the strike where the call and put mids are closest; far expirations: the forward), shown with "~"; without one, the index's old value dim, and no P(T) or shading from it.
- Columns per side: vol, oi, P(T), bid, ask (calls), mirrored for puts (bid, ask, P(T), oi, vol). Missing values show "-", never 0 (open interest 0 is a real 0). A new window (DEFAULT_CELLS) holds the columns at SIDE_CHARS / STRIKE_CHARS, 1 char apart; a wider one widens them by the table rules (ui.columns: gaps, the price columns (bid, ask, strike), others (none: vol, oi and P(T) are at their max), a char each in turn); what's left over is at the right edge.
- Quotes: only the strikes on screen, asked for again as it scrolls (a strike scrolled into view shows its last quote, or "-", until its first one); an index whose value isn't calculated also the strikes next to its price, on screen or not (the implied price comes from them).
- P(T), per option (as thinkorswim's "Probability of Touching"): the probability the underlying trades at the strike before the expiration, from that option's own IV (tastytrade's "volatility"; a strike's call and put can differ). touch_prob: driftless lognormal, 2·N(-|ln(K/S)|/(σ√t)); S the underlying's price as on the spot button, t calendar time to the settlement (expires_at). A model value, not a market price: "-" without an IV or a price; dim with the rest when the quotes are old.
- Strikes descending, the largest at the top; a line at the underlying's price (its mark) between the strikes, with the price boxed on it as a button; in-the-money cells shaded. The chain opens centered on that line (every load: a new symbol or option, a restart, a refresh, a new expiration); the trackpad scrolls. Scrolled away, the price button stays at the top / bottom edge; clicking it centers the chain on the price again.
- Only standard chains (100 shares per contract) are shown: adjusted chains (after splits, special dividends) deliver something else and their prices mislead (left out without a note). Expirations that have stopped trading are left out (futures: their stop time; equity options: after 16:15 ET on the day, AM-settled ones from the day itself).
- Quotes: from the session every second (tastytrade's REST snapshot, as the trade widget and auto mid) for the rows on screen (and a few around them) and the underlying. None for LATE s: the last values stay, dim (the problem itself is on the controller board).
"""
import math
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from datetime import date, datetime, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from .. import market, orders, ui
from ..api import ApiError, access_token, why
from ..timing import LATE, PACE, Trouble, age
from ..ui import clip
from .base import Link, need_session, parse_args, setup_window, until_answered
from .symbolbox import SYMBOL_CHARS, SymbolBox, default_px

CALLS = ["vol", "oi", "P(T)", "bid", "ask"]
PUTS = ["bid", "ask", "P(T)", "oi", "vol"]
SIDE_CHARS = {"vol": 6, "oi": 6, "P(T)": 4, "bid": 6, "ask": 6}  # a new window's; P(T): "100%", "37%", "<1%"
SIDE_KIND = {"vol": "other", "oi": "other", "P(T)": "other", "bid": "price", "ask": "price"}
SIDE_TOP = {"vol": 6, "oi": 6, "P(T)": 4}  # the others' max (vol, oi: 999999 covers any one strike)
SIDE_MIN = {"vol": 3, "oi": 3, "P(T)": 3, "bid": 4, "ask": 4}
STRIKE_CHARS, STRIKE_MIN = 8, 5  # the strike (a price column): 8 chars in a new (11-cell) window
SPOT_CHARS = 10  # the spot button's price: a longer one is cut with "…" (never rounded)
YEAR_S = 365.25 * 86400  # calendar time
PAD, GAP, SCROLL_PT = ui.TEXT_INSET - ui.MARGIN, 1, 10.0
CHUNK = 100            # symbols per market-data request
ITM_BG = "#151515"     # in-the-money cells
SPOT_HOVER = ui.SEL_HOVER  # the spot button under the pointer (as a selected button)
ET = ZoneInfo("America/New_York")

MIN_ROWS = 7  # the least height in grid cells (the other list widgets: ui.MIN_ROWS)
DEFAULT_CELLS = (11, 15)  # a new window's size in grid cells (cols, rows): the columns at SIDE_CHARS / STRIKE_CHARS, 1 char apart, fill it (also the optimal width)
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


def mid(q):
    """A quote's mid, or None unless it is two-sided (bid > 0, ask >= bid)."""
    bid, ask = pos((q or {}).get("bid")), pos((q or {}).get("ask"))
    return (bid + ask) / 2 if bid is not None and ask is not None and ask >= bid else None


def implied_spot(strikes, quotes):
    """The underlying price an expiration's options imply (put-call parity without carry: strike + call mid - put mid) at the strike where the call and put mids are closest; None if no strike has a two-sided call and put. For far expirations it is the forward price."""
    best = None
    for st in strikes:
        c, p = mid(quotes.get(st["call"])), mid(quotes.get(st["put"]))
        if c is None or p is None:
            continue
        if best is None or abs(c - p) < best[0]:
            best = (abs(c - p), st["strike"] + c - p)
    return None if best is None else best[1]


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


WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]  # (not %a: it follows the locale)


def exp_label(e, today, futures=False):
    """An expiration in the contract dropdown: option root, MM/DD, weekday, days left
    ("SPY 12/08 Tue 0d";
    the root tells SPXW from SPX, EW2 from ES)."""
    d = date.fromisoformat(e["date"])
    return f"{e['root']} {d:%m/%d} {WEEKDAYS[d.weekday()]} {(d - today).days}d"


CONTRACT_LABEL = "GOOGL 12/09 Wed 374d"  # the contract box shows this in full (a 5-letter root, 3-digit days)


def contract_px(root, font):
    """The contract box's width: CONTRACT_LABEL in full, besides the box's own frame, padding and arrow (ui.Dropdown)."""
    cw = tkfont.Font(font=font).measure("0")
    tmp = tk.Frame(root)
    d = ui.Dropdown(tmp, font, [], None, lambda v: None)
    d.pack()
    tmp.update_idletasks()
    arrow = d.arrow.winfo_reqwidth()
    tmp.destroy()
    return 2 + cw + len(CONTRACT_LABEL) * cw + cw + cw // 2 + arrow  # frame, label pad, text, arrow pads, arrow


def link_of(strike, side, ch):
    """The link-group symbol of a chain row's call / put (orders.Instrument.link)."""
    return strike[side] if ch["kind"] == "Future Option" else strike[f"{side}_streamer"]


def expires_at(e):
    """When an expiration's settlement price is set: futures options at their stop time; equity and index options at 16:00 ET on the day (AM-settled: 9:30 ET, the opening prints)."""
    if e["stops"] is not None:
        return e["stops"]
    d = date.fromisoformat(e["date"])
    return datetime(d.year, d.month, d.day, *((9, 30) if e["settlement"] == "AM" else (16, 0)), tzinfo=ET)


def touch_prob(spot, strike, iv, years):
    """P(T): the probability the underlying trades at strike before expiration, driftless
    lognormal (reflection): 2·N(-|ln(K/S)| / (σ√t)), σ the implied volatility, t in years. None without a spot, an IV or time left."""
    if not spot or not iv or years <= 0:
        return None
    z = abs(math.log(float(strike) / float(spot))) / (float(iv) * math.sqrt(years))
    return min(1.0, math.erfc(z / math.sqrt(2)))  # 2·N(-z) = erfc(z/√2)


def pt_text(p):
    if p is None:
        return "-"
    return "<1%" if p < 0.005 else f"{p * 100:.0f}%"


def side_cells(q, inst, spot=None, strike=None, years=0):
    """Cell texts of one option (q: its market-data item or None), by column name. P(T) from the option's own IV (tastytrade's "volatility"), as thinkorswim's per-option column."""
    if not q:
        return {c: "-" for c in CALLS}
    bid, ask = pos(q.get("bid")), pos(q.get("ask"))
    oi, vol = num(q.get("open-interest")), num(q.get("volume"))
    pt = touch_prob(spot, strike, pos(q.get("volatility")), years) if spot and strike else None
    return {"bid": "-" if bid is None else f"{bid:.{inst.decimals(bid)}f}",
            "ask": "-" if ask is None else f"{ask:.{inst.decimals(ask)}f}", "P(T)": pt_text(pt),
            "oi": "-" if oi is None else f"{int(oi)}",
            "vol": "-" if vol is None else f"{int(vol)}"}


class Options:
    def __init__(self, root, st):
        self.root, self.font = root, ui.pick_font(12)
        root.configure(bg=ui.BG)
        fnt = tkfont.Font(font=self.font)
        self.cw, self.rh = fnt.measure("0"), fnt.metrics("linespace") + 4
        self.bar = bar = tk.Frame(root, bg=ui.BG)
        bar.pack(fill="x", padx=ui.MARGIN, pady=(ui.MARGIN, 0))
        self.gbtn = ui.GroupButton(bar, st.get("group"), self.set_group, self.font)
        self.gbtn.pack(side="left", padx=(0, ui.CHIP_SPACE))
        long_ = contract_px(root, self.font)  # the contract box: CONTRACT_LABEL in full
        self.box = SymbolBox(bar, self.font, st.get("symbol"), self.open_symbol, lambda: self.cv.focus_set(),
                             width=SYMBOL_CHARS, px=default_px(root, self.font))  # every symbol box's (not the chart's)
        self.box.pack(side="left", padx=(0, ui.BOX_SPACE), ipady=3)
        self.exp = st.get("expiration")
        self.dd = ui.Dropdown(bar, self.font, [], self.exp, self.pick_exp, hint="contract")
        # as wide as the symbol box: a longer label is cut with "…" in the box; the list shows every label in full
        self.dd.configure(width=long_)
        self.dd.pack_propagate(False)
        self.dd.pack(side="left", padx=(0, ui.BOX_SPACE), fill="y")
        tk.Frame(root, bg=ui.GRID, height=1).pack(fill="x", padx=ui.MARGIN, pady=(4, 0))
        root.minsize(ui.min_width(root, DEFAULT_CELLS[0]), ui.min_height(root, MIN_ROWS))  # never narrower than a new window
        # optimal: every column and gap at its max (ui.columns)
        top = {c: ui.column_max(SIDE_KIND[c], SIDE_TOP.get(c)) for c in CALLS}
        ui.cap_content(root, max(self.width_for(top, ui.PRICE_MAX, ui.GAP_MAX) + 2 * ui.MARGIN,
                               ui.cells_size(root, *DEFAULT_CELLS)[0]))
        self.cv = tk.Canvas(root, bg=ui.BG, highlightthickness=0, width=self.width_for(SIDE_CHARS, STRIKE_CHARS),
                            height=420)
        self.cv.pack(fill="both", expand=True, padx=ui.MARGIN, pady=(4, ui.MARGIN))
        self.cv.bind("<Configure>", lambda e: self.draw())
        self.cv.bind("<MouseWheel>", self.on_scroll)
        self.carry = ui.Carry(self.cv, self.font, self.drop)  # a call / put dragged onto a chart
        # a redraw deletes the hovered items without a <Leave>: the pointer's moves and leaving the canvas end a hover that no longer matches what is under the pointer
        self.cv.bind("<Motion>", lambda e: self.check_hover(), add="+")
        self.cv.bind("<Leave>", lambda e: self.check_hover(gone=True), add="+")
        self.owners = {}           # canvas tag -> the call / put it belongs to (this draw)
        self.top, self.pos, self.center = 0, 0.0, True  # pos: where the fingers scrolled to (ui.scroll_rows)
        self.selected = None       # the selected option's link symbol (orders.Instrument.link)
        self.hover = None
        self.symbol = None         # the underlying shown (chain key: SPY, /ES)
        self.chain = None          # orders.chain() of it
        self.spot_inst = None      # the underlying's Instrument (its tick: the spot button's decimals)
        self.index_cal = None      # an index underlying's Calendar (when its value is calculated)
        self.loading = None        # (seq, result or exception) from a chain load
        self.seq = 0
        self.quotes = {}
        self.ok_at = None          # time.time() of the last quotes
        self.stale = False  # the quotes are old: dim
        self.dirty = True
        self.newer, self.chain_err = None, Trouble()
        self.open_symbol(st.get("symbol") or "SPY")
        threading.Thread(target=self.keep_chain, daemon=True).start()
        root.after(100, self.tick)

    def width_for(self, side, strike, gap=GAP):
        chars = 2 * sum(side.values()) + strike + gap * (2 * len(CALLS))
        return 2 * PAD + chars * self.cw

    # ---- underlying / expiration ----
    def open_symbol(self, raw):
        """An underlying (its chain, nothing selected) or an option (its underlying's chain at its expiration, the option selected)."""
        raw = raw.strip().upper()
        self.seq += 1
        seq = self.seq
        self.box.pending(raw)

        def load():
            opt = orders.instrument(raw) if (raw.startswith(".") or orders.OCC.match(raw)
                                             or orders.fut_option(raw)) else None
            try:
                ch = orders.chain(opt.underlying if opt else raw)
            except LookupError:  # no options: the chain shown goes (none: "no options")
                return seq, raw, None, None, None, None
            spot = None  # the underlying's tick (spot button): stocks / indexes need no lookup
            cal = None  # an index underlying's hours: when its own value is calculated
            if any(e["underlying_type"] == "Index" for e in ch["expirations"]):
                try:
                    cal = market.Calendar("index", market.load_holidays(access_token()),
                                          market.index_type(ch["underlying"]))
                except (LookupError, ValueError, TypeError):  # unknown: the options' implied price where there is one
                    cal = None
            if ch["kind"] == "Future Option":
                try:
                    spot = orders.instrument(ch["underlying"])  # front contract: the product's tick
                except LookupError:  # unknown: at least 2 decimals (show_price)
                    spot = None
            return seq, raw, ch, opt, spot, cal

        def work():
            try:
                got = until_answered(load, lambda: seq == self.seq, "chain", f"options {raw}")
                if got is not None:
                    self.loading = got
            except Exception as e:
                self.loading = (seq, raw, e, None, None, None)
        threading.Thread(target=work, daemon=True).start()

    def show_chain(self, raw, ch, opt=None, spot=None):
        self.chain, self.symbol, self.quotes = ch, ch["underlying"], {}
        self.spot_inst = spot if ch["kind"] == "Future Option" else orders.Instrument("Equity", "")
        self.box.show(ch["underlying"])
        self.root.title(ch["underlying"])  # the window's title: just the symbol
        if opt is not None:
            self.exp = opt.expiration
        exps = open_expirations(ch["expirations"])
        if not any(exp_key(e) == self.exp for e in exps):
            self.exp = exp_key(exps[0]) if exps else None
        self.set_exp(self.exp)
        self.selected = opt.link if opt is not None and self.exp == opt.expiration else None
        # the symbol as it came (a contract, /MCLF7, stays one: the chain's own name, /MCL, sent back would switch the group to the front contract); an option not shown: its underlying
        link.report(symbol=self.selected or (ch["underlying"] if opt else raw), expiration=self.exp)

    def show_none(self, raw):
        """A symbol without options: nothing of the chain before stays."""
        self.chain, self.symbol, self.selected, self.quotes = None, raw, None, {}
        self.box.show(raw)
        self.root.title(raw)
        self.dirty = True
        link.report(symbol=raw)

    def select(self, sym):
        """A call / put clicked: selected here, and the link group takes it."""
        if sym != self.selected:
            self.selected = sym
            self.dirty = True
            link.report(symbol=sym, expiration=self.exp)

    def trade(self, symbol):
        """A call / put click: every ungrouped trade window takes the contract, default form (none: nothing opens)."""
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
        self.dirty = True

    def keep_chain(self):
        """Have the chain shown read again once it is old (new strikes are listed during the day); a newer one is shown by tick() (thread)."""
        while True:
            time.sleep(PACE)
            old, sym = self.chain, self.symbol
            if old is None:
                continue
            try:
                ch = orders.chain(sym)
                self.chain_err.set(None)
            except Exception as e:  # (the one shown stays)
                self.chain_err.set(why(e))
                continue
            if ch is not old and self.chain is old:
                self.newer = (old, ch)

    def renew_chain(self, ch):
        """The same underlying's chain, read again: the rows on screen stay where they are."""
        e = self.expiration()
        row = e and e["strikes"][::-1][min(int(self.top // self.rh), len(e["strikes"]) - 1)]["strike"]
        self.chain = ch
        if e and (new := self.expiration()):
            before = [sum(s["strike"] > row for s in x["strikes"]) for x in (e, new)]
            self.pos += (before[1] - before[0]) * self.rh
            self.top += (before[1] - before[0]) * self.rh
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

    # ---- data ----
    def under_price(self, e):
        q = self.quotes.get(e["underlying"])
        if not q:
            return None
        return pos(q.get("mark")) or pos(q.get("last"))

    def spot(self, e):
        """(price, how): the chain's reference price. "own": the underlying's price; an index while its value isn't calculated (outside its hours, e.g. SPX overnight while its options trade): "implied", the options' price (implied_spot), or "old", its last value when they give none (drawn dim, no P(T) or in the money shading from it)."""
        own = self.under_price(e)
        if e["underlying_type"] != "Index":
            return own, "own"
        cal = self.index_cal
        if cal is not None and cal.session_at(int(time.time() * 1000)):
            return own, "own"
        imp = implied_spot(e["strikes"], self.quotes)
        if imp is not None:
            return imp, "implied"
        return own, "old" if own is not None else None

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
            link.want_quotes({})
            word = ("no open expirations" if self.chain is not None
                    else "no options" if self.symbol is not None else None)
            if word:
                cv.create_text(PAD, self.rh / 2, text=word, anchor="w", font=self.font, fill=ui.DIM)
            return
        inst = orders.Instrument(self.chain["kind"], "", ticks=e["ticks"])
        s, how = self.spot(e)
        stext = ("~" if how == "implied" else "") + orders.show_price(s, self.spot_inst)
        live = None if how == "old" else s  # P(T) and the in the money shading: not from an old value
        avail = (w - 2 * PAD) // self.cw  # the columns and their gaps
        start = [SIDE_CHARS[c] for c in CALLS] + [STRIKE_CHARS] + [SIDE_CHARS[c] for c in PUTS]
        mn = [SIDE_MIN[c] for c in CALLS] + [STRIKE_MIN] + [SIDE_MIN[c] for c in PUTS]
        kinds = [SIDE_KIND[c] for c in CALLS] + ["price"] + [SIDE_KIND[c] for c in PUTS]
        top = [ui.column_max(k, SIDE_TOP.get(c)) for k, c in zip(kinds, CALLS + ["strike"] + PUTS)]
        years = (expires_at(e) - datetime.now(timezone.utc)).total_seconds() / YEAR_S
        widths, gap = ui.columns(start, kinds, top, avail, 2 * len(CALLS), mn)
        xs, x = [], PAD
        for n in widths:
            xs.append(x)
            x += (n + gap) * self.cw
        strikes = e["strikes"][::-1]  # the largest at the top
        # rows: strikes, and the price line between the strikes above / below it; the header row stays at the top, the rows scroll under it
        rows = []
        atm = None
        for st in strikes:
            if s is not None and atm is None and st["strike"] <= s:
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
        kind = orders.QUOTE_KIND[self.chain["kind"]]
        shown = rows[first:last + 1]  # only the rows on screen are quoted
        if how in ("implied", "old") and atm is not None:  # an index not calculated: its price comes from the strikes next to it, on screen or not
            shown += rows[max(0, atm - 1):atm + 2]
        syms = list(dict.fromkeys(st[k] for t, st in shown if t == "strike" for k in ("call", "put")))
        if not syms and atm is None:  # price unknown yet: the middle strikes
            mid = len(strikes) // 2
            syms = [st[k] for st in strikes[max(0, mid - 10):mid + 10] for k in ("call", "put")]
        want = {orders.QUOTE_KIND[e["underlying_type"]]: [e["underlying"]]}
        want.setdefault(kind, []).extend(syms)
        link.want_quotes(want)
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
                cells = side_cells(q, inst, live, k_, years)
                itm = live is not None and (k_ < live if side == "call" else k_ > live)
                lsym = link_of(st, side, self.chain)
                bg = ITM_BG if itm else ui.BG
                # the whole side: a click selects this option (tag: no spaces allowed)
                stag = f"s{k}{side}"
                x0 = xs[i0] - gap * self.cw / 2 if i0 else 0
                x1 = xs[i0 + len(names) - 1] + widths[i0 + len(names) - 1] * self.cw + gap * self.cw / 2
                srect = cv.create_rectangle(x0, y, x1 if i0 == 0 else w, y + self.rh, fill=bg, outline="", tags=stag)
                texts = [self.text(xs[i0 + j], widths[i0 + j], ym, cells[c], ui.DIM if self.stale else ui.FG,
                                   True, tag=stag) for j, c in enumerate(names)]
                parts = {"srect": srect, "texts": texts, "bg": bg}
                # the whole side is one button (as a watchlist row): selected here, the link group takes the contract, and every ungrouped trade window (auto mid by default)
                self.hoverable(stag, lsym, None, parts, lambda l_=lsym: (self.select(l_), self.trade(l_)))
            i = len(CALLS)
            self.text(xs[i], widths[i], ym, strike_text(k_), ui.HI, False, center=True)
        if atm is not None:
            i = len(CALLS)
            self.spot_button(xs[i], widths[i], self.rh + atm * self.rh - self.top, stext, h,
                             ui.DIM if how == "old" or self.stale else ui.HI)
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
        """Hover over a call / put (as the orders and portfolio rows): while the pointer is on any of its cells, its background and text light up. Nothing stays highlighted after."""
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
        # click on release; dragged onto a chart / options / trade window, it takes the option (ui.Carry)
        cv.tag_bind(tag, "<Button-1>", lambda e: self.carry.start(e, lsym, on_click))
        paint()  # a redraw under the pointer keeps the highlight

    def spot_button(self, x, n, y, stext, h, fg=ui.HI):
        """The underlying's price (SPOT_CHARS at most), boxed like selected text, centered on the strike column (n chars) on its line between the strikes; when that line is scrolled out of view it stays at the top / bottom edge. Clicking it centers the chain on the price again."""
        cv = self.cv
        y = max(self.rh, min(y, h - self.rh))
        text = clip(stext, SPOT_CHARS)
        tw = len(text) * self.cw
        x0 = x + (n * self.cw - tw) / 2
        box = cv.create_rectangle(x0 - 4, y + 1, x0 + tw + 4, y + self.rh - 1, fill=ui.SEL_BG, outline="",
                                  tags="spot")
        cv.create_text(x0, y + self.rh / 2, text=text, anchor="w", font=self.font, fill=fg, tags="spot")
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

    def text(self, x, n, ym, text, fg, right, center=False, tag=None):
        text = clip(text, n)
        if center:
            x, anchor = x + n * self.cw / 2, "center"
        elif right:
            x, anchor = x + n * self.cw, "e"
        else:
            anchor = "w"
        return self.cv.create_text(x, ym, text=text, anchor=anchor, font=self.font, fill=fg, tags=tag or ())

    def drop(self, symbol, pid):
        """A call / put dropped on a window (process pid): a chart, options or trade window there takes the option, and its link group (session op drop)."""
        link.request({"op": "drop", "symbol": symbol, "pid": pid},
                     lambda r: r.get("ok") or self.flash(r.get("error", "failed")))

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
            if op == "set":
                if "group" in m:
                    self.set_group(m["group"])
                if m.get("symbol"):
                    self.open_symbol(m["symbol"])
            if op == "quotes":
                new, self.ok_at = {**self.quotes, **m["items"]}, time.time()
                if new != self.quotes:
                    self.quotes, self.dirty = new, True
        if self.loading:
            (seq, raw, res, opt, spot, cal), self.loading = self.loading, None
            if seq == self.seq:
                if isinstance(res, Exception):
                    self.box.failed(res.reasons() if isinstance(res, ApiError) else str(res))
                elif res is None:
                    self.show_none(raw)
                else:
                    self.index_cal = cal
                    self.show_chain(raw, res, opt, spot)
        if self.newer:
            (old, ch), self.newer = self.newer, None
            if old is self.chain:
                self.renew_chain(ch)
        err = self.chain_err.text()
        link.health("renew", f"option chain {self.symbol}: {err}" if err else None)
        if self.ok_at:
            stale = bool(link.quoted) and age(self.ok_at) > LATE
            if stale != self.stale:  # old quotes: dim (the board says why)
                self.stale, self.dirty = stale, True
        if self.dirty:
            self.dirty = False
            self.refresh_choices()
            self.draw()
        self.root.after(200, self.tick)


def main():
    global link
    wid, a = parse_args(lambda p: None)
    need_session(wid)
    st = a.state
    link = Link(wid)
    root = tk.Tk()
    root.title(st.get("symbol") or "options")  # (the underlying, once its chain has loaded)
    setup_window(root, link, st.get("geometry"), cells=DEFAULT_CELLS)
    Options(root, st)
    root.protocol("WM_DELETE_WINDOW", root.destroy)
    root.mainloop()


if __name__ == "__main__":
    main()
