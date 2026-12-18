"""Watchlist panel: one of the account's tastytrade watchlists (the same lists as the tastytrade app), with quotes; symbols can be added and deleted here.

- Top bar: link-group chip, the list (dropdown of the account's watchlists, plus "new…" to create one and "delete…" to delete the shown one, after a yes / no confirmation in the top bar), and the symbol box ("symbol" while empty): a picked stock, index (VIX, SPX), futures contract or option is added at the end of the list. A futures root (/NNQ, listed first in the search) is added as the root, as tastytrade's own lists: the row follows the front contract (tastytrade's active month, looked up again every KEEP s, so a roll shows), quoted at that contract and shown as /NNQ with its month in dim (Z6); a click gives the contract. A contract picked (/NNQH7) is added as that contract.
- Row per symbol, in the list's own order (never sorted here): symbol, last, % change, date, and x, which deletes the symbol from the list. Columns: DEFAULT_CHARS at least, room left by the table rules (static/ui.js columns: gaps, price, symbol, others, a char each in turn, up to MAX_CHARS); x after the last column, a gap apart; what's left over is at the right edge. date: a stock's next earnings report date (MM/DD; blank when tastytrade has none, or only the last report's, which it keeps until the next is set), highlighted while the regular session now open (or else the next one) is the stock's last before its earnings report, the session to act in before the release (market.earnings_session: tastytrade's expected report date; AMC on D: D's session; BMO on D: the trading day before; an unknown time: either). It shows from the close before that session until its close. Dates are read again every KEEP s and at once for a symbol new to the list; if that fails, the dates dim (the board says why). Futures and options: their last trading date instead (fetch_last_trade: a contract's last-trade-date, a root's front contract's; an option's stops-trading-at, so AM-settled index options show the day before expiration, SPX 12/18 -> 12/17), MM/DD, MM/DD/YYYY when a year or more ahead or past; not highlighted; a failed fetch dims them (the board says why). The % change is from the previous close (stocks: the regular session's close; futures: the settlement), green up, red down. Before / after the regular session last can be an extended-hours trade; the change is still measured from the previous close, as brokers do. A missing value (no quote, no previous close) shows "-", never 0 or an old number. A halted symbol shows "halted" in red in place of the % change.
- Rows act like buttons (hover highlight, as the chart's trade button): clicking one gives its symbol to the watchlist's group, if any (session op link_symbol; its trade windows reset), and to every ungrouped trade window (none: nothing opens). Clicks act on release. Dragged onto a chart, options or trade window, a row gives it its symbol, and its link group follows, as on a click.
- Dragged (past 4 px), a row's symbol follows the pointer. Over the list it is reordered: the row is highlighted as selected text, a line shows where it will go, the list scrolls at the top / bottom edge; onto a chart, options or trade window, it takes the symbol (above). The drop shows the new order at once and writes it to the account (as other edits: the list re-read first, the symbol put before the one it now precedes, so edits made elsewhere are kept); a failure puts the old order back, with the error dropped under the top row.
- Quotes and the lists come from the session (quotes every second; the lists every minute, so edits made in the tastytrade app show up, and at once after an edit here). No quotes for LATE s: the last values stay, dim (the problem itself is on the controller board).
- Edits go to the account (PUT /watchlists/{name} replaces the whole list): each edit first re-reads the list, then changes only its one symbol, so edits made elsewhere since the last refresh are kept. A panel writes its edits one at a time, in click order (edit_loop): two at once both read the same list, and the second write put back what the first deleted. An edit that fails shows its error in red at the top right.
"""
import queue
import threading
import time
import urllib.parse
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from .. import orders, reminders
from ..api import access_token, reads, request, why
from ..market import FUT_ROOT, Calendar, earnings_session, futures_contracts, load_holidays, symbol_kind
from ..timing import KEEP, LATE, PACE, Trouble, age
from .base import Panel
from .symbols import Box
from .table import column_max

