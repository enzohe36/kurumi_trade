"""Orders widget: the account's orders of today, from any origin (this app, the website, a GTC
from earlier days). Working orders first, then finished ones; newest first within each.

- Top bar: link-group chip and the symbol box, a filter: empty (the default, also after a
  restart), every order; a symbol picked there, only its orders (matches()): a stock or index
  also shows its options, a futures root (/ES) its contracts and their options. Emptied and
  Enter: every order again. Only the box sets the filter: a pick there also goes to the link
  group (as a chart's symbol box), but a symbol from the group, or a row click, leaves the
  filter alone (as the watchlist and portfolio, nothing here takes the group's symbol).
- Rows act like buttons (highlighted while hovered, like the chart's trade button); clicking one
  gives its symbol to the widget's link group, as a watchlist row (its trade windows: form
  reset), and every ungrouped trade window gets the same order filled in (quantity, type, time
  in force, prices; not the side). With no ungrouped trade window, one opens (as the portfolio).
  Dragged (ui.Carry) onto a chart, options or trade window, a row gives it its symbol, and its
  link group follows (as a watchlist row); the click then acts on release.
- Header row, then a row per order: symbol, qty (signed: +5 buys, -5 sells; filled/quantity
  while partly filled, +2/5), type (lmt, mkt, stp, stl, mid; TYPE_CODE), price, no time in
  force, status (header "stat"; abbreviated: live, fill, cxl, rej, ...; STATUS_LABEL); x cancels a working
  order, and is grayed out (dim, no click) while that order can't be cancelled: a cancel already
  sent (status pend), or one the broker refuses (an order stuck In Flight at tastytrade). A
  finished order has no x. Numbers (qty, price) right-aligned, words left.
  Price, numbers only: a finished order with fills, its average fill (the status says fill);
  else the order's price: limit (lmt, stl), stop trigger (stp), auto mid's working limit
  (blank until priced), blank for market. Every price is on the nearest tick of its
  instrument (stocks: cents, 0.0001 below $1; futures and options: their tick, which the
  session attaches, orders.with_ticks).
- An auto-mid run is one row (its API orders merged by the session); x on it stops the run. A run
  that stopped with its order still working at the broker keeps that order's own status (sent,
  live) in the row until it is done, not the run's: it can still fill.
- Nothing to show: dim "no orders" where the rows would be.
- Columns: DEFAULT_CHARS in a new window; a wider one widens them by the table rules
  (ui.columns: gaps, price, symbol, others, a char each in turn, up to MAX_CHARS / ui.GAP_MAX).
  x after the last column, a gap apart; what's left over is at the right edge. Text longer than its column ends in "…". Trackpad scrolls.

The list comes from the main session ({"op": "orders"} pushes).
"""
import re
import tkinter as tk
import tkinter.font as tkfont
from decimal import Decimal

from .. import ui
from ..ui import clip
from ..orders import BRACKET, DONE, TYPE_CODE, Instrument, future_root, is_future_root, short_symbol, show_price
from .base import Link, need_session, parse_args, setup_window
from .symbolbox import FULL_SYMBOL_CHARS, SymbolBox, default_px
from .trade import DEFAULT_COLS, DEFAULT_ROWS

HEAD = ["symbol", "qty", "", "price", "stat"]  # header row (dim), as the portfolio's; type: no header (lmt, mkt: plain)
DEFAULT_CHARS = [7, 4, 3, 8, 4]   # at least; a new window (5 cells) is exactly this (room left: ui.columns)
KINDS = ["symbol", "other", "other", "price", "other"]
MAX_CHARS = [ui.column_max(k, m) for k, m in zip(KINDS, [None, 7, 3, None, 4])]  # qty: -25/100
MIN_CHARS = DEFAULT_CHARS         # narrower than a new window: never
# status, abbreviated as the price column
STATUS_LABEL = {"Received": "rcvd", "Routed": "sent", "In Flight": "sent", "Live": "live",
                "Contingent": "cond", "Cancel Requested": "pend", "Replace Requested": "pend",
                "Filled": "fill", "Cancelled": "cxl", "Expired": "exp", "Rejected": "rej", "Removed": "rmvd",
                "Partially Removed": "rmvd"}
