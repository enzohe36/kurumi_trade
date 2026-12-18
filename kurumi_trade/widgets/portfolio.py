"""Portfolio widget: the account's balances and open positions with their open P/L.

- Top line: net (liquidating value), bp (cents), uncolored: two equal-width fields that together span the table's full width.
- Row per position: symbol, quantity (short < 0), average open price (to the tick's decimals: stocks cents), mark (to the nearest tick of the instrument), open p/l (cents). P/L = (mark - average) x quantity x multiplier, from the mark as shown. No day P/L: for positions opened today the previous close would give a false number.
- Everything comes from the session: marks every second (tastytrade's REST snapshot, the price source of the trade widget and auto mid), positions and balances as tastytrade pushes their changes. net is tastytrade's own number: it recomputes it every few minutes, so it can lag a trade. No marks for LATE s, or the account not updating: the last values stay, dim (the problem itself is on the controller board).
- Link group chip at the top left. Rows act like buttons (highlighted while hovered, like the chart's trade button): clicking a position gives its symbol to the group (trade windows there: default form) and to every ungrouped trade window (none: nothing opens). A symbol from the group changes nothing here (the portfolio shows every position). Dragged (ui.Carry) onto a chart, options or trade window, a row gives it its symbol, and its link group follows (session op drop); clicks act on release.
- Reminders (kurumi_trade.reminders), under a rule below the positions: a futures contract once the next one traded more on the previous trade date, or from 5 CME trading days before its closing-only date; an option on its last trading day. A line per reminder, by date, clickable as a row (a futures one sends the next contract). "loading" until every position's could be told, "no reminders" when none is due; dim while some couldn't or the data is old (the board says why). The section takes its lines' rows, 3 at least, at the bottom; the positions take the rest; a shorter window takes rows from it first, down to 3 (ui.MSG_ROWS), then from the positions, down to 3; the least height holds both.
- Columns: DEFAULT_CHARS in a new window; a wider one widens them by the table rules (ui.columns: gaps, prices, symbol, others, a char each in turn, up to MAX_CHARS / ui.GAP_MAX; what's left over is at the right edge); cut text ends in "…". Trackpad scrolls.
"""
import threading
import time
from datetime import datetime
import tkinter as tk
import tkinter.font as tkfont
from decimal import Decimal

from .. import orders, reminders, ui
from ..api import access_token, why
from ..market import FUT_ROOT, NY, Calendar, futures_contracts, load_holidays
from ..timing import CHECK, LATE, PACE, Trouble, age
from ..ui import clip
from .base import Link, need_session, parse_args, setup_window

HEAD = ["symbol", "qty", "avg", "mark", "p/l"]
COLORED = {4}  # p/l: green up, red down (as the watchlist's %); the rest plain
DEFAULT_CHARS = [7, 4, 8, 8, 8]   # symbol, qty, avg, mark, p/l (+1234.56): in a new window (6 cells)
KINDS = ["symbol", "other", "price", "price", "price"]
MAX_CHARS = [ui.column_max(k, m) for k, m in zip(KINDS, [None, 6, None, None, None])]  # qty: -10000
MIN_CHARS = [6, 3, 4, 4, 4]
RIGHT = {1, 2, 3, 4}  # numbers right aligned
PAD, GAP, SCROLL_PT = ui.TEXT_INSET - ui.MARGIN, 1, 10.0  # 1 char between columns in a new window (ui.columns)
TICKED = ("Equity", "Future", "Equity Option", "Future Option")  # positions whose prices go on their tick
OPTIONS = ("Equity Option", "Future Option")
DAILY = "1d"       # the bars the roll reminder compares (the previous trade date's volume)
RULE_PX = 9        # the rule between the positions and the reminders: 4 px each side of a 1 px line

DEFAULT_CELLS = (6, 15)  # a new window's size in grid cells: DEFAULT_CHARS in full
link = None


def num(v):
    try:
        return Decimal(str(v))
    except ArithmeticError:
        return None


def price(d, inst=None):
    """To the tick's decimals; unknown instrument: at least 2 decimals, more when it has them."""
    return orders.show_price(d, inst)


def money(d):
    return "-" if d is None else f"{d:.2f}"


