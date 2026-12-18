"""Orders panel: the account's orders of today, from any origin (this app, the website, a GTC from earlier days). Working orders first, then finished ones; newest first within each.

- Top bar: link-group chip and the symbol box, a filter: empty (the default, also after a restart), every order; a symbol picked there, only its orders (matches()): a stock or index also shows its options, a futures root (/ES) its contracts and their options. Emptied and Enter: every order again. Only the box sets the filter: a pick there also goes to the link group (as a chart's symbol box), but a symbol from the group, or a row click, leaves the filter alone (as the watchlist and portfolio, nothing here takes the group's symbol).
- Rows act like buttons (highlighted while hovered, like the chart's trade button); clicking one gives its symbol to the widget's link group, as a watchlist row (its trade windows: form reset), and every ungrouped trade window gets the same order filled in (quantity, type, time in force, prices; not the side). With no ungrouped trade window, one opens (as the portfolio). Dragged onto a chart, options or trade window, a row gives it its symbol, and its link group follows (as a watchlist row); the click then acts on release.
- Header row, then a row per order: symbol, qty (signed: +5 buys, -5 sells; filled/quantity while partly filled, +2/5), type (lmt, mkt, stp, stl, mid; TYPE_CODE), price, no time in force, status (header "stat"; abbreviated: live, fill, cxl, rej, ...; STATUS_LABEL); x cancels a working order, and is grayed out (dim, no click) while that order can't be cancelled: a cancel already sent (status pend), or one the broker refuses (an order stuck In Flight at tastytrade). A finished order has no x. Numbers (qty, price) right-aligned, words left. Price, numbers only: a finished order with fills, its average fill (the status says fill); else the order's price: limit (lmt, stl), stop trigger (stp), auto mid's working limit (blank until priced), blank for market. Every price is on the nearest tick of its instrument (stocks: cents, 0.0001 below $1; futures and options: their tick, which the session attaches, orders.with_ticks).
- An auto-mid run is one row (its API orders merged by the session); x on it stops the run. A run that stopped with its order still working at the broker keeps that order's own status (sent, live) in the row until it is done, not the run's: it can still fill.
- Nothing to show: dim "no orders" where the rows would be.
- Columns: DEFAULT_CHARS in a new panel; a wider one widens them by the table rules (static/ui.js columns: gaps, price, symbol, others, a char each in turn, up to MAX_CHARS). x after the last column, a gap apart; what's left over is at the right edge. Text longer than its column ends in "…". Trackpad scrolls.

The list comes from the main session ({"op": "orders"} pushes).
"""
import re
from decimal import Decimal

from ..orders import BRACKET, DONE, TYPE_CODE, Instrument, future_root, is_future_root, short_symbol, show_price
from .base import Panel
from .symbols import Box
from .table import column_max

HEAD = ["symbol", "qty", "", "price", "stat"]  # header row (dim), as the portfolio's; type: no header (lmt, mkt: plain)
DEFAULT_CHARS = [7, 4, 3, 8, 4]   # at least; a new panel (5 cells) is exactly this
KINDS = ["symbol", "other", "other", "price", "other"]
MAX_CHARS = [column_max(k, m) for k, m in zip(KINDS, [None, 7, 3, None, 4])]  # qty: -25/100
# status, abbreviated as the price column
STATUS_LABEL = {"Received": "rcvd", "Routed": "sent", "In Flight": "sent", "Live": "live",
                "Contingent": "cond", "Cancel Requested": "pend", "Replace Requested": "pend",
                "Filled": "fill", "Cancelled": "cxl", "Expired": "exp", "Rejected": "rej", "Removed": "rmvd",
                "Partially Removed": "rmvd"}
RIGHT = [1, 3]                     # right-aligned columns: the numbers (qty, price)
STATUS_FG = {"Filled": "hi", "Rejected": "dn", "Cancelled": "dim", "Expired": "dim",
             "Removed": "dim", "Partially Removed": "dim"}


def fmt(o, p):
    """A price to its instrument's tick decimals (orders.show_price): stocks cents (4 decimals below $1), futures and options their own tick ("ticks", from the session); a non-stock whose tick is unknown: at least 2 decimals. Rounded, not snapped (an average fill lies between ticks); a price longer than the column is cut with "…" when drawn."""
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
    """The price column, numbers only: the average fill of a finished order with fills; else its limit (lmt, stl, auto mid's working limit), its stop trigger (stp); blank when it has none (market, auto mid not priced yet)."""
    if o["status"] in DONE and o["fill_price"]:
        return fmt(o, o["fill_price"])
    p = o.get("stop") if o["type"] == "Stop" else o.get("price")
    return "" if p is None or o["type"] == "Market" else fmt(o, p)