RIGHT = {1, 3}                     # right-aligned columns: the numbers (qty, price)
PAD = ui.TEXT_INSET - ui.MARGIN                            # canvas points left and right of the text
GAP = 1                         # chars between columns, and before the x, in a new window (ui.columns)
SCROLL_PT = 10.0                # points moved per unit of scroll delta (as in the chart)
STATUS_FG = {"Filled": ui.HI, "Rejected": ui.DN, "Cancelled": ui.DIM, "Expired": ui.DIM,
             "Removed": ui.DIM, "Partially Removed": ui.DIM}

DEFAULT_CELLS = (DEFAULT_COLS, DEFAULT_ROWS)  # a new window's size in grid cells: a new trade window's
link = None


def fmt(o, p):
    """A price to its instrument's tick decimals (orders.show_price): stocks cents (4 decimals
    below $1), futures and options their own tick ("ticks", from the session); a non-stock whose
    tick is unknown: at least 2 decimals. Rounded, not snapped (an average fill lies between
    ticks); a price longer than the column is cut with "…" when drawn."""
    if p is None:
        return "?"
    grid = o.get("ticks")
    if grid:
        inst = Instrument(o.get("itype") or "Future", o["symbol"],
                          ticks=[(None if b is None else Decimal(b), Decimal(t)) for b, t in grid])
    elif o.get("itype", "Equity") == "Equity" and not o["symbol"].startswith("/"):
        inst = Instrument("Equity", "")
    else:
        inst = None
    return show_price(p, inst)


def price_text(o):
    """The price column, numbers only: the average fill of a finished order with fills; else
    its limit (lmt, stl, auto mid's working limit), its stop trigger (stp); blank when it has
    none (market, auto mid not priced yet)."""
    if o["status"] in DONE and o["fill_price"]:
        return fmt(o, o["fill_price"])
    p = o.get("stop") if o["type"] == "Stop" else o.get("price")
    return "" if p is None or o["type"] == "Market" else fmt(o, p)


def qty_text(o):
    """The quantity, signed by side (+ buys, - sells); filled/quantity only while part of it is
    filled (all or none: the status tells which)."""
    f, q = str(o["filled"]), str(o["quantity"])
    sign = "-" if o["side"] == "sell" else "+"
    return sign + (f"{f}/{q}" if f not in ("0", q) else q)


def cells(o):
    return [short_symbol(o["symbol"]), qty_text(o), TYPE_CODE.get(o["type"], o["type"].lower()), price_text(o),
            STATUS_LABEL.get(o["status"], o["status"].lower())]


def matches(o, f):
    """Order o is one of filter f's: the symbol itself (/ESZ26 as /ESZ6, an option in its short
    form), an option on it (the order's underlying), or for a futures root (/ES) its contracts
    and their options. An empty filter: every order."""
    f = re.sub(r"^(/[A-Z0-9]+?[FGHJKMNQUVXZ])\d(\d)$", r"\1\2", (f or "").strip().upper())
    if not f:
        return True
    sym, und = str(short_symbol(o["symbol"])).upper(), str(o.get("underlying") or "").upper()
    if f in (sym, und):
        return True
    return is_future_root(f) and f in (future_root(sym), future_root(und))


def form_of(o, items=()):
    """The trade form for the same order as o: quantity, type, time in force, limit / stop price
    (auto mid: no price, it follows the mid), its condition. The side stays the user's choice.
    A bracket's side (items: the list, for the other side): the bracket, its limit and stop and
    each side's condition."""
    cid = o.get("complex_id")
    sides = {x["type"]: x for x in items if cid and x.get("complex_id") == cid}
    if "Limit" in sides and "Stop" in sides:
        lim, stp = sides["Limit"], sides["Stop"]
        return {"quantity": o["quantity"], "type": BRACKET, "tif": o["tif"], "price": lim.get("price"),
                "stop": stp.get("stop"), "condition": lim.get("condition"), "stop_condition": stp.get("condition")}
    f = {"quantity": o["quantity"], "type": o["type"], "tif": o["tif"], "condition": o.get("condition"),
         "after": o.get("after")}
    if o["type"] != "Auto Mid":
        f.update(price=o.get("price"), stop=o.get("stop"))
    return f