def rows(positions, marks, insts=None):
    """Display rows (sorted by symbol) and the total open P/L (None if a mark is missing). positions: API position items; marks: symbol -> Decimal; insts: symbol -> orders.Instrument (its tick rounds the mark; unknown: shown as given)."""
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
            pl = None
            total = None
        else:
            pl = (mark - avg) * q * mult
            total = None if total is None else total + pl
        out.append({"symbol": p["symbol"], "pl": pl,
                    "cells": [orders.short_symbol(p["symbol"]), f"{q.normalize():f}",
                              price(avg, inst),
                              price(mark, inst),
                              "-" if pl is None else f"{pl:+.2f}"]})
    return out, total


def quoted(positions):
    """The positions' symbols to quote (Link.want_quotes)."""
    by = {}
    for p in positions:
        if (k := orders.QUOTE_KIND.get(p["instrument-type"])):
            by.setdefault(k, []).append(p["symbol"])
    return by


def marks_of(items):
    """symbol -> mark of the session's quotes."""
    return {s: m for s, x in items.items() if (m := num((x or {}).get("mark")))}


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
        self.gbtn.pack(side="left", padx=(0, ui.CHIP_SPACE))
        self.summary = tk.Label(top, text="", font=self.font, bg=ui.BG, fg=ui.FG, anchor="w", padx=PAD, width=1)
        self.summary.pack(side="left", fill="x", expand=True)  # as wide as the table below
        # over the right end of the top line, only while the data is old (takes no width otherwise)
        tk.Frame(root, bg=ui.GRID, height=1).pack(fill="x", padx=ui.MARGIN, pady=(4, 0))
        # optimal: every column and gap at its max
        ui.cap_content(root, self.width_for(MAX_CHARS, ui.GAP_MAX) + 2 * ui.MARGIN)
        # least: MSG_ROWS rows of positions, the rule, MSG_ROWS of reminders
        self.cv = tk.Canvas(root, bg=ui.BG, highlightthickness=0, width=self.width_for(DEFAULT_CHARS),
                            height=2 * ui.MSG_ROWS * self.rh + RULE_PX)
        self.cv.pack(fill="both", expand=True, padx=ui.MARGIN, pady=(4, ui.MARGIN))
        self.cv.bind("<Configure>", lambda e: self.draw())
        self.cv.bind("<MouseWheel>", self.on_scroll)
        self.carry = ui.Carry(self.cv, self.font, self.drop)  # a row dragged onto a chart
        self.top = 0
        self.pos = 0.0  # where the fingers scrolled to (ui.scroll_rows); top: drawn at
        self.hover = None  # the hovered row's key (symbol)
        # from the session; insts (tick sizes): filled by a thread
        self.positions, self.balances, self.marks, self.insts = None, None, {}, {}
        self.stale = False  # the data is old: values dim
        self.ok, self.marks_at = True, time.time()  # the account is current; the last marks came
        self.looking = False  # find_ticks() is running
        # reminders (kurumi_trade.reminders): what find_reminders() looked up, and the daily bars (on_bars)
        self.listings, self.cal, self.last_days = {}, None, {}  # futures code -> listed contracts; CME calendar; option -> last trading day
        self.rem_for, self.rem_at, self.reminding, self.rem_err = None, 0.0, False, Trouble()
        self.bars_lock = threading.Lock()
        self.daily, self.daily_seen, self.daily_err, self.daily_done = {}, {}, {}, set()  # streamer -> {t: volume}; ms; why; history all come
        self.split, self.rpos, self.rtop = 0, 0.0, 0  # where the reminders section starts (px); its scrolling
        self.dirty = True
        # last: packed_height lays the window out (bindings above are in place by then)
        root.minsize(ui.min_width(root, DEFAULT_CELLS[0]), ui.least_height(root, ui.packed_height(root)))  # never narrower than a new window
        root.after(100, self.tick)

    def avail(self, w):
        """Chars for the columns and their gaps in a canvas w px wide."""
        return (w - 2 * PAD) // self.cw

    def width_for(self, cols, gap=GAP):
        return 2 * PAD + (sum(cols) + gap * (len(cols) - 1)) * self.cw

    # ---- data ----
    def on_account(self, m):
        """The session's positions and balances (None: not loaded yet)."""
        self.ok = m["ok"]
        if m["positions"] is None or m["balances"] is None:
            return
        if self.positions is None or quoted(m["positions"]) != quoted(self.positions):
            self.marks_at = time.time()  # (new symbols: their first marks are due)
        self.positions, self.balances, self.dirty = m["positions"], m["balances"], True
        link.want_quotes(quoted(self.positions))

    def find_ticks(self):
        """The tick sizes of symbols new here, once per symbol (orders caches them; stocks: no request), on a thread: the rows don't wait for them."""
        todo = [p for p in self.positions or [] if p["symbol"] not in self.insts and p["instrument-type"] in TICKED]
        if not todo or self.looking:
            return
        self.looking = True

        def work():
            for p in todo:
                try:
                    self.insts[p["symbol"]] = orders.typed(p["instrument-type"], p["symbol"])
                except (OSError, orders.ApiError) as e:  # no answer: asked again next time
                    if isinstance(e, orders.ApiError) and e.definite:
                        self.insts[p["symbol"]] = None
                except Exception:  # not listed / not understood: shown as given
                    self.insts[p["symbol"]] = None
            self.dirty = True
            if any(p["symbol"] not in self.insts for p in todo):
                time.sleep(PACE)
            self.looking = False
        threading.Thread(target=work, daemon=True).start()

    def find_reminders(self):
        """Look up what the reminders need, on a thread: the futures positions' listed contracts (market.futures_contracts: 20 products a request, cached) and the CME calendar, the options' last trading days (one request per option, once). Again every CHECK s (a listing's flags change), at once for new positions, after PACE s when it failed."""
        if self.positions is None or self.reminding:
            return
        held = frozenset((p["instrument-type"], p["symbol"]) for p in self.positions)
        if held == self.rem_for and age(self.rem_at) < CHECK:
            return
        self.reminding = True

        def work():
            ok = False
            try:
                codes = sorted({m.group(1) for k, s in held if k == "Future" and (m := FUT_ROOT.match(s))})
                access = access_token()
                listings = futures_contracts(codes, access) if codes else {}
                cal = Calendar("future", load_holidays(access)) if codes else None
                days = {s: reminders.last_day(k, s) for k, s in held if k in OPTIONS}
                self.listings, self.cal, self.last_days = listings, cal, days
                self.rem_err.set(None)
                ok = True
            except Exception as e:  # (the last ones stay, dim; again after PACE s)
                self.rem_err.set(why(e) or str(e))
            self.rem_for, self.rem_at = held, time.time() if ok else time.time() - CHECK + PACE
            self.reminding, self.dirty = False, True
        threading.Thread(target=work, daemon=True).start()

    def held_futures(self):
        """[(position symbol, its contract item, its product's listed items)] of the futures positions whose listing is known."""
        out = []
        for p in self.positions or []:
            m = FUT_ROOT.match(p["symbol"]) if p["instrument-type"] == "Future" else None
            items = self.listings.get(m.group(1)) if m else None
            item = next((f for f in items or [] if f["symbol"] == p["symbol"]), None)
            if item is not None:
                out.append((p["symbol"], item, items))
        return out

    def want_daily(self):
        """The daily bars the roll reminders compare: each futures position's contract and the next one."""
        series = set()
        for _, item, items in self.held_futures():
            nxt = reminders.next_contract(item, items)
            if nxt:
                series |= {(item["streamer-symbol"], DAILY), (nxt["streamer-symbol"], DAILY)}
        link.want_candles(sorted(series))

    def on_bars(self, m):
        """The session's daily bars (Link.want_candles), on the thread that reads them."""
        with self.bars_lock:
            if m["op"] == "bars":
                s = m["key"].partition("{")[0]
                b = {} if m["reset"] else self.daily.setdefault(s, {})
                b.update({t: v for t, *_, v in m["bars"]})
                self.daily[s] = b
            else:
                for k, f in m["series"].items():
                    s = k.partition("{")[0]
                    self.daily_seen[s], self.daily_err[s] = f["seen"], f["error"]
                    (self.daily_done.add if f.get("complete") else self.daily_done.discard)(s)
        self.dirty = True

    def reminder_lines(self, now=None):
        """(lines [(date, text, symbol a click sends, shown symbol)] by date, known: every position's could be told, live: from current data)."""
        now = time.time() if now is None else now
        out, known, live = [], True, self.rem_err.text() is None
        today, et_today = reminders.trade_date(now), datetime.fromtimestamp(now, NY).date()
        with self.bars_lock:
            bars = {s: dict(b) for s, b in self.daily.items() if s in self.daily_done}
            seen = dict(self.daily_seen)
        for p in self.positions or []:
            kind, sym = p["instrument-type"], p["symbol"]
            if kind == "Future" and (m := FUT_ROOT.match(sym)) and m.group(1) not in self.listings:
                known = False  # (its listing not read yet; read, without it: nothing to tell)
            elif kind in OPTIONS:
                if sym not in self.last_days:
                    known = False
                elif (r := reminders.option_line(sym, self.last_days[sym], et_today)):
                    out.append((*r, orders.short_symbol(sym)))
        for sym, item, items in self.held_futures():
            nxt = reminders.next_contract(item, items)
            if nxt:
                for s in (item["streamer-symbol"], nxt["streamer-symbol"]):
                    if s not in bars:
                        known = False
                    elif age(seen.get(s, 0) / 1000) > LATE:
                        live = False
            if self.cal is not None:
                out += [(*r, sym) for r in reminders.future_lines(item, items, bars, self.cal, today)]
        return sorted(out), known, live

    def daily_problem(self):
        """Why the daily bars aren't current, once they have been old for LATE s (the board), or None."""
        with self.bars_lock:
            for s in self.daily_seen:
                if age(self.daily_seen[s] / 1000) > LATE and self.daily_err.get(s):
                    return f"reminders {s}: {self.daily_err[s]}"
        return None

    # ---- drawing ----
    def on_scroll(self, e):
        if not e.delta:
            return
        if e.y >= self.split:  # over the reminders
            self.rpos -= e.delta * SCROLL_PT
        else:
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
                 f"bp {money(num(b.get('equity-buying-power')))}"]
        # equal-width fields, text left aligned, together as wide as the table at full width; narrower window: all shrink alike, with "…"
        full = (sum(MAX_CHARS) + ui.GAP_MAX * (len(MAX_CHARS) - 1)) // len(parts)
        room = max(len(parts), (self.summary.winfo_width() - 2 * PAD) // self.cw)  # as the table's
        n = min(full, room // len(parts))
        self.summary.configure(text="".join(clip(t, n - 1).ljust(n) for t in parts).rstrip(),
                               fg=ui.DIM if self.stale else ui.FG)
        avail = self.avail(w)
        widths, gap = ui.columns(DEFAULT_CHARS, KINDS, MAX_CHARS, avail, len(DEFAULT_CHARS) - 1, MIN_CHARS)
        rems, known, live = self.reminder_lines()
        # the reminders at the bottom: the rows their lines need, MSG_ROWS at least; the positions (the main section, scrollable) take the rest. A shorter window takes rows from the reminders first, down to MSG_ROWS, then from the positions, down to MSG_ROWS; filled from the top, so below that (the least height rounded down to the grid) the reminders, the bottommost, give up the last px
        need = (1 + len(data)) if data else 1
        avail = max(0, h - RULE_PX)
        sec = max(ui.MSG_ROWS, min(len(rems), avail // self.rh - need)) * self.rh
        main = max(avail - sec, min(min(need, ui.MSG_ROWS) * self.rh, avail))
        self.split = split = main + RULE_PX
        cv.create_line(0, main + RULE_PX // 2, w, main + RULE_PX // 2, fill=ui.GRID)
        self.draw_positions(data, widths, gap, w, main)
        self.draw_reminders(rems, known, live, widths[0], gap, w, split, h)

    def draw_positions(self, data, widths, gap, w, h):
        cv = self.cv
        if not data:
            cv.create_text(PAD, self.rh / 2, text="no positions", anchor="w", font=self.font, fill=ui.DIM)
            return
        lines = [(HEAD, ui.DIM)] + [(r["cells"], ui.FG if not r["pl"] else (ui.UP if r["pl"] > 0 else ui.DN))
                                    for r in data]
        self.pos, self.top = ui.scroll_rows(self.pos, self.rh, len(lines) * self.rh, h, self.top)
        for k, (cells, fg) in enumerate(lines):
            y = k * self.rh - self.top
            if y < 0 or y + self.rh > h:  # (whole rows, above the rule)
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
                x += (n + gap) * self.cw
            if k:  # after its text: the hover brightens it
                sym = data[k - 1]["symbol"]
                ui.clickable_row(cv, tag, rect, sym, self, lambda s=sym: self.trade(s), carry=(self.carry, sym))

    def draw_reminders(self, rems, known, live, sym_n, gap, w, y0, h):
        """The reminders section, y0 to h: a line per reminder (the symbol in the symbol column, then the text), dim while some position's couldn't be told yet or the data is old; "loading" before anything is known, "no reminders" once nothing is due."""
        cv = self.cv
        if not rems:
            word = "no reminders" if known else "loading"
            cv.create_text(PAD, y0 + self.rh / 2, text=word, anchor="w", font=self.font, fill=ui.DIM)
            return
        self.rpos, self.rtop = ui.scroll_rows(self.rpos, self.rh, len(rems) * self.rh, h - y0, self.rtop)
        fg = ui.FG if known and live else ui.DIM
        rest = max(1, self.avail(w) - sym_n - gap)
        for k, (_, text, send, shown) in enumerate(rems):
            y = y0 + k * self.rh - self.rtop
            if y < y0 or y >= h:  # (the last one may be cut at the bottom: the least height rounded down)
                continue
            tag, key = f"rem{k}", ("reminder", shown, text)
            rect = cv.create_rectangle(0, y, w, y + self.rh, fill=ui.BG, outline="", tags=tag)
            cv.create_text(PAD, y + self.rh / 2, text=clip(shown, sym_n), anchor="w", font=self.font, fill=fg, tags=tag)
            cv.create_text(PAD + (sym_n + gap) * self.cw, y + self.rh / 2, text=clip(text, rest), anchor="w",
                           font=self.font, fill=fg, tags=tag)
            ui.clickable_row(cv, tag, rect, key, self, lambda s=send: self.trade(s), carry=(self.carry, send))

    def trade(self, symbol):
        """A row click: the portfolio's link group takes symbol (its trade windows: default form), and so does every ungrouped trade window (none: nothing opens)."""
        def done(r):
            if not r.get("ok"):
                self.flash(r.get("error", "failed"))
        link.request({"op": "link_symbol", "symbol": symbol, "trade": True, "free": True}, done)

    def drop(self, symbol, pid):
        """A row dropped on a window (process pid): a chart, options or trade window there takes the symbol, and its link group (session op drop)."""
        link.request({"op": "drop", "symbol": symbol, "pid": pid},
                     lambda r: r.get("ok") or self.flash(r.get("error", "failed")))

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
            if op == "account":
                self.on_account(m)
            elif op == "quotes":
                marks, self.marks_at = marks_of(m["items"]), time.time()
                if marks != self.marks:
                    self.marks, self.dirty = marks, True
            elif op == "set" and "group" in m:  # (a symbol from the group: nothing to show)
                self.set_group(m["group"])
        self.find_ticks()
        self.find_reminders()
        self.want_daily()
        link.health("reminders", self.rem_err.text() and f"reminders: {self.rem_err.text()}" or self.daily_problem())
        stale = not self.ok or bool(link.quoted) and age(self.marks_at) > LATE
        if stale != self.stale:  # old values: dim (the controller board says why)
            self.stale, self.dirty = stale, True
        if self.dirty:
            self.dirty = False
            self.draw()
        self.root.after(200, self.tick)


def main():
    global link
    wid, a = parse_args(lambda p: None)
    need_session(wid)
    st = a.state
    app = None
    link = Link(wid, want=["account"], on_bars=lambda m: app and app.on_bars(m))
    root = tk.Tk()
    root.title("portfolio")
    setup_window(root, link, st.get("geometry"), cells=DEFAULT_CELLS)
    app = Portfolio(root, st)
    root.protocol("WM_DELETE_WINDOW", root.destroy)
    root.mainloop()


if __name__ == "__main__":
    main()