def qty_text(o):
    """The quantity, signed by side (+ buys, - sells); filled/quantity only while part of it is filled (all or none: the status tells which)."""
    f, q = str(o["filled"]), str(o["quantity"])
    sign = "-" if o["side"] == "sell" else "+"
    return sign + (f"{f}/{q}" if f not in ("0", q) else q)


def cells(o):
    return [short_symbol(o["symbol"]), qty_text(o), TYPE_CODE.get(o["type"], o["type"].lower()), price_text(o),
            STATUS_LABEL.get(o["status"], o["status"].lower())]


def matches(o, f):
    """Order o is one of filter f's: the symbol itself (/ESZ26 as /ESZ6, an option in its short form), an option on it (the order's underlying), or for a futures root (/ES) its contracts and their options. An empty filter: every order."""
    f = re.sub(r"^(/[A-Z0-9]+?[FGHJKMNQUVXZ])\d(\d)$", r"\1\2", (f or "").strip().upper())
    if not f:
        return True
    sym, und = str(short_symbol(o["symbol"])).upper(), str(o.get("underlying") or "").upper()
    if f in (sym, und):
        return True
    return is_future_root(f) and f in (future_root(sym), future_root(und))


def form_of(o, items=()):
    """The trade form for the same order as o: quantity, type, time in force, limit / stop price (auto mid: no price, it follows the mid), its condition. The side stays the user's choice. A bracket's side (items: the list, for the other side): the bracket, its limit and stop and each side's condition."""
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


class Orders(Panel):
    WANT = ("orders",)
    CELLS = (5, 14)
    LEAST = (5, 4)

    def setup(self):
        self.items, self.cancelling, self.stale = [], set(), False
        self.filter = ""  # the symbol box's pick: only its orders ("": every order)
        self.title("orders")
        self.put("cols", {"start": DEFAULT_CHARS, "kinds": KINDS, "maxes": MAX_CHARS, "right": RIGHT, "x": True})
        self.box = Box(self, "box", "", self.set_filter, clearable=True)
        self.draw()

    def set_filter(self, sym):
        """A pick in the symbol box: only its orders show, and the link group takes it ("": every order, nothing to the group)."""
        self.filter = sym.strip().upper()
        self.box.show(self.filter)
        self.draw()
        if self.filter:
            self.pick(self.filter)

    def shown(self):
        return [o for o in self.items if matches(o, self.filter)]

    def draw(self):
        rows = []
        for o in self.shown():
            live = o["status"] not in DONE
            x = 1 if o["cancellable"] and o["order_id"] not in self.cancelling else 0 if live else None
            rows.append({"k": o["order_id"], "c": cells(o), "s": short_symbol(o["symbol"]),
                         "fg": "dim" if self.stale else STATUS_FG.get(o["status"], "fg"), "x": x})
        self.put("table", {"head": HEAD, "rows": rows, "empty": f"no {self.filter} orders" if self.filter else "no orders"})

    def ev_row(self, m):
        """A row click: the link group takes its symbol (as a watchlist row), and the ungrouped trade panels the order."""
        o = next((o for o in self.shown() if o["order_id"] == m.get("k")), None)
        if o:
            self.pick(short_symbol(o["symbol"]), trade=True, free=True, form=form_of(o, self.items))

    def ev_x(self, m):
        oid = m.get("k")
        o = next((o for o in self.shown() if o["order_id"] == oid), None)
        if not o or not o["cancellable"] or oid in self.cancelling:
            return
        if m.get("late"):
            return self.flash(f"cancel #{oid}: not sent, this page was behind; try again")
        self.cancelling.add(oid)
        self.draw()

        def done(r):
            self.cancelling.discard(oid)
            if not r.get("ok"):
                self.flash(f"cancel #{oid}: {r.get('error')}")
            self.draw()
        self.link.request({"op": "cancel", "order_id": oid}, done)

    def on_session(self, m):
        if m.get("op") == "orders":
            self.items, self.stale = m["orders"], not m.get("ok", True)
            self.draw()


PANEL = Orders
