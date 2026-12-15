"""Trade widget: place a stock, futures or option order. A vertical form: names left, value
boxes right.

- Toolbar: link group, symbol box (as the chart's); reset at the right: every box cleared, the
  type mid (qty empty, day, the session now; the side stays).
- type first: a button per type, abbreviated as the orders list (mid mkt lmt stp stl,
  orders.TYPE_CODE), the chosen one selected (as the chart's bar size).
- bid, mid, ask (8 chars each in a new window, QUOTE_CHARS; a wider window widens the value column 3 chars at a time, a char each, up to QUOTE_MAX, step_width; centered in three buttons filling the value column; pushed by the session from the source auto mid prices from (quotes.Books): the live feed on every update where `orders.streamed` trusts it and it is live, else the REST snapshot once a second; mid: the plain mid (Instrument.mid, auto mid's) on the nearest tick), then the price box (named price); clicking one puts it
  in the price box (the stop box for stop orders), and turns an auto mid or market order into a
  limit order.
- Boxes the type doesn't use are grayed out and not sent (price: lmt, stl, bracket only; stop:
  stp, stl, bracket only; after, last: not under mid). Dim text in an empty box is what
  the order would go out with as it is (show_hints): price (price_now, sent when nothing is
  typed) lmt the mid now, exact (11.705 between ticks; sent rounded toward the fill side, side_price), while the quote is under PRICE_FRESH_S old; stl the stop
  (a limit at the stop); a bracket none; after the time now (ET); nothing where there is no such
  value (an empty one the order needs is refused). - + on an empty price steps from its dim
  value. A type picked is taken as meant: the boxes it grays out are emptied (set_type); what
  was emptied comes back when a later type uses that box again (a misclick undoes), forgotten
  with the form (new symbol, reset, an orders row). The placing line names the prices sent and
  where an implied one came from: "limit 4.05 (mid)", "stop limit 3.90 / 3.90 (limit = stop)". Defaults: qty empty (dim: the position while long, else avail; sent as shown), day, the session now (dim; empty when none), the
  rest empty. The type is the user's: the form switches it only on a bid / mid / ask click (mid /
  mkt -> lmt) and an if symbol confirmed under mid (-> mkt).
- pos (shares / contracts held) and avail (shares the buying power pays for at the
  entered price, the ask for market orders; futures: contracts the derivative buying power
  covers at one contract's margin, from a dry run; none from an old quote), then the qty box (named qty); clicking one puts it in qty. An empty qty goes out with its dim
  value (qty_now): pos while long (pos > 0), else avail; none while pos isn't loaded or avail is 0.
- Futures (/MES, /MESZ6) and futures options: prices step by the contract's tick; no session
  menu (day / good till canceled only; CME trades nearly around the clock).
- Options (.SPY261218C600, ./ESZ6 EW2Z6 261211C6040; usually from the options widget): prices
  step by the chain's tick tiers; avail: contracts the derivative buying power covers. Equity
  options: premium x 100 and fees (OPTION_FEE) each, worked out here; futures options: one
  contract's dry run at the mid (tastytrade adds margin to the premium), scaled to the order's
  price. Futures' and futures options' dry run goes out as soon as the first quote is in.
- time (in force), sess (session). Sessions the symbol isn't traded in on tastytrade are dim in the
  session list and can't be picked (orders.sessions: stocks' overnight permission, the option
  underlying's session rules: XSP / SPX overnight, AAPL extended, most regular only). Not
  picked, the box shows dim the session open now (session_now, orders.session_at: tastytrade's
  times), following the clock, when the symbol trades in it and the type can use it
  (tastytrade takes only limit and stop limit outside regular hours, options only limit: for
  the rest every other session is dim too, sessions_off); else empty, and an empty session is
  refused ("session: none"). The session now is the one open when the order goes out: now, or
  at the after time typed (send_at). Types tastytrade takes in regular hours only (market, stop; options
  stop limit too: regular_only): only regular can be picked (the rest dim in the list), the
  box showing it dim while open, empty while closed; one placed while the regular session isn't
  open then is refused, picked or not (tastytrade would hold it and fill it
  at the open, wherever that is). A session picked stays until reset / a new symbol. Every row always
  shows; the ones the order doesn't use (session for futures) are
  grayed out with their name and not sent.
  Defaults: auto mid, day, the session now. auto mid (orders.AutoMid, run by the main
  session) buys / sells qty with a limit order at the plain mid (on the tick, toward the fill
  side); kept while it is the best price on its side, outbid: cancelled and placed again at the
  mid of the quote that outbid it, until filled or cancelled; the orders widget shows it as one
  order.
- The window keeps its size (resizable); it never grows by itself. Boxes and value buttons
  shrink with it; a price that doesn't fit is cut with "…" (the button still uses the whole
  price). Past their full width a wider window leaves space at the right.
- after (ET, "09:45" or "12/11 09:45"; empty: now): tastytrade holds the order until then and
  sends it (rules route-after); grayed under auto mid (it can't wait); a bracket's sides both
  take it; reset with the form. No cancel time (until was removed: a day order's own end
  depends on its session, so the two could disagree unseen).
- if (a symbol box, empty: none) and last: two boxes, ≥ and ≤ fixed in them, a price each
  (orders.condition: the order waits at tastytrade, Contingent, until that symbol's last trade
  crosses the price, then is sent). One filled: a conditional order of the type picked. Both
  filled: a bracket (kind()), tastytrade's OCO closing the position (orders.build_bracket): it
  needs one limit and one stop, so the side the position gains on (orders.gain_side: the if
  symbol is the position or its underlying; long rises, a put by its underlying falling) is a
  limit at price, the side it loses on a stop market at stop; the type buttons are
  grayed; its session is regular (shown dim; sent Day / GTC: a resting closing order, accepted
  while closed). Refused when the gain side can't be told (an unrelated if symbol,
  no position). Only closing (tastytrade allows one closing order per stock / option position,
  contingent ones included). The if box is always usable (emptying it and confirming, Enter or a click outside, clears it, with its prices); an
  if symbol confirmed under auto mid makes the order market (auto mid can't wait on a
  condition; the last row is grayed under it); the type buttons are off in a bracket. Reset with the form. Its two orders are
  followed in the status section; an orders row of either side fills the bracket in.
- Under buy / sell, in the button: the buying power effect of buying and of selling this order, from a
  tastytrade dry run each (nothing placed; fees included; opening vs closing by the position),
  signed (-: buying power used). Priced at: auto mid the mid at that moment rounded toward the fill side (buy up, sell down, as it goes out), limit / stop limit
  the limit, stop the stop, market the far side at that moment (buying the ask, selling the bid). Dry run only for a new trade (a symbol typed, a row / block / chain / chart
  trade click) or a changed form value, DRY_WAIT after the last change; prices moving
  afterwards don't change it. Faded while a change hasn't been dry run yet; "-" for none (a
  price that isn't a number, selling more than held); a failed dry run goes to the board.
- buy / sell place the order at once, through the main session (op "order"). Below a rule, the
  status section lists that order's messages, as the controller's problem board ("HH:MM:SS text"):
  placing, then one per change (routed, live, fills, filled / cancelled / rejected), warnings and
  a rejection's reason on their own lines; "no order status" (dim) before the first order. The
  session refreshes the orders before replying, so a push that came first (filled at once) is
  checked again once the reply names the order. Selling a long position closes it, selling with none opens a
  short; buying likewise closes a short.

Standalone (development, can't place orders): python3 -m kurumi_trade.widgets.trade [SYMBOL]
"""
import json
import math
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
import re
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from datetime import datetime

from .. import market, orders, ui
from ..orders import TIF_LABEL, TYPE_LABEL
from ..api import ApiError
from .base import Link, parse_args, setup_window
from .symbolbox import FULL_SYMBOL_CHARS, SymbolBox, default_px, long_px