HEAD = ["symbol", "last", "%", "date"]
DEFAULT_CHARS = [7, 8, 7, 5]  # symbol, last, %, date (MM/DD): at least; a new panel's (5 cells)
KINDS = ["symbol", "price", "other", "other"]
MAX_CHARS = [column_max(k, m) for k, m in zip(KINDS, [None, None, 8, 10])]  # %: +123.45%; date: MM/DD/YYYY
MIN_CHARS = [4, 4, 4, 5]      # narrower than a new panel
RIGHT = [1, 2]
CHUNK = 100                 # symbols per market-data request
ET = ZoneInfo("America/New_York")
DATED = ("Future", "Equity Option", "Future Option")  # their date: the last trading date (stocks: earnings)
TICK = 0.2


def num(v):
    """A positive price, else None (missing, 0, junk)."""
    try:
        d = Decimal(str(v))
    except ArithmeticError:
        return None
    return d if d.is_finite() and d > 0 else None


def fmt(p, inst=None):
    """A price to the instrument's tick decimals; unknown instrument: at least 2 decimals."""
    return orders.show_price(p, inst)


def entries(wl):
    return [{"symbol": e["symbol"], "instrument-type": e.get("instrument-type", "Equity")}
            for e in wl.get("watchlist-entries") or []]


def row(entry, q, inst=None):
    """Display cells (symbol, last, % change) and the change (None if unknown; it colors the %) for one entry and its quote (or None)."""
    sym = entry["symbol"]
    if not q:
        return [orders.short_symbol(sym), "-", "-"], None, False
    last, prev = num(q.get("last")), num(q.get("prev-close"))
    chg = last - prev if last is not None and prev is not None else None
    halted = bool(q.get("is-trading-halted"))
    pct = "halted" if halted else "-" if chg is None else f"{chg / prev * 100:+.2f}%"
    return [orders.short_symbol(sym), fmt(last, inst), pct], chg, halted


def list_fronts(ents, insts):
    """A list's futures roots (/NNQ) -> front contract (None: none listed). insts (symbol -> Instrument, for tick sizes) gets the roots' contracts and, once per symbol, the stocks' and futures' (orders caches them)."""
    roots = [e["symbol"] for e in ents if e["instrument-type"] == "Future" and orders.is_future_root(e["symbol"])]
    got = orders.fronts(roots) if roots else {}
    fronts = {r: got.get(r) for r in roots}
    insts.update({r: f for r, f in fronts.items() if f})
    for e in ents:
        if e["symbol"] not in insts and e["instrument-type"] in ("Equity", "Future"):
            try:
                insts[e["symbol"]] = orders.typed(e["instrument-type"], e["symbol"])
            except LookupError:
                insts[e["symbol"]] = None
    return fronts


def quoted(ents, fronts):
    """The symbols to quote for a list (Link.want_quotes), a futures root at its front contract."""
    by = {}
    for e in ents:
        sym, kind = e["symbol"], orders.QUOTE_KIND.get(e["instrument-type"])
        if sym in fronts:
            sym = fronts[sym] and fronts[sym].symbol
        if kind and sym:
            by.setdefault(kind, []).append(sym)
    return by


def with_roots(items, fronts):
    """Quotes by the list's own symbols: a root's is its front contract's."""
    return {**items, **{r: items.get(f.symbol) if f else None for r, f in fronts.items()}}


def wl_path(name):
    return "/watchlists/" + urllib.parse.quote(name, safe="")


def edit_list(name, change):
    """Re-read watchlist name, apply change(entries) -> entries, write it back. Returns the API's reply."""
    tok = access_token()
    wl = request("GET", wl_path(name), tok)["data"]
    body = {"name": wl.get("name", name), "watchlist-entries": change(entries(wl))}
    for k in ("group-name", "order-index"):
        if wl.get(k) is not None:
            body[k] = wl[k]
    return request("PUT", wl_path(name), tok, body=body)["data"]


