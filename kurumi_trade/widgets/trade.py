"""Trade widget: place a stock, futures or option order. A vertical form: names left, value
boxes right.

- Toolbar: link group, symbol box (as the chart's); reset at the right: the form back to the
  defaults a new symbol gets (1, auto mid, day, auto, price at the mid; the side stays).
- type first.
- bid, mid, ask (REST snapshot each second; 2 decimals), then the price box (named price); clicking one puts it
  in the price box (the stop box for stop orders). The price box starts at the mid.
- pos (shares / contracts held) and avail (shares the buying power pays for at the
  entered price, the ask for market orders; futures: contracts the derivative buying power
  covers at one contract's margin, from a dry run), then the qty box (named qty); clicking one puts it in qty.
- Futures (/MES, /MESZ6) and futures options: prices step by the contract's tick; no session
  menu (day / good till canceled only; CME trades nearly around the clock).
- Options (.SPY261218C600, ./ESZ6 EW2Z6 261211C6040; usually from the options widget): prices
  step by the chain's tick tiers; avail: contracts the derivative buying power covers, from a
  dry run of one contract (premium and fees) at the mid, scaled to the order's price.
- time (in force), session. Sessions the symbol isn't traded in on tastytrade are dim in the
  session list and can't be picked (orders.sessions: stocks' overnight permission, the option
  underlying's session rules: XSP / SPX overnight, AAPL extended, most regular only). auto (the
  default): the widest of them for limit orders and auto mid, regular for market / stop orders
  (outside it orders are limit only); the box shows just "auto". Every row always
  shows; the ones the order doesn't use (price / stop by type, session for futures) are
  grayed out with their name and not sent.
  Defaults: auto mid, day, auto. auto mid (orders.AutoMid, run by the main
  session) buys / sells qty with a limit order at the mid (on the tick, toward the fill side),
  followed on every live quote: kept while the mid holds, else cancelled and placed again at the
  new mid, until filled or cancelled; the orders widget shows it as one order.
- The window keeps its size (resizable; text changing width doesn't move it); it only grows
  in height if its content needs more. Boxes and value buttons shrink with it until the value texts are 1 char apart; past their full
  width a wider window leaves space at the right.
- buy / sell place the order at once, through the main session (op "order"). Below a rule, the
  status section lists that order's messages, as the controller's problem board ("HH:MM:SS text"):
  placing, then one per change (routed, live, fills, filled / cancelled / rejected), warnings and
  a rejection's reason on their own lines; "no order status" (dim) before the first order. The
  session refreshes the orders before replying, so a push that came first (filled at once) is
  checked again once the reply names the order. Selling a long position closes it, selling with none opens a
  short; buying likewise closes a short.

Standalone (development, can't place orders): python3 -m kurumi_trade.widgets.trade [SYMBOL]
"""
import math
from decimal import Decimal, InvalidOperation
import re
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from datetime import datetime

from .. import orders, ui
from ..orders import TIF_LABEL, TYPE_LABEL
from ..api import ApiError
from .base import Link, parse_args, setup_window
from .symbolbox import FULL_SYMBOL_CHARS, SymbolBox, box_widths

QUOTE_EVERY = 1.0  # seconds between quote snapshots
QUOTE_STALE_S = 10  # no good quote for this long: a problem (health)
TYPES = [orders.AUTO_MID, "Limit", "Market", "Stop Limit", "Stop"]  # menu order; first = default
TIF_CHOICES = [("day", "day"), ("gtc", "good till canceled")]
SESSION_CHOICES = [("auto", "auto"), ("regular", "regular"), ("extended", "extended"), ("overnight", "overnight")]
TIF_API = {("day", "regular"): "Day", ("gtc", "regular"): "GTC",           # (tif, session) ->
           ("day", "extended"): "Ext", ("gtc", "extended"): "GTC Ext",     # API time-in-force
           ("day", "overnight"): "Ext Overnight", ("gtc", "overnight"): "GTC Ext Overnight"}
BP_EVERY = 5.0  # seconds between buying power refreshes
DEFAULT_TIF = ("day", "auto")  # (time, session); auto: the widest session the symbol trades in
NO_STATUS = "no order status"  # the status section while no order has been placed from here
MSG_FG = {"dim": ui.DIM, "fg": ui.FG, "hi": ui.HI, "dn": ui.DN}  # message colors (Text tags)
BUY_GAP = 4  # px between the buttons of a value row (bid / mid / ask, pos / avail, buy / sell)
DEFAULT_ROWS = 15  # a new window's height in grid cells (taller if the form needs it); its width:
                   # the fewest cells that fit the boxes at full width