QUOTE_EVERY = 1.0  # standalone (no session): seconds between REST quote snapshots
QUOTE_STALE_S = 10  # no good quote for this long: a problem (health)
EXT_TYPES = ("Limit", "Stop Limit", orders.AUTO_MID)  # types tastytrade takes outside regular hours (dry runs)
OPTION_EXT_TYPES = ("Limit", orders.AUTO_MID)  # options: overnight stop / stop limit refused ("ineligible", dry run XSP)
PRICE_FRESH_S = 2  # an empty limit price goes out at the mid only while the quote is this fresh
TYPES = [orders.AUTO_MID, "Market", "Limit", "Stop", "Stop Limit"]  # menu order; first = default (a bracket: kind())
TIF_CHOICES = [("day", "day"), ("gtc", "good till canceled")]
SESSION_CHOICES = [("regular", "regular"), ("extended", "extended"), ("overnight", "overnight")]  # (none open: the box shows empty, not a choice)
TIF_API = {("day", "regular"): "Day", ("gtc", "regular"): "GTC",           # (tif, session) ->
           ("day", "extended"): "Ext", ("gtc", "extended"): "GTC Ext",     # API time-in-force
           ("day", "overnight"): "Ext Overnight", ("gtc", "overnight"): "GTC Ext Overnight"}
BP_EVERY = 5.0  # seconds between buying power refreshes
OPTION_MULT = 100  # equity options: shares per contract (only standard 100-share chains are listed)
OPTION_FEE = Decimal("1.12")  # equity options: fees per contract opened (dry run SPY: commission 1.00,
# clearing 0.10, regulatory 0.02; the commission's 10-contract cap per leg left out: avail errs low)
TIME_FMT = "%m/%d %H:%M:%S"  # the after box's dim time now (ET), as orders.order_time reads it
DRY_WAIT = 0.5  # s after the last form change before the buying power effect's dry runs
DEFAULT_TIF = ("day", None)  # (time, session picked); None: the session now (session_now)
NO_STATUS = "no order status"  # the status section while no order has been placed from here
MSG_FG = {"dim": ui.DIM, "fg": ui.FG, "hi": ui.HI, "dn": ui.DN}  # message colors (Text tags)
BUY_GAP = 4  # px between the buttons of a value row (bid / mid / ask, pos / avail, buy / sell)
DEFAULT_COLS, DEFAULT_ROWS = 5, 15  # a new window's size in grid cells (taller if the form needs it)
QUOTE_CHARS = 8  # bid / mid / ask: a price this long at most in a new window, cut with "…" past it;
QUOTE_MAX = 10   # a wider window widens the value column 3 chars at a time, each a char more, up to this
QTY_CHARS = 5  # pos / avail are sized for quantities up to 5 chars ("pos 10000"), longer ones
               # widen them; bid / mid / ask take the width of the prices shown

link = None
net = {"sym": None, "ok_at": 0.0, "err": None}  # Instrument whose quote is kept in `quote` (session pushes / poll_quotes())
quote = {}  # {"bidPrice", "askPrice", "bidSize", "askSize"} of net["sym"] (a size None: missing)


def num(v):
    return v if isinstance(v, (int, float)) and not math.isnan(v) else None


def poll_quotes():
    """Standalone only (no session to push quotes): the quote of net["sym"] every QUOTE_EVERY
    seconds from the REST snapshot (orders.quote). The mid shown is the plain mid rounded to
    the nearest tick; auto mid rounds it toward its side (up buying, down selling)."""
    while True:
        sym = net["sym"]
        if sym:
            try:
                b, a, bs, as_ = orders.quote(sym)  # sym: an orders.Instrument
                if sym == net["sym"]:
                    quote.update(bidPrice=float(b), askPrice=float(a), bidSize=bs, askSize=as_)
                    net["ok_at"], net["err"] = time.monotonic(), None
            except Exception as e:  # network hiccup / no quote: keep the last one (health shows it)
                net["err"] = e.reasons() if isinstance(e, ApiError) else f"{type(e).__name__}: {e}"
        time.sleep(QUOTE_EVERY)


def watch(sym):
    net["sym"] = sym
    net["ok_at"], net["err"] = time.monotonic(), None  # a new symbol's first quote is due
    quote.clear()
    link.send({"op": "quote", "symbol": sym.symbol})  # the session pushes it (push_quotes)


def on_quote(m):
    """A quote the session pushed ({"op": "quote", "symbol", "bid", "ask", "bid_size",
    "ask_size"} or "error")."""
    if not net["sym"] or m.get("symbol") != net["sym"].symbol:
        return  # (an older symbol's, sent before the switch)
    if m.get("error"):
        net["err"] = m["error"]  # keep the last quote (health shows it)
        return
    quote.update(bidPrice=float(m["bid"]), askPrice=float(m["ask"]), bidSize=m.get("bid_size"),
                 askSize=m.get("ask_size"))
    net["ok_at"], net["err"] = time.monotonic(), None


def bp_prices(type, price, stop, mid, far=None, side_mid=None):
    """The prices the buying power effect is estimated at: auto mid its mid now rounded toward
    the fill side, as it goes out (side_mid: buying up, selling down), market the far
    side now (far: buying the ask, selling the bid: where it fills), limit / stop limit / bracket
    their limit (empty: limit the mid, stop limit the stop, as they would go out), stop its stop.
    None while a quote it needs hasn't come; ValueError for a price that isn't a number."""
    if type == "Market":
        return None if far is None else [far]
    if type == orders.AUTO_MID:
        return None if side_mid is None else [side_mid]
    text = stop if type == "Stop" else price
    if not str(text).strip():  # an empty price goes out as price_now: limit the mid, stop limit the stop
        if type == "Limit":
            return None if mid is None else [mid]
        if type == "Stop Limit":
            text = stop
    try:
        return [Decimal(str(text).strip())]
    except InvalidOperation:
        raise ValueError(f"{'stop' if type == 'Stop' else 'price'}: not a number") from None


def bp_change(d):
    """A dry run's buying power change, signed: a debit (buying power used) negative."""
    bpe = d["buying-power-effect"]
    v = Decimal(bpe["change-in-buying-power"])
    return -v if bpe.get("change-in-buying-power-effect") == "Debit" else v


def bp_text(vals):
    """The buying power effect as shown: a dollar amount with cents ("-1234.50", "+12.00");
    "-" for none."""
    return f"{vals[0].quantize(Decimal('0.01'), ROUND_HALF_UP):+f}" if vals else "-"


