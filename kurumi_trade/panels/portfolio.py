"""Portfolio panel: the account's balances and open positions with their open P/L.

- Top line: net (liquidating value), bp (cents), uncolored: two equal-width fields that together span the table's full width.
- Row per position: symbol, quantity (short < 0), average open price (to the tick's decimals: stocks cents), mark (to the nearest tick of the instrument), open p/l (cents). P/L = (mark - average) x quantity x multiplier, from the mark as shown. No day P/L: for positions opened today the previous close would give a false number.
- Everything comes from the session: marks every second (tastytrade's REST snapshot, the price source of the trade widget and auto mid), positions and balances as tastytrade pushes their changes. net is tastytrade's own number: it recomputes it every few minutes, so it can lag a trade. No marks for LATE s, or the account not updating: the last values stay, dim (the problem itself is on the controller board).
- Link group chip at the top left. Rows act like buttons (highlighted while hovered, like the chart's trade button): clicking a position gives its symbol to the group (trade windows there: default form) and to every ungrouped trade window (none: nothing opens). A symbol from the group changes nothing here (the portfolio shows every position). Dragged onto a chart, options or trade window, a row gives it its symbol, and its link group follows (session op drop); clicks act on release.
- Reminders (kurumi_trade.reminders), under a rule below the positions: a futures contract once the next one traded more on the previous trade date, or from 5 CME trading days before its closing-only date; an option on its last trading day. A line per reminder, by date, clickable as a row (a futures one sends the next contract). "loading" until every position's could be told, "no reminders" when none is due; dim while some couldn't or the data is old (the board says why). The section takes its lines' rows, 3 at least, at the bottom; the positions take the rest; a shorter window takes rows from it first, down to 3 (MSG_ROWS), then from the positions, down to 3; the least height holds both.
- Columns: DEFAULT_CHARS in a new window; a wider one widens them by the table rules (static/ui.js columns: gaps, prices, symbol, others, a char each in turn, up to MAX_CHARS; what's left over is at the right edge); cut text ends in "…". Trackpad scrolls.
"""
import threading
import time
from datetime import datetime
from decimal import Decimal

from .. import orders, reminders
from ..api import access_token, why
from ..market import FUT_ROOT, NY, Calendar, futures_contracts, load_holidays
from ..timing import CHECK, LATE, PACE, Trouble, age
from .base import Panel
from .table import GAP_MAX, column_max

HEAD = ["symbol", "qty", "avg", "mark", "p/l"]
COLORED = {4}  # p/l: green up, red down (as the watchlist's %); the rest plain
DEFAULT_CHARS = [7, 4, 8, 8, 8]   # symbol, qty, avg, mark, p/l (+1234.56): in a new panel (6 cells)
KINDS = ["symbol", "other", "price", "price", "price"]
MAX_CHARS = [column_max(k, m) for k, m in zip(KINDS, [None, 6, None, None, None])]  # qty: -10000
MIN_CHARS = [6, 3, 4, 4, 4]
RIGHT = [1, 2, 3, 4]  # numbers right aligned
TICKED = ("Equity", "Future", "Equity Option", "Future Option")  # positions whose prices go on their tick
OPTIONS = ("Equity Option", "Future Option")
DAILY = "1d"       # the bars the roll reminder compares (the previous trade date's volume)
TICK = 0.2         # s between looks at what changed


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


class Portfolio(Panel):
    WANT = ("account",)
    CELLS = (6, 14)
    LEAST = (6, 6)  # 3 rows of positions, the rule, 3 of reminders (static/view.js sections)

    def setup(self):
        self.title("portfolio")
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
        self.dirty = True
        self.put("cols", {"start": DEFAULT_CHARS, "kinds": KINDS, "maxes": MAX_CHARS, "mins": MIN_CHARS, "right": RIGHT,
                          "full": sum(MAX_CHARS) + GAP_MAX * (len(MAX_CHARS) - 1)})
        self.tick()

    # ---- data ----
    def on_account(self, m):
        """The session's positions and balances (None: not loaded yet)."""
        self.ok = m["ok"]
        if m["positions"] is None or m["balances"] is None:
            return
        if self.positions is None or quoted(m["positions"]) != quoted(self.positions):
            self.marks_at = time.time()  # (new symbols: their first marks are due)
        self.positions, self.balances, self.dirty = m["positions"], m["balances"], True
        self.link.want_quotes(quoted(self.positions))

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
        self.link.want_candles(sorted(series))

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

    # ---- the view ----
    def draw(self):
        if self.positions is None:
            return
        data, _ = rows(self.positions, self.marks, self.insts)
        b = self.balances or {}
        self.put("summary", {"parts": [f"net {money(num(b.get('net-liquidating-value')))}",
                                       f"bp {money(num(b.get('equity-buying-power')))}"], "dim": self.stale})
        self.put("table", {"head": HEAD, "empty": "no positions", "rows": [
            {"k": r["symbol"], "c": r["cells"], "s": r["symbol"],
             "fg": ["fg"] + [("dim" if self.stale else ("fg" if i not in COLORED or not r["pl"] else "up" if r["pl"] > 0 else "dn"))
                             for i in range(1, len(HEAD))]} for r in data]})
        rems, known, live = self.reminder_lines()
        self.rems = rems
        self.put("rems", {"lines": [{"k": k, "text": text, "s": send, "shown": shown} for k, (_, text, send, shown) in enumerate(rems)],
                          "empty": "no reminders" if known else "loading", "dim": not (known and live)})

    def ev_row(self, m):
        """A row click: the portfolio's link group takes the symbol (its trade panels: default form), and so does every ungrouped trade panel (none: nothing opens)."""
        if any(p["symbol"] == m.get("k") for p in self.positions or []):
            self.pick(m["k"], trade=True, free=True)

    def ev_rem(self, m):
        """A reminder clicked: as a row, its symbol (a futures one: the next contract)."""
        k = m.get("k")
        if isinstance(k, int) and 0 <= k < len(getattr(self, "rems", [])):
            self.pick(self.rems[k][2], trade=True, free=True)

    def on_session(self, m):
        op = m.get("op")
        if op == "account":
            self.on_account(m)
        elif op == "quotes":
            marks, self.marks_at = marks_of(m["items"]), time.time()
            if marks != self.marks:
                self.marks, self.dirty = marks, True

    def on_bars(self, m):
        """The session's daily bars (link.want_candles), on the thread that reads them."""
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

    def tick(self):
        self.find_ticks()
        self.find_reminders()
        self.want_daily()
        self.link.health("reminders", self.rem_err.text() and f"reminders: {self.rem_err.text()}" or self.daily_problem())
        stale = not self.ok or bool(self.link.quoted) and age(self.marks_at) > LATE
        if stale != self.stale:  # old values: dim (the controller board says why)
            self.stale, self.dirty = stale, True
        if self.dirty:
            self.dirty = False
            self.draw()
        self.after(TICK, self.tick)


PANEL = Portfolio
