"""Portfolio widget: the account's balances and open positions with their open P/L.

- Top line: net (liquidating value), cash, bp (cents), uncolored: three equal-width fields that
  together span the table's full width.
- Row per position: symbol, quantity (short < 0), average open price (to the tick's decimals:
  stocks cents), mark (to the nearest tick
  of the instrument), open p/l (cents), open p/l %. P/L = (mark - average) x quantity x
  multiplier, from the mark as shown. No day P/L: for positions opened today the
  previous close would give a false number.
- Marks are tastytrade's REST snapshot (the price source of the trade widget and auto mid),
  every QUOTE_EVERY s; positions and balances every ACCOUNT_EVERY s and at once when an
  order changes. If a fetch fails or nothing new came for STALE_S s, the last values stay and
  the values turn dim (the problem itself is on the controller board).
- Link group chip at the top left. Rows act like buttons (highlighted while hovered, like the
  chart's trade button): clicking a position gives its symbol to the group (trade windows
  there: default form) and to every ungrouped trade window (none: one opens beside this
  window). A symbol from the group changes nothing here (the portfolio shows every position).
- Columns have a full width (MAX_CHARS); a narrower window shrinks them in proportion down
  to MIN_CHARS, cut text ends in "…" (as the orders widget). Trackpad scrolls.

Standalone (development): python3 -m kurumi_trade.widgets.portfolio
"""
import threading
import urllib.parse
import time
import tkinter as tk
import tkinter.font as tkfont
from decimal import Decimal

from .. import orders, ui
from ..api import access_token, request
from ..ui import clip, fit
from .base import Link, parse_args, setup_window

HEAD = ["symbol", "qty", "avg", "mark", "p/l", "%"]
COLORED = {4, 5}  # p/l and %: green up, red down (as the watchlist's chg and %); the rest plain
MAX_CHARS = [8, 6, 10, 10, 11, 8]
MIN_CHARS = [4, 3, 4, 4, 4, 3]
RIGHT = {1, 2, 3, 4, 5}  # numbers right aligned
PAD, GAP, SCROLL_PT = 4, 2, 10.0
QUOTE_EVERY, ACCOUNT_EVERY = 2.0, 4.0
STALE_S = 15  # no good update for this long: the update time turns red
QUOTE_TYPE = {"Equity": "equity", "Future": "future", "Equity Option": "equity-option",
              "Future Option": "future-option", "Cryptocurrency": "cryptocurrency"}

DEFAULT_CELLS = (7, 8)  # a new window's size in grid cells (cols, rows)
link = None


def num(v):
    try:
        return Decimal(str(v))
    except ArithmeticError:
        return None


def price(d):
    """At least 2 decimals, more when the price has them (0.0035, futures ticks)."""
    if d is None:
        return "-"
    return f"{d:,.{min(7, max(2, -d.normalize().as_tuple().exponent))}f}"


def money(d):
    return "-" if d is None else f"{d:,.2f}"


def rows(positions, marks, insts=None):
    """Display rows (sorted by symbol) and the total open P/L (None if a mark is missing).
    positions: API position items; marks: symbol -> Decimal; insts: symbol -> orders.Instrument
    (its tick rounds the mark; unknown: shown as given)."""
    insts = insts or {}
    out, total = [], Decimal(0)
    for p in sorted(positions, key=lambda p: p["symbol"]):
        q = num(p["quantity"]) or Decimal(0)
        q = -q if p.get("quantity-direction") == "Short" else q
        avg, mark, inst = num(p.get("average-open-price")), marks.get(p["symbol"]), insts.get(p["symbol"])
        if mark is not None and inst is not None:
            mark = inst.to_tick(mark)  # the nearest tick
        mult = num(p.get("multiplier")) or Decimal(1)
        if mark is None or avg is None:
            pl = pct = None
            total = None
        else:
            pl = (mark - avg) * q * mult
            pct = (mark - avg) / avg * 100 * (1 if q > 0 else -1) if avg else None
            total = None if total is None else total + pl
        out.append({"symbol": p["symbol"], "pl": pl,
                    "cells": [p["symbol"], f"{q.normalize():f}",
                              "-" if avg is None else (inst or orders.Instrument("Equity", "")).average(avg),
                              price(mark) if inst is None or mark is None else f"{mark:,.{inst.decimals(mark)}f}",
                              "-" if pl is None else f"{pl:+,.2f}", "-" if pct is None else f"{pct:+.2f}"]})
    return out, total