PRICE_CHARS, QTY_CHARS = 8, 5  # the value rows are sized for prices up to 8 chars ("21000.25")
                               # and quantities up to 5 ("pos 10000"); longer ones widen them

link = None
net = {"sym": None, "ok_at": 0.0, "err": None}  # symbol whose quote poll_quotes() keeps in `quote`
quote = {}  # {"bidPrice", "askPrice"} of net["sym"]


def num(v):
    return v if isinstance(v, (int, float)) and not math.isnan(v) else None


def poll_quotes():
    """Quote of net["sym"] every QUOTE_EVERY seconds from the REST snapshot (orders.quote;
    auto mid prices from the session's live feed, REST only when that isn't live). The mid shown is rounded to the nearest tick; auto
    mid rounds a mid between ticks toward its side (up buying, down selling). (DXLink
    has no overnight quotes: there it keeps the last regular-hours quote.)"""
    while True:
        sym = net["sym"]
        if sym:
            try:
                b, a = orders.quote(sym)  # sym: an orders.Instrument
                if sym == net["sym"]:
                    quote.update(bidPrice=float(b), askPrice=float(a))
                    net["ok_at"], net["err"] = time.monotonic(), None
            except Exception as e:  # network hiccup / no quote: keep the last one (health shows it)
                net["err"] = e.reasons() if isinstance(e, ApiError) else f"{type(e).__name__}: {e}"
        time.sleep(QUOTE_EVERY)


def watch(sym):
    net["sym"] = sym
    net["ok_at"], net["err"] = time.monotonic(), None  # a new symbol's first quote is due
    quote.clear()