class Watchlist(Panel):
    WANT = ("watchlists",)
    CELLS = (5, 14)
    LEAST = (5, 4)

    def setup(self):
        self.title("watchlist")
        self.list = self.state.get("list")
        self.stale = False  # the data is old: its values dim (the controller board says why)
        self.moved = None  # a reorder written / being written: {"list", "order", "done"} (shown until a lists fetch that started after it is done)
        self.removed = {}  # (list, symbol) deleted here -> time the account took it (None: still being written); hidden until a lists fetch that started after that
        # filled by the threads, read by the panel's thread
        self.lists = None          # [watchlist] from the account, or None before the first load
        self.items = {}            # the session's last quotes (symbol -> market-data fields)
        self.quotes, self.insts = {}, {}  # quotes: items by the list's own symbols (with_roots)
        self.fronts = {}  # futures roots in the list (/NNQ) -> front contract (orders.front), None if none
        self.ok_at, self.err = None, Trouble()  # last quotes; the symbols failing to be looked up
        self.cal = None             # the equity calendar (holidays), for the earnings mark
        self.earnings = {}          # stock symbol -> (expected report date, "BMO" / "AMC" / None)
        self.earn_at = 0.0          # when they were read
        self.earn_err = Trouble()   # the earnings reads failing: the marks dim
        self.last_trade = {}        # futures / option symbol -> last trading date (YYYY-MM-DD, ET)
        self.trade_err = Trouble()  # the last-trading-date reads failing: those dates dim
        self.old = None             # what dims now (tick)
        self.busy = set()          # symbols being added / deleted
        self.edits = queue.Queue()  # edits waiting to be written, in click order (edit_loop)
        self.gone = set()          # lists being deleted: hidden until the account has dropped them
        self.wake = threading.Event()
        self.dirty = True
        self.msgs = []             # errors from edit threads, shown by tick()
        self.put("cols", {"start": DEFAULT_CHARS, "kinds": KINDS, "maxes": MAX_CHARS, "mins": MIN_CHARS, "right": RIGHT, "x": True})
        self.box = Box(self, "box", "", self.add, size="watch")
        threading.Thread(target=self.fetch_loop, daemon=True).start()
        threading.Thread(target=self.edit_loop, daemon=True).start()
        self.tick()

    def cleanup(self):
        self.wake.set()
        self.edits.put(None)

    def current(self):
        """The shown list's entries."""
        wl = next((w for w in self.lists or [] if w["name"] == self.list), None)
        es = entries(wl) if wl else []
        gone = {s for (n, s) in list(self.removed) if n == self.list}
        es = [e for e in es if e["symbol"] not in gone]  # deleted here: gone at once
        m = self.moved
        if m and m["list"] == self.list:  # a reorder not yet back from the account: its order
            rank = {s: i for i, s in enumerate(m["order"])}
            es = sorted(es, key=lambda e: rank.get(e["symbol"], len(rank)))
        return es

    # ---- data (thread) ----
    def on_lists(self, items, sent):
        """The account's watchlists, as the session asked for them at `sent` (time.time())."""
        m = self.moved
        if m and m["done"] and sent > m["done"]:  # this answer has the reorder: no override
            self.moved = None
        for k, done in list(self.removed.items()):  # this answer has the delete
            if done and sent > done:
                self.removed.pop(k, None)
        # a list deleted here may still come back in an answer asked for before
        self.gone &= {w["name"] for w in items}
        lists = [w for w in items if w["name"] not in self.gone]
        if lists != self.lists:
            self.lists = lists
            self.wake.set()
        self.dirty = True

    def fetch_loop(self):
        while not self.closed:
            try:
                ents = self.current()
                self.fronts = list_fronts(ents, self.insts)
                self.err.set(None)
                self.link.want_quotes(quoted(ents, self.fronts))
                stocks = {e["symbol"] for e in ents if e["instrument-type"] == "Equity"}
                if stocks and (age(self.earn_at) > KEEP or stocks - set(self.earnings)):
                    try:
                        self.fetch_earnings(stocks)
                        self.earn_err.set(None)
                        self.dirty = True
                    except Exception as e:  # keep the last dates; the marks dim, the board says why
                        self.earn_err.set(why(e))
                try:
                    last = self.last_trade
                    self.fetch_last_trade(ents)
                    self.trade_err.set(None)
                    self.dirty = self.dirty or last != self.last_trade
                except Exception as e:  # keep the last dates; they dim, the board says why
                    self.trade_err.set(why(e))
            except Exception as e:  # network / API: keep the last values, show the failure
                self.err.set(why(e))
            self.wake.wait(PACE)
            self.wake.clear()

    def fetch_earnings(self, stocks):
        """Expected earnings report dates of the list's stocks (tastytrade market-metrics)."""
        days = load_holidays(access_token())
        if self.cal is None:
            self.cal = Calendar("equity", days)
        self.cal.set_holidays(days)
        got, syms, at = {}, sorted(stocks), time.time()
        for i in range(0, len(syms), CHUNK):
            q = urllib.parse.quote(",".join(syms[i:i + CHUNK]), safe=",/")
            path = f"/market-metrics?symbols={q}"
            items = request("GET", path, access_token())["data"]["items"]
            at = min(at, reads.at(path))
            for it in items:
                er = it.get("earnings") or {}
                got[it["symbol"]] = (er.get("expected-report-date"), er.get("time-of-day")) if er.get("visible") else (None, None)
        self.earnings, self.earn_at = {**{s: (None, None) for s in syms}, **got}, at

    def fetch_last_trade(self, ents):
        """Last trading dates of the list's futures and options. Futures (a root: its front contract): the contract's last-trade-date, from the product listings (market.futures_contracts, cached). Options: stops-trading-at (ET date; AM-settled
        index options stop the day before expiration: SPX 12/18 on 12/17), one request per option, once (kept for the process: it never changes), after the rows are drawn. A failed one is tried again at the next fetch."""
        out, codes = {}, {}
        for e in ents:
            if e["instrument-type"] == "Future":
                f = self.fronts.get(e["symbol"])
                sym = f.symbol if f else e["symbol"]
                m = FUT_ROOT.match(sym)
                if m:
                    codes.setdefault(m.group(1), []).append((e["symbol"], sym))
        if codes:
            listed = futures_contracts(list(codes), access_token())
            for code, pairs in codes.items():
                by = {f["symbol"]: f.get("last-trade-date") for f in listed.get(code, [])}
                for shown, sym in pairs:
                    out[shown] = by.get(sym)
        err = None
        for e in ents:
            kind, sym = e["instrument-type"], e["symbol"]
            if kind not in ("Equity Option", "Future Option"):
                continue
            try:
                out[sym] = reminders.last_day(kind, sym)
            except Exception as x:  # (the others still go; this one again next time)
                err = x
        self.last_trade = out
        if err:
            raise err

    def date_text(self, sym, kind):
        """The date column: a stock's next earnings report (earnings_date); a futures contract's or option's last trading date, MM/DD, MM/DD/YYYY when a year or more ahead (or past: an expired option kept in the list), "" when unknown."""
        if kind not in ("Future", "Equity Option", "Future Option"):
            return self.earnings_date(sym)
        d = self.last_trade.get(sym)
        if not d:
            return ""
        today = datetime.now(ET).date()
        day = datetime.strptime(d[:10], "%Y-%m-%d").date()
        return f"{d[5:7]}/{d[8:10]}" if 0 <= (day - today).days < 365 else f"{d[5:7]}/{d[8:10]}/{d[:4]}"

    def earnings_date(self, sym):
        """sym's next earnings report date as MM/DD, or "" (none, or tastytrade's date has
        passed: it keeps the last report until the next one is set)."""
        d, _ = self.earnings.get(sym, (None, None))
        today = datetime.now(ET).date().isoformat()
        return f"{d[5:7]}/{d[8:10]}" if d and d >= today else ""

    def earnings_mark(self, sym):
        """True if the regular session now open (or else the next) is sym's last before its earnings report."""
        d, tod = self.earnings.get(sym, (None, None))
        return bool(d and self.cal and earnings_session(d, tod, self.cal, time.time() * 1000))

    def run_edit(self, label, work):
        """work() (writes to the account) queued: edits are written one at a time, in click order (edit_loop), then the session re-reads the lists; errors flash."""
        self.busy.add(label)
        self.dirty = True
        self.edits.put((label, work))

    def edit_loop(self):
        """Write the queued edits one at a time (thread). Each re-reads the list and puts back the whole of it (PUT replaces it), so two at once lost one: quick deletes of A and B both read A B C, wrote B C, then A C, and A came back."""
        while not self.closed:
            item = self.edits.get()
            if item is None:
                return
            label, work = item
            try:
                work()
                self.link.send({"op": "watchlists"})  # the session reads the lists again, for every window
            except Exception as e:
                self.msgs.append(f"{label}: " + (getattr(e, "reasons", None) and e.reasons() or str(e)))
            self.busy.discard(label)
            self.wake.set()
            self.dirty = True

    # ---- edits ----
    def add(self, raw):
        name = self.list
        if not name:
            self.box.failed("no list: make one with new…")
            return

        def work():
            sym = raw.strip().upper()
            if not sym.startswith((".", "/")) and symbol_kind(sym, access_token()) == "index":
                e = {"symbol": sym, "instrument-type": "Index"}  # VIX, SPX: quotes only, no orders
            else:
                inst = orders.instrument(raw)  # stocks, futures contracts (/MES -> /MESZ6), options
                if inst.type == "Future" and orders.is_future_root(sym):  # a root: the root (/NNQ), shown at its front contract
                    e = {"symbol": orders.future_root(inst.symbol) or inst.symbol, "instrument-type": "Future"}
                else:
                    e = {"symbol": inst.symbol, "instrument-type": inst.type}
                    self.insts[inst.symbol] = inst
            self.removed.pop((name, e["symbol"]), None)  # deleted here just before: back
            return edit_list(name, lambda es: es if any(x["symbol"] == e["symbol"] for x in es) else es + [e])
        self.box.show("")
        self.run_edit(f"add {raw.upper()}", work)

    def delete(self, sym):
        """sym off the shown list: gone from the rows at once; written to the account (re-read first); a failure brings the row back (and the error shows)."""
        name, key = self.list, (self.list, sym)
        self.removed[key] = None

        def work():
            try:
                edit_list(name, lambda es: [x for x in es if x["symbol"] != sym])
                self.removed[key] = time.time()
            except Exception:
                self.removed.pop(key, None)
                raise
        self.dirty = True
        self.run_edit(f"delete {sym}", work)

    def move(self, sym, gap):
        """Move sym to gap (0: first ... n: last, in the shown order): shown at once, written to the account (re-read first: sym goes before the symbol it now precedes here, so edits made elsewhere are kept). A failure puts the old order back."""
        order = [e["symbol"] for e in self.current()]
        i = order.index(sym)
        if gap in (i, i + 1):
            return
        new = order[:]
        new.insert(gap, sym)
        del new[i if gap > i else i + 1]
        before = new[new.index(sym) + 1] if new[-1] != sym else None
        name = self.list
        m = self.moved = {"list": name, "order": new, "done": None}

        def change(es):
            x = next((e for e in es if e["symbol"] == sym), None)
            if x is None:  # deleted elsewhere meanwhile
                return es
            es = [e for e in es if e is not x]
            at = next((k for k, e in enumerate(es) if e["symbol"] == before), len(es))
            return es[:at] + [x] + es[at:]

        def work():
            try:
                edit_list(name, change)
                m["done"] = time.time()
            except Exception:
                if self.moved is m:
                    self.moved = None
                raise
        self.dirty = True
        self.run_edit(f"move {sym}", work)

    def ev_move(self, m):
        """A row dropped in the list: to gap (0: first ... n: last, in the shown order)."""
        order = [e["symbol"] for e in self.current()]
        gap = m.get("gap")
        if m.get("k") in order and isinstance(gap, int) and 0 <= gap <= len(order) and not any(b.startswith("move ") for b in self.busy):
            self.move(m["k"], gap)
            self.draw()

    def ev_x(self, m):
        if any(e["symbol"] == m.get("k") for e in self.current()):
            self.delete(m["k"])
            self.draw()

    def ev_list(self, m):
        if any(w["name"] == m.get("name") for w in self.lists or []):
            self.show_list(m["name"])

    def ev_newlist(self, m):
        self.create_list(str(m.get("name") or "").strip())

    def ev_dellist(self, m):
        self.delete_list()

    def delete_list(self):
        """Confirmed: delete the shown list from the account; the next list shows."""
        name = self.list
        if not name:
            return
        self.gone.add(name)
        self.lists = [w for w in self.lists or [] if w["name"] != name]  # gone here at once
        self.list = None  # tick() shows the first list left

        def work():
            try:
                return request("DELETE", wl_path(name), access_token())
            except Exception:
                self.gone.discard(name)  # still there: show it again
                raise
        self.run_edit(f"delete list {name}", work)

    def show_list(self, name):
        self.list = name
        self.link.report(list=name)
        self.wake.set()
        self.dirty = True

    def create_list(self, name):
        if not name:
            return
        if any(w["name"] == name for w in self.lists or []):
            self.show_list(name)
            return

        def work():
            body = {"name": name, "watchlist-entries": []}
            return request("POST", "/watchlists", access_token(), body=body)["data"]
        self.run_edit(f"new list {name}", work)
        self.show_list(name)

    # ---- the view ----
    def draw(self):
        names = [x["name"] for x in self.lists or []]
        self.put("lists", {"names": names, "list": self.list})
        if self.lists is None:
            return self.put("table", {"head": HEAD, "rows": [], "empty": "loading"})
        if self.list not in names:
            msg = "no watchlists: make one with new…" if not names else "pick a list"
            if self.list and any(b.startswith("new list") for b in self.busy):
                msg = "creating"
            return self.put("table", {"head": HEAD, "rows": [], "empty": msg})
        rows = []
        for e in self.current():
            sym, kind = e["symbol"], e["instrument-type"]
            cells, chg, halted = row(e, self.quotes.get(sym), self.insts.get(sym))
            fg = ["fg", "fg", ("dn" if halted or chg < 0 else "up") if (chg or halted) else "fg", "fg"]
            if self.stale:  # old values: dim, not current-looking
                fg[1:] = ["dim"] * 3
            ed = self.date_text(sym, kind)
            stock = kind not in DATED
            mark = bool(ed) and stock and self.earnings_mark(sym)
            if ed:
                fg[3] = "dim" if (self.earn_err if stock else self.trade_err).text() else "hi" if mark else "fg"
            f = self.fronts.get(sym)
            r = {"k": sym, "c": cells + [ed], "fg": fg, "s": f.symbol if f else sym,
                 "x": None if f"delete {sym}" in self.busy else 1}
            if f and f.symbol.startswith(cells[0]):  # a root: /NNQ, then Z6 dim
                r["tail"] = f.symbol[len(cells[0]):]
            if mark:
                r["mark"] = 3
            rows.append(r)
        self.put("table", {"head": HEAD, "rows": rows, "empty": "no symbols",
                           "moving": any(b.startswith("move ") for b in self.busy)})

    def ev_row(self, m):
        """A row click: the watchlist's link group takes the symbol, and every ungrouped trade panel (none: nothing opens)."""
        sym = m.get("k")
        if any(e["symbol"] == sym for e in self.current()):
            f = self.fronts.get(sym)
            self.pick(f.symbol if f else sym, trade=True, free=True)  # a futures root: its contract

    def on_session(self, m):
        op = m.get("op")
        if op == "lists":
            self.on_lists(m["items"], m["sent"])
        elif op == "quotes":
            self.items, self.ok_at = m["items"], time.time()

    def tick(self):
        while self.msgs:
            self.flash(self.msgs.pop(0))
        link = self.link
        link.health("quotes", f"watchlist: {self.err.text()}" if self.err.text() else None)
        quotes = with_roots(self.items, self.fronts)
        if quotes != self.quotes:
            self.quotes, self.dirty = quotes, True
        stale = bool(self.ok_at and link.quoted) and (bool(self.err.text()) or age(self.ok_at) > LATE)
        if stale != self.stale:  # old quotes: dim (the board says why)
            self.stale, self.dirty = stale, True
        earn, trade = self.earn_err.text(), self.trade_err.text()
        link.health("earnings", f"watchlist earnings dates: {earn}" if earn else None)
        link.health("last_trade", f"watchlist last trading dates: {trade}" if trade else None)
        if (bool(earn), bool(trade)) != self.old:
            self.old, self.dirty = (bool(earn), bool(trade)), True
        if self.list is None and self.lists:  # first run: the first list
            self.show_list(self.lists[0]["name"])
        if self.dirty:
            self.dirty = False
            self.draw()
        self.after(TICK, self.tick)


PANEL = Watchlist
