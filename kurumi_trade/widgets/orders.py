"""Orders widget: the account's orders of today, from any origin (this app, the website, a GTC
from earlier days). Working orders first, then finished ones; newest first within each.

- Rows act like buttons (highlighted while hovered, like the chart's trade button); clicking one
  gives its symbol to every ungrouped widget (no group here: it counts as ungrouped); ungrouped
  trade windows get the same order filled in (quantity, type, time in force, prices; not the
  side). With no ungrouped trade window, one opens (as the portfolio).
- Header row, then a row per order: symbol, side, quantity (filled/quantity while partly
  filled), price, time (in force: day / gtc, and the session: ext, ovn, as the trade window),
  status (abbreviated: live, fill, cxl, rej, ...; STATUS_LABEL); x cancels a working order.
  Price: a finished order with fills shows its average fill (@1.69). Otherwise the order's own
  terms, without the stop trigger: limit 1.69, mkt, auto mid (its price moves with the mid),
  stop mkt (stop market), stop 1.69 (stop limit at 1.69).
- An auto-mid run is one row (its API orders merged by the session); x on it stops the run.
- Nothing to show: dim "no orders" where the rows would be.
- Columns have a fixed width (MAX_CHARS). A narrower window shrinks them in proportion, each
  down to its minimum (MIN_CHARS). Text longer than its column ends in "…". Trackpad scrolls.

The list comes from the main session ({"op": "orders"} pushes); standalone shows nothing.
Standalone (development): python3 -m kurumi_trade.widgets.orders
"""
import tkinter as tk
import tkinter.font as tkfont

from .. import ui
from ..ui import clip, fit
from ..orders import DONE, TIF_LABEL, TYPE_LABEL, Instrument
from .base import Link, parse_args, setup_window

HEAD = ["symbol", "side", "qty", "price", "time", "status"]  # header row (dim), as the portfolio's
MAX_CHARS = [6, 4, 4, 8, 7, 4]  # symbol, side, qty, price, time in force, status: they fill a new (7-cell) window
MIN_CHARS = [4, 4, 3, 6, 3, 4]
# status, abbreviated as the price and time columns
STATUS_LABEL = {"Received": "rcvd", "Routed": "sent", "In Flight": "sent", "Live": "live", "Working": "live",
                "Contingent": "cond", "Cancel Requested": "pend", "Replace Requested": "pend",
                "Filled": "fill", "Cancelled": "cxl", "Expired": "exp", "Rejected": "rej", "Removed": "rmvd",
                "Partially Removed": "rmvd"}
RIGHT = {2}                        # right-aligned columns (qty)
PAD = 4                            # canvas points left and right of the text
GAP = 2                         # chars between columns
SCROLL_PT = 10.0                # points moved per unit of scroll delta (as in the chart)
STATUS_FG = {"Filled": ui.HI, "Rejected": ui.DN, "Cancelled": ui.DIM, "Expired": ui.DIM,
             "Removed": ui.DIM, "Partially Removed": ui.DIM}

DEFAULT_CELLS = (6, 15)  # a new window's size in grid cells (cols, rows)
link = None


def fmt(o, p):
    """A price: cents (4 decimals below $1); futures keep their decimals (tick unknown here)."""
    if p is None:
        return "?"
    return str(p) if o["symbol"].startswith("/") else Instrument("Equity", "").average(p)


def price_text(o):
    """The price column: the average fill of a finished order with fills; else the order's
    terms (limit price, mkt, auto mid, stop mkt / stop + limit price; no stop trigger)."""
    if o["status"] in DONE and o["fill_price"]:
        return f"@{fmt(o, o['fill_price'])}"
    t = o["type"]
    if t == "Limit":
        return fmt(o, o["price"])
    if t == "Market":
        return "mkt"
    if t == "Stop":
        return "stop mkt"
    if t == "Stop Limit":
        return f"stop {fmt(o, o['price'])}"
    return TYPE_LABEL.get(t, t)  # auto mid: no number, its price follows the mid


def qty_text(o):
    """The quantity; filled/quantity only while part of it is filled (all or none: the status
    tells which)."""
    f, q = str(o["filled"]), str(o["quantity"])
    return f"{f}/{q}" if f not in ("0", q) else q


def cells(o):
    return [o["symbol"], o["side"], qty_text(o), price_text(o),
            TIF_LABEL.get(o["tif"], o["tif"]), STATUS_LABEL.get(o["status"], o["status"].lower())]


def form_of(o):
    """The trade form for the same order as o: quantity, type, time in force, limit / stop price
    (auto mid: no price, it follows the mid). The side stays the user's choice."""
    f = {"quantity": o["quantity"], "type": o["type"], "tif": o["tif"]}
    if o["type"] != "Auto Mid":
        f.update(price=o.get("price"), stop=o.get("stop"))
    return f