class Trade:
    def __init__(self, root, st):
        self.root, self.font = root, ui.pick_font(12)
        f = self.font
        root.configure(bg=ui.BG)
        self.sized = False  # the window got its fixed size (fit_window)
        self.symbol = None          # order symbol of self.inst
        self.inst = None            # orders.Instrument once resolved
        self.margin = None          # futures / options: (buying power one contract uses, at price)
        self.pos = None             # (signed shares, average open price) once loaded
        self.bp = None              # buying power for this kind of order (Decimal) once loaded
        self.last_oid = None        # order placed from here, followed on the status line
        self.reset_next = False     # the pending symbol came from a chart's trade button
        self.form_next = st.get("form")  # values to fill in once the symbol shows (portfolio / orders row)
        self.bp_err = None          # the last buying power load's failure (health)
        self.busy = False
        self.price_set = False      # the price box got its default (mid) for this symbol
        self.cell_text = {}
        # the boxes' full width (px): the long box width (symbolbox.box_widths), wider only if a
        # value row needs more at its rule (a long price)
        self.full_px = box_widths(root, f)[1]
        self.cw = tkfont.Font(font=f).measure("0")

        bar = tk.Frame(root, bg=ui.BG)
        bar.pack(fill="x", padx=ui.MARGIN, pady=(ui.MARGIN, 0))
        self.gbtn = ui.GroupButton(bar, st.get("group"), self.set_group, f)
        self.gbtn.pack(side="left", padx=(0, 4))
        self.box = SymbolBox(bar, f, st.get("symbol"), self.open_symbol, root.focus_set,
                             width=FULL_SYMBOL_CHARS)  # any symbol in full (futures options)
        self.box.pack(side="left", padx=(0, 12), ipady=3)
        # at the right: reset (the form back to this symbol's defaults)
        self.top_row = ui.ButtonRow(bar, f, [[("reset", self.reset_form, 3)]])
        self.top_row.pack(side="right")
        left = lambda: self.gbtn.winfo_reqwidth() + 4 + self.box.entry.box.winfo_reqwidth() \
            + ui.ButtonRow.BETWEEN * self.cw
        bar.bind("<Configure>", lambda e: self.top_row.fit(max(0, e.width - left())), add="+")
        tk.Frame(root, bg=ui.GRID, height=1).pack(fill="x", padx=ui.MARGIN, pady=(4, 0))

        form = tk.Frame(root, bg=ui.BG)
        form.pack(fill="both", padx=ui.MARGIN + 4, pady=(6, ui.MARGIN))
        form.columnconfigure(1, weight=1)
        self.rows = {}

        def row(name, text):
            lab = tk.Label(form, text=text, font=f, bg=ui.BG, fg=ui.FG, padx=0, anchor="w")
            cell = tk.Frame(form, bg=ui.BG)
            r = len(self.rows)
            lab.grid(row=r, column=0, sticky="w", padx=(0, 16), pady=3)
            cell.grid(row=r, column=1, sticky="we", pady=3)
            self.rows[name] = (lab, cell)
            return cell

        def value_box(cell, var, step):
            # - + inside the box at its right end: a button cluster (ui.ButtonRow, as the chart's
            # zoom); packed ahead of the text so it stays when the box (width 1) shrinks
            e = ui.entry(cell, f, 1, var)
            e.pack(side="left", fill="x", expand=True, ipady=2)
            pm = ui.ButtonRow(e.box, f, [[("-", lambda: step(-1), None), ("+", lambda: step(1), None)]])
            pm.pack(side="right", before=e)
            e.steppers = (pm.buttons["-"], pm.buttons["+"])
            for b in e.steppers:
                b.configure(pady=0)
            return e

        def value_buttons(cell, items, fg=ui.FG):
            """A row of buttons of one text each (bid / mid / ask, pos / avail): together as wide
            as the boxes (as buy / sell), one width, BUY_GAP apart, text centered (cut by
            fit_cells)."""
            out = {}
            for i, (k, cmd) in enumerate(items):  # buttons in even columns, BUY_GAP spacers between
                cell.columnconfigure(2 * i, weight=1, uniform="cell")
                if i:
                    cell.columnconfigure(2 * i - 1, minsize=BUY_GAP)
                out[k] = b = ui.TextButton(cell, k, cmd, f, fg=fg)
                b.configure(padx=0, bd=0, highlightthickness=0, anchor="center", width=1)
                b.grid(row=0, column=2 * i, sticky="we")
                b.bind("<Configure>", lambda e: self.fit_cells(), add="+")  # its width sets the cut
            return out

        # order type first
        self.type = st.get("type") if st.get("type") in TYPES else TYPES[0]
        self.type_dd = ui.Dropdown(row("type", "type"), f, [(t, TYPE_LABEL[t]) for t in TYPES], self.type,
                                   self.set_type)
        self.type_dd.pack(fill="x")

        # price: bid / mid / ask (click to use), then the price box; stop box for stop orders
        self.qbtns = value_buttons(row("quote", ""), [(k, lambda k=k: self.use_price(k))
                                                           for k in ("bid", "mid", "ask")])
        self.price, self.stop = tk.StringVar(), tk.StringVar()
        self.price_e = value_box(row("price", "price"), self.price, lambda d: self.step_price(self.price, d))
        self.price_e.bind("<Key>", lambda e: setattr(self, "price_set", True))
        self.stop_e = value_box(row("stop", "stop"), self.stop, lambda d: self.step_price(self.stop, d))
        # qty: pos / avail (click to use), then the qty box
        sb = value_buttons(row("shares", ""), [
            ("pos", lambda: self.use_qty(self.pos and abs(self.pos[0]))),
            ("avail", lambda: self.use_qty(self.available()))])
        self.posb, self.availb = sb["pos"], sb["avail"]
        self.qty = tk.StringVar(value=str(st.get("quantity", 1)))
        value_box(row("qty", "qty"), self.qty, self.step_qty)
        tif, sess = next((k for k, v in TIF_API.items() if v == st.get("tif")), DEFAULT_TIF)
        if st.get("session") in dict(SESSION_CHOICES):  # (auto isn't an API time in force)
            sess = st["session"]
        self.tif, self.session = tif, sess
        self.allowed = None  # the sessions the symbol trades in (orders.sessions), None: unknown
        self.tif_dd = ui.Dropdown(row("tif", "time"), f, TIF_CHOICES, tif, lambda v: self.set_tif(tif=v))
        self.tif_dd.pack(fill="x")
        self.sess_dd = ui.Dropdown(row("session", "session"), f, SESSION_CHOICES, sess,
                                   lambda v: self.set_tif(session=v))
        self.sess_dd.pack(fill="x")
        # the name column keeps the width of its longest name, whichever rows show
        name_w = max(lab.winfo_reqwidth() for lab, _ in self.rows.values())
        form.columnconfigure(0, minsize=name_w + 16)

        # buy / sell: filled, together as wide as the boxes above, BUY_GAP apart
        btns = tk.Frame(form, bg=ui.BG)
        btns.grid(row=len(self.rows), column=1, sticky="we", pady=(8, 0))
        btns.columnconfigure((0, 1), weight=1, uniform="side")
        self.buy = ui.FillButton(btns, "buy", lambda: self.place("buy"), f, ui.UP)
        self.sell = ui.FillButton(btns, "sell", lambda: self.place("sell"), f, ui.DN)
        self.buy.grid(row=0, column=0, sticky="we", padx=(0, BUY_GAP // 2))
        self.sell.grid(row=0, column=1, sticky="we", padx=(BUY_GAP - BUY_GAP // 2, 0))
        self.form = form
        form.bind("<Configure>", lambda e: self.fit_cells(), add="+")
        root.bind("<Configure>", self.cap_form, add="+")
        # the order status section: a rule under buy / sell, then the status ("no order status"
        # dim while there is none, as the controller's "no errors")
        tk.Frame(form, bg=ui.GRID, height=1).grid(row=len(self.rows) + 1, column=0, columnspan=2,
                                                  sticky="we", pady=(8, 0))
        # the last order's messages, as the controller's problem board: "HH:MM:SS text" lines (a
        # wrapped line continues under the text), select + Cmd-C; fills the window below the form
        # and scrolls when they don't fit
        form.pack_configure(pady=(6, 0))
        self.status = tk.Text(root, font=f, bg=ui.BG, fg=ui.FG, wrap="word", width=1, height=1, spacing1=2,
                              relief="flat", bd=0, highlightthickness=0, padx=0, pady=0, insertwidth=0,
                              selectbackground=ui.SEL_BG, selectforeground=ui.HI,
                              inactiveselectbackground=ui.SEL_BG, state="disabled")
        self.status.pack(fill="both", expand=True, padx=ui.MARGIN + 4, pady=(6, ui.MARGIN))
        self.status.tag_configure("line", lmargin2=9 * self.cw)
        for tag, fg in MSG_FG.items():
            self.status.tag_configure(tag, foreground=fg)
        self.msgs = []          # [(time, text, tag)] of the last order placed from here
        self.order_key = None   # its last shown (status, filled, error)
        self.orders_seen = []   # the last orders push (the reply to a place can come after it)
        self.show_msgs()

        self.update_cells()  # before the first sizing: the cells set the width
        self.set_type(self.type)
        self.sized = bool(st.get("geometry"))  # a saved size was restored by setup_window
        self.beside = st.get("beside")  # opened for another window (its geometry): go to its right
        self.qty.trace_add("write", lambda *a: link.report(quantity=self.qty.get()))
        self.resolved = None  # (symbol, error) from a resolve thread, picked up in tick()
        self.open_symbol(st.get("symbol") or "SPY")
        self.load_bp()
        root.after(100, self.tick)

    # ---- symbol ----
    def open_symbol(self, raw):
        def work():
            try:
                inst = orders.instrument(raw)
                inst.sessions = orders.sessions(inst)  # (looked up here, off the Tk thread)
                self.resolved = (inst, None)
            except (LookupError, ApiError, OSError, KeyError) as e:
                self.resolved = (None, str(e))  # (the box names the symbol)
        threading.Thread(target=work, daemon=True).start()

    def reset_inputs(self):
        """A new symbol starts from the defaults: 1, auto mid, day, auto (a size or type chosen
        for the last symbol may be wrong for this one)."""
        self.qty.set("1")
        self.tif, self.session = DEFAULT_TIF
        self.tif_dd.set(self.tif)
        self.sess_dd.set(self.session)
        self.type_dd.set(TYPES[0])
        self.set_type(TYPES[0])
        link.report(quantity="1", tif=self.api_tif(), session=self.session)

    def reset_form(self):
        """The form back to the defaults a new symbol gets (reset_inputs), price and stop
        cleared: the mid becomes the price again. The side stays the user's."""
        self.reset_inputs()
        self.price.set(""), self.stop.set("")
        self.price_set = False
        self.show_rows()

    def apply_form(self, f):
        """Fill the form from f (a portfolio row: quantity; an orders row: the order's quantity,
        type, time in force, price, stop), after the symbol's reset. The side stays the user's."""
        if f.get("quantity") is not None:
            self.qty.set(f"{Decimal(str(f['quantity'])).normalize():f}")
            link.report(quantity=self.qty.get())
        if f.get("type") in TYPES:
            self.type_dd.set(f["type"])
            self.set_type(f["type"])
        tif = next((k for k, v in TIF_API.items() if v == f.get("tif")), None)  # IOC etc: default kept
        if tif:
            self.tif, self.session = tif
            self.tif_dd.set(self.tif)
            self.sess_dd.set(self.session)
            self.set_tif()
        if f.get("price") and self.type in ("Limit", "Stop Limit"):
            self.price.set(str(f["price"]))
            self.price_set = True  # not replaced by the mid
        if f.get("stop") and self.type in ("Stop", "Stop Limit"):
            self.stop.set(str(f["stop"]))

    def show_symbol(self, inst):
        switching = self.inst is not None  # the first symbol keeps its saved state
        self.inst, self.symbol, self.pos, self.margin = inst, inst.symbol, None, None
        self.allowed = getattr(inst, "sessions", None)
        if self.session != "auto" and self.allowed and self.session not in self.allowed:
            self.session = "auto"  # (a restored choice this symbol can't use)
            self.sess_dd.set(self.session)
        if switching:
            self.reset_inputs()
        self.root.title(f"trade {inst.display}")
        self.box.show(inst.display)
        self.price.set(""), self.stop.set("")  # a price typed for the last symbol is wrong here
        self.price_set = False                # the new symbol's mid becomes the price
        watch(inst)
        self.load_position()
        self.show_rows()
        self.load_bp(again=False)
        link.report(symbol=inst.link)  # the group follows (charts, options)

    def load_position(self):
        inst = self.inst
        if inst is None:
            return

        def work():
            try:
                p = orders.position(inst)
            except (ApiError, OSError, KeyError):
                return
            if inst is self.inst:
                self.pos = p
        threading.Thread(target=work, daemon=True).start()

    def load_bp(self, again=True):
        """Refresh the buying power now and, with again, every BP_EVERY seconds. Futures and
        options: also the buying power of one contract (a dry run at the mid), once per symbol."""
        inst, mid = self.inst, self.quote_price("mid")
        need_margin = inst is not None and inst.type != "Equity" and mid and self.margin is None

        def work():
            try:
                bp = orders.buying_power(inst)
                m = (orders.margin(inst, "buy", inst.to_tick(mid)), inst.to_tick(mid)) if need_margin else None
            except (ApiError, OSError, KeyError, InvalidOperation, ValueError) as e:
                self.bp_err = e.reasons() if isinstance(e, ApiError) else f"{type(e).__name__}: {e}"
                return
            self.bp_err = None
            if inst is self.inst:
                self.bp = bp
                if m is not None:
                    self.margin = m
        threading.Thread(target=work, daemon=True).start()
        if again:
            self.root.after(int(BP_EVERY * 1000), self.load_bp)

    # ---- inputs ----
    def quote_price(self, k):
        b, a = num(quote.get("bidPrice")), num(quote.get("askPrice"))
        if k == "mid":  # to the nearest tick, halves up (auto mid rounds toward its side)
            return self.instr().mid(b, a) if b and a else None
        return b if k == "bid" else a

    def instr(self):
        return self.inst or orders.Instrument("Equity", "")

    def tick_size(self, p):
        return self.instr().tick_at(p)

    def to_tick(self, v):
        """A quote price as a valid order price (nearest tick, halves up)."""
        return self.instr().to_tick(v)

    def use_price(self, k):
        v = self.quote_price(k)
        if v is not None and self.type != "Market":
            (self.stop if self.type == "Stop" else self.price).set(f"{self.to_tick(v):f}")
            self.price_set = True

    def step_price(self, var, d):
        try:
            p = Decimal(var.get())
        except InvalidOperation:
            m = self.quote_price("mid")
            if m is None:
                return
            p = self.to_tick(m)
            d = 0
        var.set(f"{max(self.tick_size(p), p + d * self.tick_size(p)):f}")
        self.price_set = True

    def step_qty(self, d):
        try:
            q = int(self.qty.get())
        except ValueError:
            q = 0
        self.qty.set(str(max(1, q + d)))

    def set_type(self, t):
        self.type = t
        self.show_rows()
        link.report(type=t, tif=self.api_tif())  # (auto's session depends on the type)

    def show_rows(self):
        """Every row stays; the ones the order doesn't use are grayed out (name, box, - +) and
        ignored by place(): price / stop by type; session for stocks and equity options only (futures trade nearly
        around the clock; their orders are day or good till canceled)."""
        t, fut = self.type, self.instr().type not in ("Equity", "Equity Option")  # futures: no session
        # sessions the symbol doesn't trade in: dim, not pickable; auto names the one it picks
        self.sess_dd.set_off([] if self.allowed is None else [s for s in orders.SESSIONS if s not in self.allowed])
        for name, on in (("price", t in ("Limit", "Stop Limit")), ("stop", t in ("Stop", "Stop Limit")),
                         ("session", not fut)):
            lab, _ = self.rows[name]
            lab.configure(fg=ui.FG if on else ui.DIM)
            box = {"price": self.price_e, "stop": self.stop_e, "session": self.sess_dd}[name]
            if isinstance(box, ui.Dropdown):
                box.set_enabled(on)
            else:
                ui.set_enabled(box, on)
                for b in box.steppers:
                    b._set(disabled=not on)
        self.root.after(50, self.fit_window)

    def fit_window(self):
        """Give the window a fixed size, so it no longer follows its content (quote text
        changing width would move it); afterwards only grow it if the content needs more height."""
        r = self.root
        r.update_idletasks()
        if not r.winfo_ismapped():
            r.after(50, self.fit_window)
            return
        # the content's size (the window stops following it after its first grid snap)
        kids = r.pack_slaves()
        need_h = sum(c.winfo_reqheight() + ui.pad_total(c.pack_info().get("pady", 0)) for c in kids)
        self.update_cells()  # the boxes' full width (self.full_px), from the value rows
        if not self.sized:  # a new window: the fewest cells that fit the boxes at full width
            cols = next(c for c in range(1, 31) if ui.cells_size(r, c, 1)[0] >= self.width_at(self.full_px))
            w, h = ui.cells_size(r, cols, DEFAULT_ROWS)
            h = max(h, need_h)
            r.geometry(f"{w}x{h}{self.beside_pos(w, h)}")
            self.sized = True
        elif need_h > r.winfo_height():  # the width is the user's: cells shrink to fit it
            r.geometry(f"{r.winfo_width()}x{need_h}")
        r.minsize(self.width_at(self.least_px()), need_h)  # value texts 1 char apart; every row shown
        self.cap_form()

    def beside_pos(self, w, h):
        """"+X+Y" for a new window opened for another one (self.beside, its geometry): to its
        right, top aligned; against the screen's right / bottom edge where it doesn't fit. "" if
        there is none."""
        m = re.match(r"^(\d+)x(\d+)\+(-?\d+)\+(-?\d+)$", self.beside or "")
        if not m:
            return ""
        bw, _, bx, by = map(int, m.groups())
        left, top, sw, sh = ui.screen_area(self.root)
        x = min(bx + bw, int(left + sw) - w)
        y = min(by, int(top + sh) - h - ui.TITLE_BAR)
        return f"+{max(int(left), x)}+{max(int(top), y)}"

    def width_at(self, px):
        """Window width whose boxes are px wide."""
        return self.form.grid_bbox(0, 0)[2] + px + 2 * (ui.MARGIN + 4)

    def clusters(self):
        """Text lengths of the value rows' buttons: bid / mid / ask, pos / avail, buy / sell
        (prices and quantities at least their design length)."""
        t = {k: self.cell_text.get(k, k) for k in ("bid", "mid", "ask", "pos", "avail")}
        price = lambda k: max(len(t[k]), PRICE_CHARS)
        return [[price("bid"), len(t["mid"]), price("ask")],
                [max(len(t["pos"]), 4 + QTY_CHARS), max(len(t["avail"]), 6 + QTY_CHARS)],
                [len("buy"), len("sell")]]

    def row_width(self, space):
        """Width (px) of the widest value row when its closest texts are space chars apart (the
        button rule: one width per row, texts centered); every other row takes this width."""
        return max(len(n) * ui.cluster_width(self.cw, n, BUY_GAP, space * self.cw) + (len(n) - 1) * BUY_GAP
                   for n in self.clusters())

    def least_px(self):
        return self.row_width(1)

    def cap_form(self, e=None):
        """Boxes and buttons stop at their full width (three full cells): a wider window
        leaves empty space at the right instead of stretching them."""
        if e is not None and e.widget is not self.root:
            return
        extra = max(0, self.root.winfo_width() - self.width_at(self.full_px))
        pad = (ui.MARGIN + 4, ui.MARGIN + 4 + extra)
        if self.form.pack_info().get("padx") != pad:
            self.form.pack_configure(padx=pad)

    def update_cells(self):
        """Text of the bid / mid / ask / pos / avail cells: bid and ask their price, mid just
        "mid" (it sets the price to the mid), pos / avail with their name."""
        vals = {k: "-" if (v := self.quote_price(k)) is None else f"{self.to_tick(v):.{self.instr().decimals(v)}f}"
                for k in self.qbtns}
        if not self.price_set and self.quote_price("mid") is not None:  # default price: the mid
            self.price.set(f"{self.to_tick(self.quote_price('mid')):f}")
            self.price_set = True
        n = self.available()
        vals["pos"] = "-" if self.pos is None else f"{self.pos[0].normalize():f}"
        vals["avail"] = "-" if n is None else str(n)
        self.cell_text = {"bid": vals["bid"], "mid": "mid", "ask": vals["ask"],
                          "pos": f"pos {vals['pos']}", "avail": f"avail {vals['avail']}"}
        # full width: the widest value row at 2 chars between texts; never shrinking
        full = max(self.full_px, self.row_width(2))
        if full != self.full_px:
            self.full_px = full
            self.root.after(50, self.cap_form)  # new box width limit
        self.fit_cells()

    def fit_cells(self):
        """The bid / mid / ask and pos / avail texts, centered in their buttons; one that doesn't
        fit is cut with "…" so neighboring texts stay at least 1 char apart."""
        cw = self.cw
        for row in (list(self.qbtns), ["pos", "avail"]):
            btns = [self.posb, self.availb] if row[0] == "pos" else [self.qbtns[k] for k in row]
            full = [self.cell_text.get(k, k) for k in row]
            for i, (b, text) in enumerate(zip(btns, full)):
                w = b.winfo_width()
                if w > 1:  # inside its button, and 1 char from each neighbor's (full) text
                    n = w // cw
                    for j in (i - 1, i + 1):
                        if 0 <= j < len(full):
                            n = min(n, int(2 * (w + BUY_GAP - cw) / cw) - len(full[j]))
                    text = ui.clip(text, max(1, n))
                if b.cget("text") != text:
                    b.config(text=text)

    def use_qty(self, n):
        if n:
            self.qty.set(f"{n.normalize():f}" if isinstance(n, Decimal) else str(n))

    def set_tif(self, tif=None, session=None):
        self.tif, self.session = tif or self.tif, session or self.session
        link.report(tif=self.api_tif(), session=self.session)
        self.show_rows()

    def session_now(self):
        """The session the order goes in: the one picked, or auto's: the widest the symbol
        trades in for limit orders / auto mid, regular for market / stop orders."""
        if self.session != "auto":
            return self.session
        if self.type not in ("Limit", orders.AUTO_MID):
            return "regular"
        return (self.allowed or ["regular"])[-1]

    def api_tif(self):
        if self.instr().type not in ("Equity", "Equity Option"):  # futures, futures options
            return "GTC" if self.tif == "gtc" else "Day"
        return TIF_API[(self.tif, self.session_now())]

    def available(self):
        """Whole shares the buying power pays for at the order's price (futures: contracts its
        margin allows; options: contracts at one contract's cost scaled to the order's price),
        or None."""
        kind = self.instr().type
        if kind == "Future":
            return None if self.bp is None or not self.margin else max(0, int(self.bp / self.margin[0]))
        src = {"Limit": self.price, "Stop Limit": self.price, "Stop": self.stop}.get(self.type)
        live = self.quote_price("mid" if self.type == orders.AUTO_MID else "ask")
        try:
            p = Decimal(src.get()) if src else Decimal(str(live))
        except (InvalidOperation, ValueError):
            return None
        if self.bp is None or p <= 0:
            return None
        if kind != "Equity":  # options: one contract's cost, scaled to this price
            if not self.margin or self.margin[0] <= 0 or self.margin[1] <= 0:
                return None
            return max(0, int(self.bp / (self.margin[0] * p / self.margin[1])))
        return max(0, int(self.bp / p))

    # ---- orders ----
    def place(self, side):
        if self.busy or not self.symbol:
            return
        req = {"op": "order", "symbol": self.symbol, "side": side, "quantity": self.qty.get(),
               "type": self.type, "tif": self.api_tif()}
        if self.type in ("Limit", "Stop Limit"):
            req["price"] = self.price.get()
        if self.type in ("Stop", "Stop Limit"):
            req["stop"] = self.stop.get()
        self.busy = True
        self.last_oid, self.order_key, self.msgs = None, None, []  # the messages: this order's from now on
        self.say(f"placing {side} {self.qty.get()} {self.symbol} {TYPE_LABEL[self.type]}", "dim")
        link.request(req, self.placed)

    def placed(self, r):
        self.busy = False
        if not r.get("ok"):
            # refused: no order to follow. (Following the last one, its next feed update, e.g.
            # "cancelled", replaced this reason.)
            self.last_oid = None
            self.say(f"refused: {r.get('error', 'failed')}", "dn")
            return
        if "auto" in r:  # auto mid: followed through the orders pushes
            self.last_oid = r["auto"]["order_id"]
            self.show_order(r["auto"])
        else:
            self.last_oid = r["order"]["id"]
            self.show_order(orders.summary(r["order"]), [w.get("message") for w in r.get("warnings", [])])
            self.load_position()
        # the session refreshes the orders before it replies: their push (e.g. filled at once)
        # may have come first, and the feed only pushes changes, so look there too
        self.on_orders(self.orders_seen)

    def show_order(self, o, warnings=()):
        """A message per change of the followed order: the first names the order, the next ones
        its new status (routed, live, filled 1 @ 11.95, cancelled, rejected, ...), each with the
        time it was seen; warnings and the reason of a rejection as messages of their own."""
        key = (o["status"], o["filled"], o.get("error"))
        if key == self.order_key:
            return
        first, self.order_key = self.order_key is None, key
        st = o["status"].lower()
        if o["fill_price"] and o["filled"] not in ("0", ""):
            part = o["status"] != "Filled" and o["filled"] != str(o["quantity"])
            st += f" {o['filled']}{'/' + str(o['quantity']) if part else ''} @ {o['fill_price']}"
        if first:
            what = f"{o['action'].lower()} {o['quantity']} {o['symbol']} {TYPE_LABEL[o['type']]}"
            what += "".join(f" {v}" for v in (o["stop"], o["price"]) if v)
            st = f"{what} {TIF_LABEL[o['tif']]}: {st}"
        tag = "dn" if o["status"] == "Rejected" else "hi" if o["status"] == "Filled" else "fg"
        self.say(st, tag)
        for w in warnings:
            if w:
                self.say(w, "fg")
        if o.get("error"):
            self.say(o["error"], "dn")

    def say(self, text, tag):
        """Add a message (now) to the status section."""
        self.msgs.append((datetime.now().strftime("%H:%M:%S"), text, tag))
        self.show_msgs()

    def show_msgs(self):
        t = self.status
        t.configure(state="normal")
        t.delete("1.0", "end")
        if not self.msgs:
            t.insert("1.0", NO_STATUS, "dim")
        for i, (when, text, tag) in enumerate(self.msgs):
            t.insert("end", ("\n" if i else "") + f"{when} {text}", ("line", tag))
        t.configure(state="disabled")
        t.see("end")  # the newest message in view

    def on_orders(self, items):
        self.orders_seen = items
        o = next((o for o in items if o["order_id"] == self.last_oid), None)
        if o:
            self.show_order(o)
        if any(o["symbol"] == self.symbol for o in items):
            self.load_position()

    # ---- session ----
    def set_group(self, group):
        self.gbtn.set(group)
        link.report(group=self.gbtn.group)

    def on_session(self, m):
        op = m.get("op")
        if op == "close":
            self.root.destroy()
            return False
        if op == "raise":
            ui.raise_windows(m.get("below"))
        elif op == "orders":
            self.on_orders(m["orders"])
        elif op == "set":
            if "group" in m:
                self.set_group(m["group"])
            if m.get("symbol"):
                self.reset_next = bool(m.get("reset"))  # a chart's trade button: a fresh form
                self.form_next = m.get("form")           # a portfolio / orders row: filled in
                self.box.pending(m["symbol"])
                self.open_symbol(m["symbol"])
        return True

    def tick(self):
        for m in link.poll():
            if not self.on_session(m):
                return
        self.root.after(100, self.tick)
        old = net["sym"] and time.monotonic() - net["ok_at"] > QUOTE_STALE_S  # health
        link.health("quotes", f"quotes: {net['err'] or 'no update'}" if old else None)
        for b in self.qbtns.values():  # old quotes: bid / mid / ask dim, not usable (the board says why)
            if b.disabled != bool(old):
                b._set(disabled=bool(old))
        link.health("bp", f"buying power: {self.bp_err}" if self.bp_err else None)
        if self.resolved:
            (sym, err), self.resolved = self.resolved, None
            if err:
                self.box.failed(err)  # under the box; the status section is for orders
            elif sym.symbol != self.symbol:
                self.show_symbol(sym)  # a new symbol resets the form anyway
            else:
                self.box.show(sym.display)
                if self.reset_next:  # same symbol, from a chart's trade button: reset all the same
                    self.reset_form()
            if self.form_next and not err:
                self.apply_form(self.form_next)
                link.report(form=None)  # applied once; not part of the saved layout
            self.reset_next, self.form_next = False, None
        self.update_cells()
        for b in (self.buy, self.sell):
            b._set(disabled=self.busy or not self.symbol)


def main():
    global link

    def standalone_args(p):
        p.add_argument("symbol", nargs="?", default="SPY")
    wid, a = parse_args(standalone_args)
    st = a.state if wid is not None else {"symbol": a.symbol}
    link = Link(wid, want=["orders"])
    threading.Thread(target=poll_quotes, daemon=True).start()
    root = tk.Tk()
    root.title("trade")
    setup_window(root, link, st.get("geometry"))
    w = Trade(root, st)
    link.report(group=w.gbtn.group)
    root.protocol("WM_DELETE_WINDOW", root.destroy)
    root.mainloop()


if __name__ == "__main__":
    main()