class Orders:
    def __init__(self, root, st):
        self.root, self.font = root, ui.pick_font(12)
        root.configure(bg=ui.BG)
        self.items, self.cancelling = [], set()
        self.stale = False  # they are old: dim
        fnt = tkfont.Font(font=self.font)
        self.cw, self.rh = fnt.measure("0"), fnt.metrics("linespace") + 4  # char width, row height
        self.filter = ""  # the symbol box's pick: only its orders ("": every order)
        bar = tk.Frame(root, bg=ui.BG)
        bar.pack(fill="x", padx=ui.MARGIN, pady=(ui.MARGIN, 0))
        self.gbtn = ui.GroupButton(bar, st.get("group"), self.set_group, self.font)
        self.gbtn.pack(side="left", padx=(0, ui.CHIP_SPACE))
        self.box = SymbolBox(bar, self.font, "", self.set_filter, lambda: self.cv.focus_set(), width=FULL_SYMBOL_CHARS,
                             hint="symbol", px=default_px(root, self.font), clearable=True)  # every symbol box's (not the chart's)
        self.box.pack(side="left", ipady=3)
        tk.Frame(root, bg=ui.GRID, height=1).pack(fill="x", padx=ui.MARGIN, pady=(4, 0))
        full = self.width_for(DEFAULT_CHARS)
        root.minsize(ui.min_width(root, DEFAULT_CELLS[0]), ui.min_height(root))  # never narrower than a new window
        # optimal: every column in full, and a new window's width (the columns fill it)
        ui.cap_content(root, max(self.width_for(MAX_CHARS, ui.GAP_MAX) + 2 * ui.MARGIN, ui.cells_size(root, *DEFAULT_CELLS)[0]))
        self.cv = tk.Canvas(root, bg=ui.BG, highlightthickness=0, width=full, height=200)
        self.cv.pack(fill="both", expand=True, padx=ui.MARGIN, pady=(4, ui.MARGIN))
        self.cv.bind("<Configure>", lambda e: self.draw())
        self.cv.bind("<MouseWheel>", self.on_scroll)  # trackpad, vertical
        self.carry = ui.Carry(self.cv, self.font, self.drop)  # a row dragged onto a chart / options / trade
        self.top = 0  # points scrolled down
        self.pos = 0.0  # where the fingers scrolled to (ui.scroll_rows); top: drawn at
        self.hover = None  # the hovered row's key (order id)
        root.after(100, self.tick)

    def cancel(self, oid):
        self.cancelling.add(oid)
        self.draw()

        def done(r):
            self.cancelling.discard(oid)
            if not r.get("ok"):
                self.flash(f"cancel #{oid}: {r.get('error')}")
            self.draw()
        link.request({"op": "cancel", "order_id": oid}, done)

    def avail(self, w):
        """Chars for the columns and their gaps in a canvas w px wide (less the x)."""
        return (w - 2 * PAD) // self.cw - 1

    def width_for(self, cols, gap=GAP):
        """Canvas width that shows columns of these widths, their gaps and the x."""
        return 2 * PAD + (sum(cols) + gap * len(cols) + 1) * self.cw

    def on_scroll(self, e):
        if not e.delta:
            return
        self.pos -= e.delta * SCROLL_PT  # content follows the fingers
        self.draw()

    def set_filter(self, sym):
        """A pick in the symbol box: only its orders show, and the link group takes it ("":
        every order, nothing to the group)."""
        self.filter = sym.strip().upper()
        self.box.show(self.filter)
        self.top = self.pos = 0
        self.draw()
        if self.filter:
            link.request({"op": "link_symbol", "symbol": self.filter},
                         lambda r: r.get("ok") or self.flash(r.get("error", "failed")))

    def drop(self, symbol, pid):
        """A row dropped on a window (process pid): a chart, options or trade window there takes
        the symbol, and its link group (session op drop)."""
        link.request({"op": "drop", "symbol": symbol, "pid": pid},
                     lambda r: r.get("ok") or self.flash(r.get("error", "failed")))

    def set_group(self, group):
        self.gbtn.set(group)
        link.report(group=self.gbtn.group)

    def draw(self):
        cv = self.cv
        cv.delete("all")
        items = [o for o in self.items if matches(o, self.filter)]
        rows = [cells(o) for o in items]
        w, h = cv.winfo_width(), cv.winfo_height()
        if not rows:  # dim "no orders" where the rows would be, as the portfolio's "no positions"
            self.top = self.pos = 0
            cv.create_text(PAD, self.rh / 2, text=f"no {self.filter} orders" if self.filter else "no orders",
                           anchor="w", font=self.font, fill=ui.DIM)
            return
        self.pos, self.top = ui.scroll_rows(self.pos, self.rh, (len(rows) + 1) * self.rh, h, self.top)
        avail = self.avail(w)
        widths, gap = ui.columns(DEFAULT_CHARS, KINDS, MAX_CHARS, avail, len(DEFAULT_CHARS), MIN_CHARS)
        x, ym = PAD, self.rh / 2 - self.top
        for i, (text, cw) in enumerate(zip(HEAD, widths)):
            right = i in RIGHT
            cv.create_text(x + cw * self.cw if right else x, ym, text=clip(text, cw),
                           anchor="e" if right else "w", font=self.font, fill=ui.DIM)
            x += (cw + gap) * self.cw
        for k, (o, r) in enumerate(zip(items, rows), start=1):  # line 0: the header
            y = k * self.rh - self.top
            if y + self.rh < 0 or y > h:
                continue
            ym, tag = y + self.rh / 2, f"row{k}"
            # a button-like row (the x keeps its own click): clicking it trades its symbol
            rect = cv.create_rectangle(0, y, w, y + self.rh, fill=ui.BG, outline="", tags=tag)
            x, fg = PAD, ui.DIM if self.stale else STATUS_FG.get(o["status"], ui.FG)  # (old: the board says why)
            for i, (text, cw) in enumerate(zip(r, widths)):
                right = i in RIGHT
                cv.create_text(x + cw * self.cw if right else x, ym, text=clip(text, cw),
                               anchor="e" if right else "w", font=self.font, fill=fg, tags=tag)
                x += (cw + gap) * self.cw
            sym = short_symbol(o["symbol"])  # (options in their link form)
            ui.clickable_row(cv, tag, rect, o["order_id"], self, lambda o=o, s=sym: self.trade(s, form_of(o, self.items)),
                             carry=(self.carry, sym))
            live = o["status"] not in DONE  # x: after the last column, a gap apart (any rest: right of it)
            if o["cancellable"] and o["order_id"] not in self.cancelling:
                xt = f"x{k}"
                cv.create_text(x + self.cw, ym, text="x", anchor="e", font=self.font, fill=ui.DN, tags=xt)
                cv.tag_bind(xt, "<Button-1>", lambda e, i=o["order_id"]: self.cancel(i))
                cv.tag_bind(xt, "<Enter>", lambda e, t=xt: cv.itemconfigure(t, fill=ui.HI))
                cv.tag_bind(xt, "<Leave>", lambda e, t=xt: cv.itemconfigure(t, fill=ui.DN))
            elif live:  # working, but no cancel to be had: grayed out, no click (a finished order: none)
                cv.create_text(x + self.cw, ym, text="x", anchor="e", font=self.font, fill=ui.DIM)

    def flash(self, text):
        """A failed action: the reason over the top of the list until the next click / key."""
        ui.drop_note(self.cv, self.font, text, over=True)

    def trade(self, symbol, form=None):
        """A row click: the link group takes symbol (as a watchlist row), and the ungrouped trade
        windows the order (form), or one opens (as the portfolio's rows)."""
        def done(r):
            if not r.get("ok"):
                self.flash(r.get("error", "failed"))
        link.request({"op": "link_symbol", "symbol": symbol, "trade": True, "free": True,
                      "form": form}, done)

    # ---- session ----
    def on_session(self, m):
        op = m.get("op")
        if op == "close":
            self.root.destroy()
            return False
        if op == "orders":
            self.items, self.stale = m["orders"], not m.get("ok", True)
            self.draw()
        elif op == "set" and "group" in m:  # (a symbol from the group: the filter stays the user's)
            self.set_group(m["group"])
        return True

    def tick(self):
        for m in link.poll():
            if not self.on_session(m):
                return
        self.root.after(100, self.tick)


def main():
    global link
    wid, a = parse_args(lambda p: None)
    need_session(wid)
    st = a.state
    link = Link(wid, want=["orders"])
    root = tk.Tk()
    root.title("orders")
    setup_window(root, link, st.get("geometry"), cells=DEFAULT_CELLS)
    w = Orders(root, st)
    link.report(group=w.gbtn.group)
    root.protocol("WM_DELETE_WINDOW", root.destroy)
    root.mainloop()


if __name__ == "__main__":
    main()