class Orders:
    def __init__(self, root, st):
        self.root, self.font = root, ui.pick_font(12)
        root.configure(bg=ui.BG)
        self.items, self.cancelling = [], set()
        fnt = tkfont.Font(font=self.font)
        self.cw, self.rh = fnt.measure("0"), fnt.metrics("linespace") + 4  # char width, row height
        full = self.width_for(MAX_CHARS)
        root.minsize(self.width_for(MIN_CHARS) + 2 * ui.MARGIN, 120)  # the x column always fits
        self.cv = tk.Canvas(root, bg=ui.BG, highlightthickness=0, width=full, height=200)
        self.cv.pack(fill="both", expand=True, padx=ui.MARGIN, pady=ui.MARGIN)
        self.cv.bind("<Configure>", lambda e: self.draw())
        self.cv.bind("<MouseWheel>", self.on_scroll)  # trackpad, vertical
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

    def width_for(self, cols):
        """Canvas width that shows columns of these widths, their gaps and the x."""
        return 2 * PAD + (sum(cols) + GAP * len(cols) + 1) * self.cw

    def on_scroll(self, e):
        if not e.delta:
            return
        self.pos -= e.delta * SCROLL_PT  # content follows the fingers
        self.draw()

    def draw(self):
        cv = self.cv
        cv.delete("all")
        rows = [cells(o) for o in self.items]
        w, h = cv.winfo_width(), cv.winfo_height()
        if not rows:  # dim "no orders" where the rows would be, as the portfolio's "no positions"
            self.top = self.pos = 0
            cv.create_text(PAD, self.rh / 2, text="no orders", anchor="w", font=self.font, fill=ui.DIM)
            return
        self.pos, self.top = ui.scroll_rows(self.pos, self.rh, (len(rows) + 1) * self.rh, h, self.top)
        n = len(MAX_CHARS)
        avail = (w - 2 * PAD) // self.cw - GAP * n - 1  # columns + their gaps + the x
        widths = fit(MAX_CHARS, MIN_CHARS, avail)
        x, ym = PAD, self.rh / 2 - self.top
        for i, (text, cw) in enumerate(zip(HEAD, widths)):
            right = i in RIGHT
            cv.create_text(x + cw * self.cw if right else x, ym, text=clip(text, cw),
                           anchor="e" if right else "w", font=self.font, fill=ui.DIM)
            x += (cw + GAP) * self.cw
        for k, (o, r) in enumerate(zip(self.items, rows), start=1):  # line 0: the header
            y = k * self.rh - self.top
            if y + self.rh < 0 or y > h:
                continue
            ym, tag = y + self.rh / 2, f"row{k}"
            # a button-like row (the x keeps its own click): clicking it trades its symbol
            rect = cv.create_rectangle(0, y, w, y + self.rh, fill=ui.BG, outline="", tags=tag)
            x, fg = PAD, STATUS_FG.get(o["status"], ui.FG)
            for i, (text, cw) in enumerate(zip(r, widths)):
                right = i in RIGHT
                cv.create_text(x + cw * self.cw if right else x, ym, text=clip(text, cw),
                               anchor="e" if right else "w", font=self.font, fill=fg, tags=tag)
                x += (cw + GAP) * self.cw
            ui.clickable_row(cv, tag, rect, o["order_id"], self, lambda o=o: self.trade(o["symbol"], form_of(o)))
            if o["cancellable"] and o["order_id"] not in self.cancelling:
                xt = f"x{k}"
                cv.create_text(x, ym, text="x", anchor="w", font=self.font, fill=ui.DN, tags=xt)
                cv.tag_bind(xt, "<Button-1>", lambda e, i=o["order_id"]: self.cancel(i))
                cv.tag_bind(xt, "<Enter>", lambda e, t=xt: cv.itemconfigure(t, fill=ui.HI))
                cv.tag_bind(xt, "<Leave>", lambda e, t=xt: cv.itemconfigure(t, fill=ui.DN))

    def flash(self, text):
        """A failed action: the reason over the top of the list until the next click / key."""
        ui.drop_note(self.cv, self.font, text, over=True)

    def trade(self, symbol, form=None):
        """Show symbol in the ungrouped trade windows (form reset), or open one (as the
        portfolio's rows)."""
        def done(r):
            if not r.get("ok"):
                self.flash(r.get("error", "failed"))
        link.request({"op": "link_symbol", "symbol": symbol, "sync": False, "trade": True, "free": True,
                      "form": form}, done)

    # ---- session ----
    def on_session(self, m):
        op = m.get("op")
        if op == "close":
            self.root.destroy()
            return False
        if op == "raise":
            ui.raise_windows(m.get("below"))
        elif op == "orders":
            self.items = m["orders"]
            self.draw()
        return True

    def tick(self):
        for m in link.poll():
            if not self.on_session(m):
                return
        self.root.after(100, self.tick)


def main():
    global link
    wid, a = parse_args(lambda p: None)
    st = a.state if wid is not None else {}
    link = Link(wid, want=["orders"])
    root = tk.Tk()
    root.title("orders")
    setup_window(root, link, st.get("geometry"), cells=DEFAULT_CELLS)
    Orders(root, st)
    root.protocol("WM_DELETE_WINDOW", root.destroy)
    root.mainloop()


if __name__ == "__main__":
    main()