class Trade:
    def __init__(self, root, st):
        self.root, self.font = root, ui.pick_font(12)
        f = self.font
        root.configure(bg=ui.BG)
        self.sized = False  # the window got its fixed size (fit_window)
        self.least_w = 0    # the window's least width (prices in full), as last set
        self.symbol = None          # order symbol of self.inst
        self.inst = None            # orders.Instrument once resolved
        self.margin = None          # futures / futures options: (buying power one contract uses, at price)
        self.margin_busy = False    # a margin dry run is out (one at a time)
        self.margin_after = 0.0     # monotonic time before which a failed one isn't tried again
        self.pos = None             # (signed shares, average open price) once loaded
        self.bp = None              # buying power for this kind of order (Decimal) once loaded
        self.last_oids = []         # orders placed from here (a bracket: its two), followed on the status line
        self.reset_next = False     # the pending symbol came from a chart's trade button
        self.form_next = st.get("form")  # values to fill in once the symbol shows (portfolio / orders row)
        self.bp_err = None          # the last buying power load's failure (health)
        self.busy = False
        self.bpe = {}               # side -> [buying power changes] of the last dry runs (bp row)
        self.bpe_due = None         # monotonic time of the last trade / form change not yet dry run
        self.bpe_gen = 0            # form changes so far: an older dry run's result is dropped
        self.bpe_err = None         # the last dry runs' failure (health)
        self.bpe_pos = False        # the position loaded since (tick: estimate again)
        self.bpe_done = None        # (gen, inst, effects, error) from a dry-run thread, for tick
        self.cell_text = {}
        # the boxes' full width (px): the long box width (symbolbox.long_px), wider only if a
        # value row needs more at its rule (a long price)
        self.full_px = long_px(root, f)
        self.quote_chars = QUOTE_CHARS  # bid / mid / ask at most (step_width)
        self.stepping = False
        self.cw = tkfont.Font(font=f).measure("0")

        bar = tk.Frame(root, bg=ui.BG)
        bar.pack(fill="x", padx=ui.MARGIN, pady=(ui.MARGIN, 0))
        self.gbtn = ui.GroupButton(bar, st.get("group"), self.set_group, f)
        self.gbtn.pack(side="left", padx=(0, ui.CHIP_SPACE))
        self.box = SymbolBox(bar, f, st.get("symbol"), self.open_symbol, root.focus_set,
                             width=FULL_SYMBOL_CHARS)  # any symbol in full (futures options)
        self.box.pack(side="left", padx=(0, ui.BOX_SPACE), ipady=3)
        # at the right: reset (the form back to this symbol's defaults)
        self.top_row = ui.ButtonRow(bar, f, [[("reset", self.reset_form, 3)]])
        self.top_row.pack(side="right")
        self.box.entry.set_px(default_px(root, f))  # every symbol search box's width (not the chart's)
        left = lambda: self.gbtn.winfo_reqwidth() + ui.CHIP_SPACE + self.box.entry.box.winfo_reqwidth()
        bar.bind("<Configure>", lambda e: self.top_row.fit(max(0, e.width - left()), box=True), add="+")
        tk.Frame(root, bg=ui.GRID, height=1).pack(fill="x", padx=ui.MARGIN, pady=(4, 0))

        form = tk.Frame(root, bg=ui.BG)
        form.pack(fill="both", padx=ui.MARGIN + 4, pady=(6, ui.MARGIN))
        form.columnconfigure(1, weight=1)
        self.rows = {}

        def row(name, text):
            lab = tk.Label(form, text=text, font=f, bg=ui.BG, fg=ui.FG, padx=0, anchor="w")
            cell = tk.Frame(form, bg=ui.BG)
            r = len(self.rows)
            lab.grid(row=r, column=0, sticky="w", padx=(0, self.cw), pady=3)  # 1 char to the boxes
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
        # a button per type (abbreviated, as the orders list), the chosen one selected
        self.type_btns = value_buttons(row("type", "type"), [(orders.TYPE_CODE[t], lambda t=t: self.set_type(t))
                                                             for t in TYPES])
        self.type_btns = {t: self.type_btns[orders.TYPE_CODE[t]] for t in TYPES}
        for t, b in self.type_btns.items():
            b.configure(text=orders.TYPE_CODE[t])  # (no padding spaces: centered in its button)

        # price: bid / mid / ask (click to use), then the price box; stop box for stop orders
        self.qbtns = value_buttons(row("quote", ""), [(k, lambda k=k: self.use_price(k))
                                                           for k in ("bid", "mid", "ask")])
        self.price, self.stop = tk.StringVar(), tk.StringVar()
        self.price_e = value_box(row("price", "price"), self.price, lambda d: self.step_price(self.price, d))
        self.stop_e = value_box(row("stop", "stop"), self.stop, lambda d: self.step_price(self.stop, d))
        for e in (self.price_e, self.stop_e):  # Enter: done with the box
            e.bind("<Return>", lambda ev: (self.root.focus_set(), "break")[-1], add="+")
        # qty: pos / avail (click to use), then the qty box
        sb = value_buttons(row("shares", ""), [
            ("pos", lambda: self.use_qty(self.pos and abs(self.pos[0]))),
            ("avail", lambda: self.use_qty(self.available()))])
        self.posb, self.availb = sb["pos"], sb["avail"]
        self.qty = tk.StringVar(value=str(st.get("quantity") or ""))
        self.qty_e = value_box(row("qty", "qty"), self.qty, self.step_qty)
        self.qty_e.bind("<Return>", lambda ev: (self.root.focus_set(), "break")[-1], add="+")
        self.qty_seen = None  # the quantity an order would go out with, as last estimated (tick)
        tif = next((k for k, v in TIF_API.items() if v == st.get("tif")), DEFAULT_TIF)[0]
        sess = None  # (a session picked isn't restored: the one now applies)
        self.tif, self.session = tif, sess  # session: the user's pick, None: the session now
        self.sess_shown = None  # what the session box shows (show_session)
        self.allowed = None  # the sessions the symbol trades in (orders.sessions), None: unknown
        self.tif_set = tif != DEFAULT_TIF[0]  # the time was entered (picked, an orders row): else the default, dim
        self.tif_dd = ui.Dropdown(row("tif", "time"), f, TIF_CHOICES, tif, self.pick_tif)
        self.tif_dd.set_demo(not self.tif_set)
        self.tif_dd.pack(fill="x")
        self.sess_dd = ui.Dropdown(row("session", "sess"), f, SESSION_CHOICES, "",
                                   lambda v: self.set_tif(session=v))
        self.sess_dd.pack(fill="x")
        # after: tastytrade sends the order only from this time (ET) on; empty: now (none for auto mid)
        self.after = tk.StringVar()
        self.after_e = ui.entry(row("after", "after"), f, 1, self.after)
        self.after_e.pack(fill="x", expand=True, ipady=2)
        self.after_e.bind("<Return>", lambda ev: (self.root.focus_set(), "break")[-1], add="+")
        # condition (optional): the order waits at tastytrade (status Contingent) until another
        # symbol's last trade crosses a price, then is sent. Empty if: no condition. (tastytrade
        # also has "cancel when met", op order if_action=cancel; not offered here: a dry run calls
        # that order Contingent too, so whether it works meanwhile is unverified.)
        self.cond = None           # (symbol, instrument-type) of the trigger, once resolved
        self.cond_resolved = None  # (raw, (symbol, type) or None, error) from a resolve thread
        self.cond_box = SymbolBox(row("if", "if"), f, "", self.pick_cond, root.focus_set, width=1,
                                  hint="", clearable=True)  # (no demo: empty, no condition)
        self.cond_box.pack(fill="x", expand=True, ipady=2)
        self.cleared = {}  # box -> the value a type switch emptied (set_type brings it back)
        self.cond_gen = 0  # if symbols picked so far: a lookup for an older pick is dropped
        # last: the trigger's last trade ≥ / ≤ a price, a box each (fixed ≥ / ≤ inside). One
        # filled: a conditional order (the order type's); both: a bracket (kind())
        cell = row("last", "last")
        cell.columnconfigure((0, 2), weight=1, uniform="cmp")
        cell.columnconfigure(1, minsize=BUY_GAP)
        self.gte_price, self.lte_price = tk.StringVar(), tk.StringVar()
        self.cmp_boxes = {}
        for i, (cmp, var) in enumerate((("gte", self.gte_price), ("lte", self.lte_price))):
            e = ui.entry(cell, f, 1, var)
            e.prefix = tk.Label(e.box, text=orders.CMP[cmp], font=f, bg=ui.BG, fg=ui.FG, padx=0, pady=0)
            e.prefix.pack(side="left", padx=(self.cw, 0), before=e)
            e.prefix.bind("<Button-1>", lambda ev, e=e: e.click())
            e.box.grid(row=0, column=2 * i, sticky="we", ipady=2)
            self.cmp_boxes[cmp] = e
            var.trace_add("write", lambda *a: self.cond_changed())
        self.was_bracket = False
        for var in (self.price, self.stop, self.qty):  # a value changed: estimate again
            var.trace_add("write", lambda *a: self.bp_stale())
        # the name column keeps the width of its longest name, whichever rows show
        name_w = max(lab.winfo_reqwidth() for lab, _ in self.rows.values())
        form.columnconfigure(0, minsize=name_w + self.cw)

        # buy / sell: filled, together as wide as the boxes above, BUY_GAP apart
        btns = tk.Frame(form, bg=ui.BG)
        btns.grid(row=len(self.rows), column=1, sticky="we", pady=(8, 0))
        btns.columnconfigure((0, 1), weight=1, uniform="side")
        # each with its buying power effect under its name (show_bp)
        self.buy = ui.FillButton(btns, "buy", lambda: self.place("buy"), f, ui.UP, sub=True)
        self.sell = ui.FillButton(btns, "sell", lambda: self.place("sell"), f, ui.DN, sub=True)
        self.bpl = {"buy": self.buy, "sell": self.sell}
        for b in (self.buy, self.sell):
            b.bind("<Configure>", lambda e: self.show_bp(), add="+")  # its width sets the cut
        self.buy.grid(row=0, column=0, sticky="we", padx=(0, BUY_GAP // 2))
        self.sell.grid(row=0, column=1, sticky="we", padx=(BUY_GAP - BUY_GAP // 2, 0))
        self.form = form
        form.bind("<Configure>", lambda e: self.fit_cells(), add="+")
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
        self.order_keys = {}    # order id -> its last shown (status, filled, error)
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
                orders.load_hours()  # (the stock session times: the session now)
                self.resolved = (inst, None)
            except (LookupError, ApiError, OSError, KeyError) as e:
                self.resolved = (None, str(e))  # (the box names the symbol)
        threading.Thread(target=work, daemon=True).start()

    def reset_inputs(self):
        """A new symbol starts from the defaults: qty empty (qty_now), auto mid, day, the session now
        (a size or type chosen for the last symbol may be wrong for this one)."""
        self.qty.set("")
        self.tif, self.session = DEFAULT_TIF
        self.tif_dd.set(self.tif)
        self.tif_set = False
        self.tif_dd.set_demo(True)
        self.show_session()
        self.clear_cond()  # (a condition set for the last symbol never carries over)
        self.after.set("")  # (nor does a send time)
        self.set_type(TYPES[0])
        self.cleared = {}  # (the last form's values never come back)
        link.report(quantity="", tif=self.api_tif(), session=self.session)

    def reset_form(self):
        """Every box cleared and the type mid (reset_inputs: qty empty, day, the session now), price and stop
        empty (their hints show the live mid / last). The side stays the user's."""
        self.reset_inputs()
        self.price.set(""), self.stop.set("")
        self.show_rows()

    def apply_form(self, f):
        """Fill the form from f (a portfolio row: quantity; an orders row: the order's quantity,
        type, time in force, price, stop), after the symbol's reset. The side stays the user's."""
        self.cleared = {}  # (nothing of the form before comes back)
        if f.get("quantity") is not None:
            self.qty.set(f"{Decimal(str(f['quantity'])).normalize():f}")
            link.report(quantity=self.qty.get())
        if f.get("type") in TYPES:
            self.set_type(f["type"])
        tif = next((k for k, v in TIF_API.items() if v == f.get("tif")), None)  # IOC etc: default kept
        if tif:
            self.tif, self.session = tif  # (the order's session, as picked)
            self.tif_dd.set(self.tif)
            self.tif_set = True
            self.tif_dd.set_demo(False)
            self.set_tif()
        bracket = f.get("type") == orders.BRACKET
        if bracket:  # (not a type button: both ≥ and ≤ make it; the type left is limit)
            self.set_type("Limit")
        if f.get("price") and (self.type in ("Limit", "Stop Limit") or bracket):
            self.price.set(str(f["price"]))
        if f.get("stop") and (self.type in ("Stop", "Stop Limit") or bracket):
            self.stop.set(str(f["stop"]))
        a = f.get("after")  # a send time still ahead
        if a and datetime.fromisoformat(str(a).replace("Z", "+00:00")).timestamp() > time.time():
            self.after.set(orders.time_text(a))
        # the condition(s) into the ≥ / ≤ boxes (a bracket: both, on one if symbol; a side on
        # another symbol than the first's can't be shown, and is left out)
        for c in (f.get("condition"), f.get("stop_condition")):
            if not c or c.get("action", "route") != "route" or self.type == orders.AUTO_MID:
                continue
            if self.cond and c["symbol"] != self.cond[0]:
                continue
            self.cond = (c["symbol"], c.get("instrument-type"))
            self.cond_box.show(orders.short_symbol(c["symbol"]))
            (self.gte_price if c["comparator"] == "gte" else self.lte_price).set(str(c["threshold"]))
        self.cleared = {}  # (the order's own values only)
        self.show_rows()

    # ---- condition ----
    def pick_cond(self, raw):
        """A trigger symbol picked in the if box ("": no condition: its ≥ / ≤ prices go too)."""
        self.cond_gen += 1
        gen = self.cond_gen
        if not raw:
            self.clear_cond()
            self.show_rows()
            return

        def work():
            try:
                got = (raw, orders.trigger(raw), None)
            except (LookupError, ApiError, OSError, KeyError) as e:
                got = (raw, None, str(e))
            if gen == self.cond_gen:  # (not cleared or replaced meanwhile)
                self.cond_resolved = got
        threading.Thread(target=work, daemon=True).start()

    def cond_prices(self):
        """The filled ≥ / ≤ boxes: {"gte": "700", "lte": "600"} (none while there is no if
        symbol, or for auto mid)."""
        if not self.cond or self.type == orders.AUTO_MID:
            return {}
        return {k: v for k, v in (("gte", self.gte_price.get().strip()), ("lte", self.lte_price.get().strip())) if v}

    def kind(self):
        """The order the form makes: its type, or a bracket when both ≥ and ≤ are filled."""
        return orders.BRACKET if len(self.cond_prices()) == 2 else self.type

    def cond_changed(self):
        """A ≥ / ≤ price typed: estimate again; the rows follow when it starts / stops being a bracket."""
        self.bp_stale()
        if (self.kind() == orders.BRACKET) != self.was_bracket:
            self.show_rows()

    def clear_cond(self):
        self.cond_gen += 1  # (a lookup still running is dropped)
        self.cond, self.cond_resolved = None, None
        self.cond_box.show("")
        self.gte_price.set("")
        self.lte_price.set("")

    def show_symbol(self, inst):
        switching = self.inst is not None  # the first symbol keeps its saved state
        self.inst, self.symbol, self.pos, self.margin = inst, inst.symbol, None, None
        self.margin_after = 0.0  # (a new symbol's dry run goes out at once)
        self.bpe = {}  # (the last symbol's effect isn't this one's)
        self.allowed = getattr(inst, "sessions", None)
        if self.session and self.allowed and self.session not in self.allowed:
            self.session = None  # (a choice this symbol can't use: the session now)
        if switching:
            self.reset_inputs()
        self.root.title(orders.option_label(inst.symbol) or inst.display)  # just the symbol (options in words)
        self.box.show(inst.display)
        self.price.set(""), self.stop.set("")  # a price typed for the last symbol is wrong here
        self.cleared = {}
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
                self.bpe_pos = True  # opening vs closing may differ now: estimate again (tick)
        threading.Thread(target=work, daemon=True).start()

    def load_bp(self, again=True):
        """Refresh the buying power now and, with again, every BP_EVERY seconds."""
        inst = self.inst

        def work():
            try:
                orders.load_hours()  # (kept current for the session now; cached)
                if inst is not None:
                    orders.sessions(inst)  # (options: today's session times, looked up again once old)
                bp = orders.buying_power(inst, BP_EVERY)  # (the portfolio's, if it has one this fresh)
            except (ApiError, OSError, KeyError, InvalidOperation, ValueError) as e:
                self.bp_err = e.reasons() if isinstance(e, ApiError) else f"{type(e).__name__}: {e}"
                return
            self.bp_err = None
            if inst is self.inst:
                self.bp = bp
        threading.Thread(target=work, daemon=True).start()
        if again:
            self.root.after(int(BP_EVERY * 1000), self.load_bp)

    def load_margin(self):
        """Futures and futures options: the buying power one contract uses, from a dry run of one
        at the mid (tastytrade's margin, not derivable from the price: a long /MES option used
        22.71 for a 17.50 premium), once per symbol, as soon as the first quote is in (tick).
        Equity options need none: premium x 100 and fees (available)."""
        inst = self.inst
        if (inst is None or inst.type not in ("Future", "Future Option") or self.margin is not None
                or self.margin_busy or time.monotonic() < self.margin_after
                or not (mid := self.quote_price("mid"))):
            return
        self.margin_busy = True

        def work():
            try:
                p = inst.to_tick(mid)
                m = (orders.margin(inst, "buy", p), p)
            except (ApiError, OSError, KeyError, InvalidOperation, ValueError) as e:
                self.bp_err = e.reasons() if isinstance(e, ApiError) else f"{type(e).__name__}: {e}"
                m, self.margin_after = None, time.monotonic() + BP_EVERY  # (tried again then)
            if inst is self.inst and m is not None:
                self.margin, self.bp_err = m, None
            self.margin_busy = False
        threading.Thread(target=work, daemon=True).start()

    # ---- inputs ----
    def quote_price(self, k):
        b, a = num(quote.get("bidPrice")), num(quote.get("askPrice"))
        if k == "mid":  # the plain mid, exact (between ticks when the spread is an odd number of
            # ticks): shown as is; an order rounds it toward its fill side when it goes out (side_price)
            return (Decimal(str(b)) + Decimal(str(a))) / 2 if b and a else None
        return b if k == "bid" else a

    def instr(self):
        return self.inst or orders.Instrument("Equity", "")

    def tick_size(self, p):
        return self.instr().tick_at(p)

    def exact_text(self, v):
        """A price in full: the tick's decimals at least, more when it lies between ticks (an
        exact mid: 11.705)."""
        d = Decimal(str(v))
        return f"{d:.{max(self.instr().decimals(d), -d.normalize().as_tuple().exponent)}f}"

    def side_price(self, v, side):
        """A limit price as it goes out: on the tick, rounded toward the fill side when it lies
        between ticks (buying up, selling down: an exact mid, as auto mid's)."""
        d = Decimal(str(v))
        return self.instr().mid(d, d, side)

    def to_tick(self, v):
        """A quote price as a valid order price (nearest tick, halves up)."""
        return self.instr().to_tick(v)

    def use_price(self, k):
        """bid / mid / ask clicked: the box the order uses takes it (stop: the stop box; limit,
        stop limit, bracket: the price box); auto mid and market have no price: they become
        limit orders (one of the two type switches the form makes; the other: pick_cond)."""
        v = self.quote_price(k)
        if v is None:
            return
        if self.kind() in (orders.AUTO_MID, "Market"):
            self.set_type("Limit")
        # (the mid exact, as shown: rounded toward the fill side when sent; a stop on the tick)
        (self.stop if self.kind() == "Stop" else self.price).set(
            f"{self.to_tick(v):f}" if self.kind() == "Stop" else self.exact_text(v))

    def step_price(self, var, d):
        """- + on the price or stop box: a tick down / up from its value; empty, from the value
        it shows dim (the price: the mid now), so its first click already moves it; a price
        between ticks (an exact mid) steps to the tick on that side; an empty stop (nothing
        shown) takes the mid on the nearest tick."""
        try:
            p = Decimal(var.get())
        except InvalidOperation:
            dim = self.price_now() if var is self.price else ""
            if dim:
                p = Decimal(dim)
            else:  # nothing shown dim (a stop, a bracket's price, an old quote): the mid itself
                m = self.quote_price("mid")
                if m is None or self.qbtns["mid"].disabled:
                    return
                p, d = self.to_tick(m), 0
        if d and self.to_tick(p) != p:  # between ticks: to the tick on that side
            var.set(f"{max(self.tick_size(p), self.side_price(p, 'buy' if d > 0 else 'sell')):f}")
            return
        var.set(f"{max(self.tick_size(p), p + d * self.tick_size(p)):f}")

    def price_now(self):
        """The limit price the order goes out at (what an empty price box shows dim): the box, or
        empty: limit the mid now, exact (rounded toward the fill side when sent: side_price),
        while the quote is under PRICE_FRESH_S old; stop
        limit the stop (a limit at the stop: the mid now would be on the wrong side of the market
        once it triggers); a bracket none. "": refused, "price: none entered"."""
        v = self.price.get().strip()
        if v:
            return v
        k = self.kind()
        if k == "Stop Limit":
            return self.stop.get().strip()
        if k != "Limit":
            return ""
        m = self.quote_price("mid")
        fresh = time.monotonic() - net["ok_at"] < PRICE_FRESH_S
        return "" if m is None or not fresh or self.qbtns["mid"].disabled else self.exact_text(m)

    def qty_now(self):
        """The quantity the order goes out with (what an empty qty box shows dim): the box, or
        empty: the position while long (pos > 0), else avail; "" (refused, "quantity: none
        entered") while the position isn't loaded yet (it could be either) or avail is unknown or 0."""
        v = self.qty.get().strip()
        if v:
            return v
        if self.pos is None:
            return ""
        if self.pos[0] > 0:
            return f"{self.pos[0].normalize():f}"
        n = self.available()
        return str(n) if n else ""

    def step_qty(self, d):
        try:
            q = int(Decimal(self.qty_now() or 0))  # (empty: from its dim value)
        except (InvalidOperation, ValueError):
            q = 0
        self.qty.set(str(max(1, q + d)))

    def set_type(self, t):
        """A type picked (by the user, or the form's two switches): taken as meant, so the boxes
        the new type doesn't use are emptied (a market order keeps no price, auto mid no
        condition or times): nothing grayed out holds a value. What it empties is kept (cleared)
        and comes back when a later type uses that box again, into an empty box, so a misclick
        undoes; forgotten with the form (a new symbol, reset, an orders row)."""
        self.type = t
        mid = t == orders.AUTO_MID
        boxes = {"price": (self.price, t not in ("Limit", "Stop Limit")),
                 "stop": (self.stop, t not in ("Stop", "Stop Limit")),
                 "after": (self.after, mid),
                 "gte": (self.gte_price, mid), "lte": (self.lte_price, mid)}
        if mid and self.cond:
            self.cleared["cond"] = self.cond
        for k, (var, off) in boxes.items():
            if off and var.get().strip():
                self.cleared[k] = var.get()
        if mid:
            self.clear_cond()
        if self.session and self.session in self.sessions_off():  # (a session picked that this type can't use)
            self.cleared["session"] = self.session
            self.session = None
        elif self.session is None and self.cleared.get("session") not in (None, *self.sessions_off()):
            self.session = self.cleared.pop("session")
        self.show_session()
        for k, (var, off) in boxes.items():
            if off:
                var.set("")
            elif k in self.cleared and not var.get().strip() and (k not in ("gte", "lte") or "cond" in self.cleared or self.cond):
                var.set(self.cleared.pop(k))
        if not mid and "cond" in self.cleared and self.cond is None:
            self.cond = self.cleared.pop("cond")
            self.cond_box.show(orders.short_symbol(self.cond[0]))
            for k in ("gte", "lte"):
                if k in self.cleared:
                    (self.gte_price if k == "gte" else self.lte_price).set(self.cleared.pop(k))
        self.bp_stale()
        self.show_rows()
        link.report(type=t, tif=self.api_tif(), session=self.session)  # (the session now depends on the type)

    def ext_types(self):
        """The order types tastytrade takes outside regular hours for this symbol."""
        return OPTION_EXT_TYPES if self.instr().type == "Equity Option" else EXT_TYPES

    def fut(self):
        """Futures and futures options: no session (day / good till canceled; CME trades nearly
        around the clock)."""
        return self.instr().type not in ("Equity", "Equity Option")

    def regular_only(self):
        """A stock / option order tastytrade takes in regular hours only: market, stop (options
        stop limit too), and a bracket (its losing side is a stop market). Only regular can be
        picked; the box stays available (the order uses a session)."""
        return not self.fut() and (self.kind() == orders.BRACKET or self.type not in self.ext_types())

    def sessions_off(self):
        """Sessions that can't be picked now: those the symbol doesn't trade in, and for the
        regular-only orders every one but regular (tastytrade refuses them)."""
        off = [] if self.allowed is None else [s for s in orders.SESSIONS if s not in self.allowed]
        if self.regular_only():
            off += [s for s in orders.SESSIONS if s != "regular" and s not in off]
        return off

    def send_at(self):
        """When the order goes out (epoch s): the after time typed, when it is a valid time ahead
        (not under auto mid); else None, now. The session is the one open then."""
        if self.type == orders.AUTO_MID:
            return None
        try:
            t = orders.order_time(self.after.get())
        except ValueError:
            return None
        return t.timestamp() if t else None

    def show_rows(self):
        """Every row stays; the ones the order doesn't use are grayed out (name, box, - +) and
        ignored by place(): price / stop by type; after and last under auto mid (the if
        box stays: a symbol confirmed there makes it market);
        session for stocks and equity options only (futures trade nearly around the clock; their
        orders are day or good till canceled)."""
        t, fut = self.type, self.fut()  # futures: no session
        # sessions the symbol doesn't trade in: dim, not pickable
        self.sess_dd.set_off(self.sessions_off())
        self.show_session()
        mid = t == orders.AUTO_MID  # (it places its own orders: nothing tastytrade could hold)
        br = self.was_bracket = self.kind() == orders.BRACKET  # (its type: a limit and a stop)
        for name, on in (("type", not br), ("after", not mid),
                         ("price", br or t in ("Limit", "Stop Limit")),
                         ("stop", br or t in ("Stop", "Stop Limit")),
                         ("session", not fut), ("if", True), ("last", not mid and self.cond is not None)):
            lab, _ = self.rows[name]
            lab.configure(fg=ui.FG if on else ui.DIM)
            boxes = {"type": [], "after": [self.after_e],
                     "price": [self.price_e], "stop": [self.stop_e],
                     "session": [self.sess_dd], "if": [self.cond_box.entry], "last": list(self.cmp_boxes.values())}[name]
            for box in boxes:
                if hasattr(box, "prefix"):
                    box.prefix.configure(fg=ui.FG if on else ui.DIM)
                if isinstance(box, ui.Dropdown):
                    box.set_enabled(on)
                else:
                    ui.set_enabled(box, on)
                    for b in getattr(box, "steppers", ()):
                        b._set(disabled=not on)
        self.show_types(br)
        self.root.after(50, self.fit_window)

    def show_types(self, bracket=False):
        """The type buttons: the chosen one selected; all off in a bracket (its type is fixed)."""
        for t, b in self.type_btns.items():
            off = bracket
            sel = not bracket and t == self.type
            if (b.selected, b.disabled) != (sel, off):
                b._set(selected=sel, disabled=off)

    def fit_window(self):
        """Give a new window its default size (DEFAULT_COLS x DEFAULT_ROWS cells), so it no longer
        follows its content. It never grows by itself afterwards: a price that doesn't fit is cut
        with "…" (fit_cells; clicking it still uses the whole price), and the least size never
        exceeds the window's own (macOS would widen it to the least)."""
        r = self.root
        r.update_idletasks()
        if not r.winfo_ismapped():
            r.after(50, self.fit_window)
            return
        # the content's size (the window stops following it after its first grid snap)
        kids = r.pack_slaves()
        need_h = sum(c.winfo_reqheight() + ui.pad_total(c.pack_info().get("pady", 0)) for c in kids)
        self.update_cells()  # the boxes' full width (self.full_px), from the value rows
        if not self.sized:  # a new window: DEFAULT_COLS x DEFAULT_ROWS cells
            w, h = ui.cells_size(r, DEFAULT_COLS, DEFAULT_ROWS)
            r.geometry(f"{w}x{h}{self.beside_pos(w, h)}")
            self.sized = True
            r.update_idletasks()
        least = self.width_at(self.least_px())  # the prices shown in full
        self.least_w = least
        # never narrower than a new window (DEFAULT_COLS); the height: down to where the rows
        # still show, but no least height above the window's own (that would grow it)
        r.minsize(ui.min_width(r, DEFAULT_COLS), min(need_h, r.winfo_height()))
        if not self.stepping:  # the value column follows the window's width (step_width)
            self.stepping = True
            r.bind("<Configure>", lambda e: e.widget is r and self.step_width(), add="+")
        self.step_width()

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

    def step_width(self):
        """The value column for the window's width: its width in a least wide window, and 3
        chars more (bid / mid / ask a char each) per 3 chars of window width past it, up to
        QUOTE_MAX chars each; past that (and between steps) the extra is empty space at the
        right (ui.cap_content). Never narrower than the other value rows in full (full_px)."""
        r, cw = self.root, self.cw
        base = self.width_at(0)  # the window less the value column
        col0 = ui.min_width(r, DEFAULT_COLS) - base
        k = max(0, min(QUOTE_MAX - QUOTE_CHARS, (r.winfo_width() - base - col0) // (3 * cw)))
        cap = self.width_at(max(col0 + 3 * cw * k, self.full_px))
        if (k, cap) != getattr(self, "step", None):
            self.step = (k, cap)
            self.quote_chars = QUOTE_CHARS + k
            ui.cap_content(r, cap, cells=False)
            self.update_cells()

    def width_at(self, px):
        """Window width whose boxes are px wide."""
        return self.form.grid_bbox(0, 0)[2] + px + 2 * (ui.MARGIN + 4)

    def clusters(self):
        """Text lengths of the value rows' buttons: bid / mid / ask (the prices shown),
        pos / avail (quantities at least QTY_CHARS), buy / sell."""
        t = {k: self.cell_text.get(k, k) for k in ("bid", "mid", "ask", "pos", "avail")}
        return [[len(t["bid"]), len(t["mid"]), len(t["ask"])],
                [max(len(t["pos"]), 4 + QTY_CHARS), max(len(t["avail"]), 6 + QTY_CHARS)],
                [len("buy"), len("sell")]]

    def row_width(self, space, quotes_apart=True, quotes=True):
        """Width (px) of the widest value row when its closest texts are space chars apart (the
        button rule: one width per row, texts centered); every other row takes this width.
        quotes_apart False: bid / mid / ask only need each price inside its own button (fit_cells
        doesn't keep them a char apart)."""
        def width(k, n):
            if k == 0 and not quotes_apart:
                return len(n) * max(n) * self.cw + (len(n) - 1) * BUY_GAP
            return len(n) * ui.cluster_width(self.cw, n, BUY_GAP, space * self.cw) + (len(n) - 1) * BUY_GAP
        return max(width(k, n) for k, n in enumerate(self.clusters()) if quotes or k)

    def least_px(self):
        """The least box width: every value row's texts in full (bid / mid / ask each inside its
        button; pos / avail and buy / sell 1 char apart)."""
        return self.row_width(1, quotes_apart=False)

    def show_hints(self):
        """Dim text in an empty box: the value the order would go out with as it is, nothing where
        there is none (a grayed box: none). Price: the mid now (price_now; none while the quote is
        old); after: the time now (ET), as an empty after sends it now."""
        k = self.kind()
        self.price_e.hint(self.price_now() if k in ("Limit", "Stop Limit", orders.BRACKET) else "")
        now = datetime.now(market.NY).strftime(TIME_FMT) if k != orders.AUTO_MID else ""
        self.after_e.hint(now)
        self.qty_e.hint("" if self.qty.get().strip() else self.qty_now())

    def update_cells(self):
        """Text of the bid / mid / ask / pos / avail cells: bid, mid and ask their price (the mid
        on the nearest tick), pos / avail with their name."""
        vals = {k: "-" if (v := self.quote_price(k)) is None else self.exact_text(v) if k == "mid"
                else f"{self.to_tick(v):.{self.instr().decimals(v)}f}" for k in self.qbtns}
        n = self.available()
        vals["pos"] = "-" if self.pos is None else f"{self.pos[0].normalize():f}"
        vals["avail"] = "-" if n is None else str(n)
        self.cell_text = {k: ui.clip(vals[k], self.quote_chars) for k in ("bid", "mid", "ask")}
        self.cell_text.update({"pos": f"pos {vals['pos']}", "avail": f"avail {vals['avail']}"})
        # the other value rows' full width (pos / avail, buy / sell at 2 chars between texts;
        # bid / mid / ask: step_width); never shrinking
        full = max(self.full_px, self.row_width(2, quotes=False))
        if full != self.full_px:
            self.full_px = full
            if self.stepping:  # the optimal width follows (a long quantity)
                self.root.after(50, self.step_width)
        if self.sized and self.width_at(self.least_px()) != self.least_w:  # longer / shorter prices
            self.least_w = self.width_at(self.least_px())
            self.root.after(50, self.fit_window)  # the least width follows (the window keeps its size)
        self.fit_cells()

    def fit_cells(self):
        """The bid / mid / ask and pos / avail texts, centered in their buttons; one that doesn't
        fit is cut with "…". bid / mid / ask: QUOTE_CHARS each whenever their buttons are that
        wide (a new window: 8 chars in about 58 px buttons, the texts a few px apart); pos /
        avail: also kept at least 1 char from the neighboring text."""
        cw = self.cw
        for row in (list(self.qbtns), ["pos", "avail"]):
            btns = [self.posb, self.availb] if row[0] == "pos" else [self.qbtns[k] for k in row]
            full = [self.cell_text.get(k, k) for k in row]
            for i, (b, text) in enumerate(zip(btns, full)):
                w = b.winfo_width()
                if w > 1:  # inside its button (pos / avail: and 1 char from each neighbor's full text)
                    n = w // cw
                    for j in (i - 1, i + 1) if row[0] == "pos" else ():
                        if 0 <= j < len(full):
                            n = min(n, int(2 * (w + BUY_GAP - cw) / cw) - len(full[j]))
                    text = ui.clip(text, max(1, n))
                if b.cget("text") != text:
                    b.config(text=text)

    def use_qty(self, n):
        if n:
            self.qty.set(f"{n.normalize():f}" if isinstance(n, Decimal) else str(n))

    def pick_tif(self, v):
        """The time picked in its box: entered, no longer the dim default."""
        self.tif_set = True
        self.tif_dd.set_demo(False)
        self.set_tif(tif=v)

    def set_tif(self, tif=None, session=False):
        """tif / session picked (session: a value, None: the session now; False: unchanged)."""
        self.tif = tif or self.tif
        if session is not False:
            self.session = session
        self.show_session()
        self.bp_stale()
        link.report(tif=self.api_tif(), session=self.session)
        self.show_rows()

    def session_now(self):
        """The session the order goes in: the one picked, or else the session open now
        (orders.session_at, tastytrade's times) when the symbol trades in it and the order type
        can use it (outside regular hours tastytrade takes only limit and stop limit, options only
        limit); "" (none: refused, "session: none") when it can't, or the times aren't loaded."""
        if self.fut():  # (no session: the row grayed, empty)
            return ""
        if self.kind() == orders.BRACKET:  # (a resting closing order: regular, sent Day / GTC)
            return "regular"
        if self.session is not None and self.session not in self.sessions_off():
            return self.session
        cur = orders.session_at(self.instr(), self.allowed, self.send_at()) if self.inst else None
        return cur if cur and cur not in self.sessions_off() else ""

    def show_session(self):
        """The session box: the session the order goes in, dim while it is the session now (not
        picked); follows the clock (tick)."""
        v = self.session_now()
        self.sess_dd.set_demo(v != self.session)  # (dim: not the user's pick)
        if v != self.sess_shown:
            self.sess_shown = v
            self.sess_dd.set(v)
            link.report(tif=self.api_tif())

    def api_tif(self):
        """The order's API time in force; None for a stock / option without a session."""
        if self.instr().type not in ("Equity", "Equity Option"):  # futures, futures options
            return "GTC" if self.tif == "gtc" else "Day"
        s = self.session_now()
        return TIF_API[(self.tif, s)] if s else None

    def available(self):
        """Whole shares the buying power pays for at the order's price (futures: contracts its
        margin allows; options: contracts at one contract's cost scaled to the order's price),
        or None."""
        kind = self.instr().type
        if kind == "Future":
            return None if self.bp is None or not self.margin else max(0, int(self.bp / self.margin[0]))
        k = self.kind()
        src = self.stop.get() if k == "Stop" else self.price_now() if k in ("Limit", "Stop Limit", orders.BRACKET) else None
        live = None if self.qbtns["mid"].disabled else self.quote_price("mid" if self.type == orders.AUTO_MID else "ask")
        try:
            p = Decimal(src) if src is not None else Decimal(str(live))
        except (InvalidOperation, ValueError):
            return None
        if self.bp is None or p <= 0:
            return None
        if kind == "Equity Option":  # premium and fees per contract
            return max(0, int(self.bp / (p * OPTION_MULT + OPTION_FEE)))
        if kind != "Equity":  # futures options: one contract's dry run, scaled to this price
            if not self.margin or self.margin[0] <= 0 or self.margin[1] <= 0:
                return None
            return max(0, int(self.bp / (self.margin[0] * p / self.margin[1])))
        return max(0, int(self.bp / p))

    # ---- buying power effect ----
    def bp_stale(self):
        """A trade came in or a form value changed: the shown effect is old (dim) until the
        dry runs for the form as it is now (bp_run, DRY_WAIT after the last change)."""
        self.bpe_gen += 1
        self.bpe_due = time.monotonic()
        self.show_bp()

    def bp_run(self):
        """Dry run buying and selling the form's order (tick: once DRY_WAIT has passed since the
        last change), at the prices bp_prices names. Prices moving afterwards don't rerun it:
        only a new trade or a form change does. Waits for the symbol, and the quote auto mid /
        market need."""
        if self.bpe_due is None or time.monotonic() - self.bpe_due < DRY_WAIT or self.inst is None:
            return
        inst, gen = self.inst, self.bpe_gen
        try:
            q = self.qty_seen = self.qty_now()
            dec = lambda v: None if v is None else Decimal(str(v))
            m = dec(self.quote_price("mid"))
            b, a = self.quote_price("bid"), self.quote_price("ask")
            side_mid = lambda side: self.instr().mid(b, a, side) if b and a else None  # (auto mid's price)
            prices = {side: bp_prices(self.kind(), self.price.get(), self.stop.get(), m, dec(self.quote_price(far)),
                                      side_mid(side))
                      for side, far in (("buy", "ask"), ("sell", "bid"))}
        except ValueError:
            prices = {"buy": [], "sell": []}
        if None in prices.values():
            return  # the quote isn't in yet
        self.bpe_due = None
        held = self.pos[0] if self.pos else 0
        stop = self.stop.get()
        if self.kind() == orders.BRACKET:  # the OCO as it would go (a side that can't close it: none)
            if orders.gain_side(inst, held, self.cond[0]) is None:
                prices = {"buy": [], "sell": []}  # (the session would refuse it: which side gains can't be told)
            make = lambda side, p: orders.build_bracket(inst, side, q, "Day", inst.to_tick(p), stop, held=held)
            dry = orders.preview_complex
        else:
            make = lambda side, p: orders.build(inst, side, q, "Limit", "Day", self.side_price(p, side), held=held)
            dry = orders.preview

        def work():
            out, err = {}, None
            for side in ("buy", "sell"):
                vals = []
                for p in prices[side]:
                    try:
                        body = make(side, p)
                    except (ValueError, InvalidOperation):
                        vals = []  # the form's own problem (qty, more than held): no estimate
                        break
                    try:
                        d = dry(body)
                    except ApiError as e:  # rejected dry runs still carry the effect
                        try:
                            d = json.loads(e.body)["data"]
                            d["buying-power-effect"]
                        except (ValueError, KeyError, TypeError):
                            err = e.reasons()
                            vals = []
                            break
                    except OSError as e:
                        err = f"{type(e).__name__}: {e}"
                        vals = []
                        break
                    try:
                        vals.append(bp_change(d))
                    except (KeyError, InvalidOperation, TypeError):
                        vals = []
                        break
                out[side] = vals
            self.bpe_done = (gen, inst, out, err)  # shown by tick (Tk only on its own thread)
        threading.Thread(target=work, daemon=True).start()

    def show_bp(self):
        """Each side's effect under its button's name, dim while it is old (a change not yet
        dry run) or missing; cut with "…" to the button (its text at least PAD_MIN in)."""
        if not hasattr(self, "bpl"):
            return  # (before the buttons exist)
        old = self.bpe_due is not None
        for side, b in self.bpl.items():
            text = bp_text(self.bpe.get(side))
            w = b.winfo_width()
            if w > 1:
                text = ui.clip(text, max(1, (w - 2 * ui.ButtonRow.PAD_MIN) // self.cw))
            b.set_sub(text, dim=old or text == "-")

    # ---- orders ----
    def place(self, side):
        if self.busy or not self.symbol:
            return
        kind, conds = self.kind(), self.cond_prices()
        if (kind != orders.BRACKET and self.regular_only()
                and orders.session_at(self.instr(), self.allowed, self.send_at()) != "regular"):
            # (tastytrade would hold it for the open and fill it there, wherever that is)
            when = "at the after time" if self.send_at() else "now"
            self.say(f"refused: regular session closed {when} ({orders.TYPE_CODE.get(self.type, self.type)}: regular hours only; lmt works)", "dn")
            return
        if kind != orders.BRACKET and self.api_tif() is None:  # (a bracket: day / gtc, no session)
            self.say("refused: session: none (the symbol doesn't trade now for this order: pick one)", "dn")
            return
        qty = self.qty_now()  # (empty: the dim value, pos or avail as shown)
        req = {"op": "order", "symbol": self.symbol, "side": side, "quantity": qty,
               "type": kind, "tif": "GTC" if kind == orders.BRACKET and self.tif == "gtc" else
               "Day" if kind == orders.BRACKET else self.api_tif()}
        shown = None  # a limit price between ticks as shown / typed (an exact mid), sent on the tick
        if kind in ("Limit", "Stop Limit", orders.BRACKET):
            req["price"] = self.price_now()  # (empty: the mid now, shown dim)
            if kind != orders.BRACKET:
                try:
                    p = Decimal(req["price"])
                except InvalidOperation:
                    p = None
                if p is not None and p > 0 and self.to_tick(p) != p:  # toward the fill side
                    shown, req["price"] = req["price"], f"{self.side_price(p, side):f}"
        if kind in ("Stop", "Stop Limit", orders.BRACKET):
            req["stop"] = self.stop.get()
        cond = ""
        if kind == orders.BRACKET:  # which side is the limit: the session (the gain side)
            req.update(if_symbol=self.cond[0], if_gte=conds["gte"], if_lte=conds["lte"])
            cond = " " + " or ".join(orders.condition_text({"symbol": self.cond[0], "comparator": c,
                                                            "threshold": conds[c]}) for c in ("gte", "lte"))
        elif conds:
            (cmp, price), = conds.items()
            req.update(if_symbol=self.cond[0], if_cmp=cmp, if_price=price)
            cond = " " + orders.condition_text({"symbol": self.cond[0], "comparator": cmp, "threshold": price})
        elif self.cond and self.type != orders.AUTO_MID:
            req.update(if_symbol=self.cond[0], if_cmp="gte", if_price="")  # (refused: no price)
        if kind != orders.AUTO_MID and self.after.get().strip():
            req["after"] = self.after.get().strip()
            cond += f" after {req['after']}"
        self.busy = True
        self.last_oids, self.order_keys, self.msgs = [], {}, []  # the messages: this order's from now on
        src = "" if self.qty.get().strip() or not qty else " (pos)" if self.pos and self.pos[0] > 0 else " (avail)"
        self.say(f"placing {side} {qty or 'none'}{src} {orders.short_symbol(self.symbol)} {self.prices_text(kind, req, shown)}{cond}", "dim")
        link.request(req, self.placed)

    def prices_text(self, kind, req, shown=None):
        """The order's type and the prices it goes out with, for the placing line; one the box
        didn't hold (the dim value) says where it came from: "limit 4.05 (mid)", "stop limit
        3.90 / 3.90 (limit = stop)", "bracket 4.20 / 3.80" (limit / stop); one between ticks
        (shown: an exact mid) sent on the tick toward the fill side says so: "limit 11.71 (mid
        11.705)", "limit 11.71 (11.705 to the tick)"."""
        p, stop = req.get("price") or "none", req.get("stop") or "none"
        implied = not self.price.get().strip() and req.get("price")
        if kind == "Limit":
            if shown:
                return f"limit {p} ({'mid ' if implied else ''}{shown}{'' if implied else ' to the tick'})"
            return f"limit {p}" + (" (mid)" if implied else "")
        if kind == "Stop Limit" and shown:
            return f"stop limit {stop} / {p} ({shown} to the tick)"
        if kind == "Stop Limit":
            return f"stop limit {stop} / {p}" + (" (limit = stop)" if implied else "")
        if kind == "Stop":
            return f"stop market {stop}"
        if kind == orders.BRACKET:
            return f"bracket {p} / {stop}"
        if kind == orders.AUTO_MID:
            return "auto mid"
        return TYPE_LABEL[kind]

    def placed(self, r):
        self.busy = False
        if not r.get("ok"):
            # refused: no order to follow. (Following the last one, its next feed update, e.g.
            # "cancelled", replaced this reason.)
            self.last_oids = []
            self.say(f"refused: {r.get('error', 'failed')}", "dn")
            return
        if "auto" in r:  # auto mid: followed through the orders pushes
            self.last_oids = [r["auto"]["order_id"]]
            self.show_order(r["auto"])
        else:
            placed = r["complex-order"]["orders"] if "complex-order" in r else [r["order"]]  # a bracket: both sides
            self.last_oids = [o["id"] for o in placed]
            warnings = [w.get("message") for w in r.get("warnings", [])]
            for i, o in enumerate(placed):
                self.show_order(orders.summary(o), () if i else warnings)
            self.load_position()
        # the session refreshes the orders before it replies: their push (e.g. filled at once)
        # may have come first, and the feed only pushes changes, so look there too
        self.on_orders(self.orders_seen)

    def show_order(self, o, warnings=()):
        """A message per change of the followed order: the first names the order, the next ones
        its new status (routed, live, filled 1 @ 11.95, cancelled, rejected, ...), each with the
        time it was seen; warnings and the reason of a rejection as messages of their own."""
        key = (o["status"], o["filled"], o.get("error"))
        old = self.order_keys.get(o["order_id"])
        if key == old:
            return
        first, self.order_keys[o["order_id"]] = old is None, key
        st = o["status"].lower()
        if o["fill_price"] and o["filled"] not in ("0", ""):
            part = o["status"] != "Filled" and o["filled"] != str(o["quantity"])
            st += f" {o['filled']}{'/' + str(o['quantity']) if part else ''} @ {o['fill_price']}"
        if first:
            what = f"{o['action'].lower()} {o['quantity']} {o['symbol']} {TYPE_LABEL[o['type']]}"
            what += "".join(f" {v}" for v in (o["stop"], o["price"]) if v)
            what += f" {TIF_LABEL[o['tif']]}" + (f" {orders.condition_text(o['condition'])}" if o.get("condition") else "")
            st = f"{what}: {st}"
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
        for o in items:
            if o["order_id"] in self.last_oids:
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
        if op == "orders":
            self.on_orders(m["orders"])
        elif op == "quote":
            on_quote(m)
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
        self.load_margin()  # (futures: once the first quote is in)
        self.show_session()  # (the session now follows the clock)
        if self.qty_seen is not None and self.qty_now() != self.qty_seen:
            self.qty_seen = None
            self.bp_stale()  # the implied quantity moved (pos loaded, avail with the price): estimate again
        self.show_hints()  # (the mid and the time move without a form change)
        old = net["sym"] and time.monotonic() - net["ok_at"] > QUOTE_STALE_S  # health
        link.health("quotes", f"quotes: {net['err'] or 'no update'}" if old else None)
        for b in self.qbtns.values():  # old quotes: bid / mid / ask dim, not usable (the board says why)
            if b.disabled != bool(old):
                b._set(disabled=bool(old))
        link.health("bp", f"buying power: {self.bp_err}" if self.bp_err else None)
        if self.cond_resolved:
            (_, cond, err), self.cond_resolved = self.cond_resolved, None
            if err:
                self.cond_box.failed(err)
            else:
                self.cond = cond
                self.cond_box.show(orders.short_symbol(cond[0]))
                if self.type == orders.AUTO_MID:  # (auto mid can't wait on a condition)
                    self.set_type("Market")
                self.show_rows()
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
            if not err:
                self.bp_stale()  # a new trade (the same symbol again too): estimate again
        if self.bpe_pos:
            self.bpe_pos = False
            self.bp_stale()
        if self.bpe_done:
            (gen, inst, out, err), self.bpe_done = self.bpe_done, None
            if gen == self.bpe_gen and inst is self.inst:  # (not for an older form or symbol)
                self.bpe, self.bpe_err = out, err
                self.show_bp()
        self.bp_run()
        link.health("bpe", f"buying power effect: {self.bpe_err}" if self.bpe_err else None)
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
    if not link.conn:  # standalone: no session pushes quotes
        threading.Thread(target=poll_quotes, daemon=True).start()
    root = tk.Tk()
    root.title(st.get("symbol") or "trade")
    setup_window(root, link, st.get("geometry"))
    w = Trade(root, st)
    link.report(group=w.gbtn.group)
    root.protocol("WM_DELETE_WINDOW", root.destroy)
    root.mainloop()


if __name__ == "__main__":
    main()