def fetch_marks(positions):
    """symbol -> mark for the positions, one REST request."""
    by = {}
    for p in positions:
        if (t := QUOTE_TYPE.get(p["instrument-type"])):
            by.setdefault(t, []).append(urllib.parse.quote(p["symbol"], safe="/"))  # (options have spaces)
    if not by:
        return {}
    qs = "&".join(f"{t}={','.join(s)}" for t, s in by.items())
    items = request("GET", f"/market-data/by-type?{qs}", access_token())["data"]["items"]
    return {x["symbol"]: num(x.get("mark")) for x in items if num(x.get("mark"))}


class Portfolio:
    def __init__(self, root, st):
        self.root, self.font = root, ui.pick_font(12)
        root.configure(bg=ui.BG)
        fnt = tkfont.Font(font=self.font)
        self.cw, self.rh = fnt.measure("0"), fnt.metrics("linespace") + 4
        self.bar = top = tk.Frame(root, bg=ui.BG)
        top.pack(fill="x", padx=ui.MARGIN, pady=(ui.MARGIN, 0))
        # link group: a row click gives the symbol to this group (ungrouped: the ungrouped widgets)
        self.gbtn = ui.GroupButton(top, st.get("group"), self.set_group, self.font)
        self.gbtn.pack(side="left", padx=(0, 4))
        self.summary = tk.Label(top, text="", font=self.font, bg=ui.BG, fg=ui.FG, anchor="w", padx=PAD, width=1)
        self.summary.pack(side="left", fill="x", expand=True)  # as wide as the table below
        # over the right end of the top line, only while the data is old (takes no width otherwise)
        tk.Frame(root, bg=ui.GRID, height=1).pack(fill="x", padx=ui.MARGIN, pady=(4, 0))
        root.minsize(self.width_for(MIN_CHARS) + 2 * ui.MARGIN, 120)
        self.cv = tk.Canvas(root, bg=ui.BG, highlightthickness=0, width=self.width_for(MAX_CHARS), height=200)
        self.cv.pack(fill="both", expand=True, padx=ui.MARGIN, pady=(4, ui.MARGIN))
        self.cv.bind("<Configure>", lambda e: self.draw())
        self.cv.bind("<MouseWheel>", self.on_scroll)
        self.top = 0
        self.pos = 0.0  # where the fingers scrolled to (ui.scroll_rows); top: drawn at
        self.hover = None  # the hovered row's key (symbol)
        # filled by the fetch thread, read by the Tk thread
        self.positions, self.balances, self.marks, self.insts = None, None, {}, {}
        self.stale = False  # the data is old: values dim
        self.ok_at, self.failed, self.err = None, False, None
        self.refresh = threading.Event()  # an order changed: fetch the account now
        self.dirty = True
        threading.Thread(target=self.fetch_loop, daemon=True).start()
        root.after(100, self.tick)

    def width_for(self, cols):
        return 2 * PAD + (sum(cols) + GAP * (len(cols) - 1)) * self.cw

    # ---- data (thread) ----
    def fetch_loop(self):
        last_acct = 0.0
        while True:
            try:
                if self.positions is None or time.monotonic() - last_acct >= ACCOUNT_EVERY or self.refresh.is_set():
                    self.refresh.clear()
                    acct = orders.account()
                    tok = access_token()
                    pos = request("GET", f"/accounts/{acct}/positions", tok)["data"]["items"]
                    bal = request("GET", f"/accounts/{acct}/balances", tok)["data"]
                    self.positions, self.balances, last_acct = pos, bal, time.monotonic()
                self.marks = fetch_marks(self.positions)
                for p in self.positions:  # tick sizes, once per symbol (orders caches them)
                    if p["symbol"] not in self.insts and p["instrument-type"] in ("Equity", "Future"):
                        try:
                            self.insts[p["symbol"]] = orders.typed(p["instrument-type"], p["symbol"])
                        except LookupError:
                            self.insts[p["symbol"]] = None
                self.ok_at, self.failed = time.time(), False
            except Exception as e:  # network / API: keep the last values, show the failure
                self.failed = True
                self.err = getattr(e, "reasons", None) and e.reasons() or f"{type(e).__name__}: {e}"
            self.dirty = True
            self.refresh.wait(QUOTE_EVERY)

    # ---- drawing ----
    def on_scroll(self, e):
        if not e.delta:
            return
        self.pos -= e.delta * SCROLL_PT
        self.draw()

    def draw(self):
        cv = self.cv
        cv.delete("all")
        w, h = cv.winfo_width(), cv.winfo_height()
        if self.positions is None:
            return
        data, _ = rows(self.positions, self.marks, self.insts)
        b = self.balances or {}
        parts = [f"net {money(num(b.get('net-liquidating-value')))}",
                 f"cash {money(num(b.get('cash-balance')))}",
                 f"bp {money(num(b.get('equity-buying-power')))}"]
        # three equal-width fields, text left aligned, together as wide as the table at full width;
        # narrower window: all shrink alike, with "…"
        full = (sum(MAX_CHARS) + GAP * (len(MAX_CHARS) - 1)) // len(parts)
        room = max(len(parts), (self.summary.winfo_width() - 2 * PAD) // self.cw)  # as the table's
        n = min(full, room // len(parts))
        self.summary.configure(text="".join(clip(t, n - 1).ljust(n) for t in parts).rstrip(),
                               fg=ui.DIM if self.stale else ui.FG)
        if not data:
            cv.create_text(PAD, self.rh / 2, text="no positions", anchor="w", font=self.font, fill=ui.DIM)
            return
        avail = (w - 2 * PAD) // self.cw - GAP * (len(HEAD) - 1)
        widths = fit(MAX_CHARS, MIN_CHARS, avail)
        lines = [(HEAD, ui.DIM)] + [(r["cells"], ui.FG if not r["pl"] else (ui.UP if r["pl"] > 0 else ui.DN))
                                    for r in data]
        self.pos, self.top = ui.scroll_rows(self.pos, self.rh, len(lines) * self.rh, h, self.top)
        for k, (cells, fg) in enumerate(lines):
            y = k * self.rh - self.top
            if y + self.rh < 0 or y > h:
                continue
            x, ym, tag = PAD, y + self.rh / 2, f"row{k}"
            if k:  # a position: a button-like row (hover highlight); clicking it trades it
                rect = cv.create_rectangle(0, y, w, y + self.rh, fill=ui.BG, outline="", tags=tag)
            for i, (text, n) in enumerate(zip(cells, widths)):
                right = i in RIGHT
                cv.create_text(x + n * self.cw if right else x, ym, text=clip(text, n),
                               anchor="e" if right else "w", font=self.font,
                               fill=ui.DIM if not k or (self.stale and i) else fg if i in COLORED else ui.FG,
                               tags=tag)
                x += (n + GAP) * self.cw
            if k:  # after its text: the hover brightens it
                sym = data[k - 1]["symbol"]
                ui.clickable_row(cv, tag, rect, sym, self, lambda s=sym: self.trade(s))

    def trade(self, symbol):
        """A row click: the portfolio's link group takes symbol (its trade windows: default
        form), and so does every ungrouped trade window (none: one opens beside this window)."""
        def done(r):
            if not r.get("ok"):
                self.flash(r.get("error", "failed"))
        link.request({"op": "link_symbol", "symbol": symbol, "trade": True, "free": True}, done)

    def flash(self, text):
        """A failed action: the reason drops down under the top row until the next click / key."""
        ui.drop_note(self.bar, self.font, text)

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
            elif op == "orders":
                self.refresh.set()  # a fill changes positions and balances
            elif op == "set" and "group" in m:  # (a symbol from the group: nothing to show)
                self.set_group(m["group"])
        if not self.ok_at:  # never loaded: a failure is a problem from the start
            link.health("account", f"account data: {self.err}" if self.failed else None)
        if self.ok_at:  # no clock; only old data is marked
            stale = self.failed or time.time() - self.ok_at > STALE_S
            link.health("account", f"account data: {self.err if self.failed else 'no update'}" if stale else None)
            if stale != self.stale:  # old values: dim (the controller board says why)
                self.stale, self.dirty = stale, True
        if self.dirty:
            self.dirty = False
            self.draw()
        self.root.after(200, self.tick)


def main():
    global link
    wid, a = parse_args(lambda p: None)
    st = a.state if wid is not None else {}
    link = Link(wid, want=["orders"])
    root = tk.Tk()
    root.title("portfolio")
    setup_window(root, link, st.get("geometry"), cells=DEFAULT_CELLS)
    Portfolio(root, st)
    root.protocol("WM_DELETE_WINDOW", root.destroy)
    root.mainloop()


if __name__ == "__main__":
    main()
