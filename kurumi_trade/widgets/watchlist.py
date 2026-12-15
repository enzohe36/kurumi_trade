"""Watchlist widget: one of the account's tastytrade watchlists (the same lists as the
tastytrade app), with quotes; symbols can be added and deleted here.

- Top bar: link-group chip, the list (dropdown of the account's watchlists, plus "new…" to
  create one and "delete <list>…" to delete the shown one, after a yes / no confirmation in
  the top bar), and the symbol box ("symbol" while empty): a picked stock, index (VIX, SPX),
  futures contract or option is added at the end of the list. A futures root (/NNQ, listed
  first in the search) is added as the root, as tastytrade's own lists: the row follows the
  front contract (tastytrade's active month, looked up again every orders.FRONT_TTL s, so a roll
  shows), quoted at that contract and shown as /NNQ with its month in dim (Z6); a click gives
  the contract. A contract picked (/NNQH7) is added as that contract.
- Row per symbol, in the list's own order (never sorted here): symbol, last, % change, date,
  and x, which deletes the symbol from the list. Columns: DEFAULT_CHARS at least, room left
  by the table rules (ui.columns: gaps, price, symbol, others, a char each in turn, up to
  MAX_CHARS / ui.GAP_MAX); x after the last column, a gap apart; what's left over is at the
  right edge. date: a stock's next earnings report date (MM/DD; blank when tastytrade has none, or only the last
  report's, which it keeps until the next is set), highlighted while the regular session now open
  (or else the next one) is the stock's last before its earnings report, the session to act
  in before the release (market.earnings_session: tastytrade's expected report date; AMC on
  D: D's session; BMO on D: the trading day before; an unknown time: either). It shows from
  the close before that session until its close. Dates are fetched every EARNINGS_EVERY s and
  at once for a symbol new to the list; if that fails, the dates dim (the board says why).
  Futures and options: their last trading date instead (fetch_last_trade: a contract's
  last-trade-date, a root's front contract's; an option's stops-trading-at, so AM-settled
  index options show the day before expiration, SPX 12/18 -> 12/17), MM/DD, MM/DD/YYYY when a
  year or more ahead or past; not highlighted; a failed fetch dims them (the board says why).
  The % change is from the previous close (stocks: the regular session's close; futures: the
  settlement), green up, red down. Before / after the regular session last can be an extended-hours trade;
  the change is still measured from the previous close, as brokers do. A missing value (no
  quote, no previous close) shows "-", never 0 or an old number. A halted symbol shows
  "halted" in red in place of the % change.
- Rows act like buttons (hover highlight, as the chart's trade button): clicking one gives its
  symbol to the watchlist's group, if any (session op link_symbol; its trade windows reset),
  and to every ungrouped trade window (none: one opens beside this window). Clicks act on
  release. Dragged (ui.Carry) onto a chart, options or trade window, a row gives it its symbol, and
  its link group follows, as on a click.
- Dragged (past ui.Carry.SLOP px), a row's symbol follows the pointer. Over the list it is
  reordered: the row is highlighted as selected text, a line shows where it will go, the list
  scrolls at the top / bottom edge; onto a chart, options or trade window, it takes the symbol (above). The drop shows the new
  order at once and writes it to the account (as other edits: the list re-read first, the
  symbol put before the one it now precedes, so edits made elsewhere are kept); a failure puts
  the old order back, with the error dropped under the top row.
- Quotes: the REST market-data snapshot (as the portfolio and trade widgets) every QUOTE_EVERY
  s, one request per 100 symbols; the lists every LIST_EVERY s, so edits made in the tastytrade
  app show up. If a fetch fails or nothing new came for STALE_S s, the last values stay and
  the values turn dim (the problem itself is on the controller board).
- Edits go to the account (PUT /watchlists/{name} replaces the whole list): each edit first
  re-reads the list, then changes only its one symbol, so edits made elsewhere since the last
  refresh are kept. An edit that fails shows its error in red at the top right.

Standalone (development): python3 -m kurumi_trade.widgets.watchlist
"""
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
import urllib.parse
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from .. import orders, shared, ui
from ..api import access_token, request
from ..market import FUT_ROOT, Calendar, earnings_session, futures_contracts, load_holidays, symbol_kind
from ..ui import clip
from .base import Link, parse_args, setup_window
from .symbolbox import FULL_SYMBOL_CHARS, SYMBOL_CHARS, SymbolBox, list_px, watch_px

HEAD = ["symbol", "last", "%", "date"]
DEFAULT_CHARS = [7, 8, 7, 5]  # symbol, last, %, date (MM/DD): at least (room left: ui.columns); a new window's (5 cells)
KINDS = ["symbol", "price", "other", "other"]
MAX_CHARS = [ui.column_max(k, m) for k, m in zip(KINDS, [None, None, 8, 10])]  # %: +123.45%; date: MM/DD/YYYY
MIN_CHARS = [4, 4, 4, 5]      # narrower than a new window
RIGHT = {1, 2}
X_CHARS = 1                 # x, a gap after the last column
PAD, GAP, SCROLL_PT = ui.TEXT_INSET - ui.MARGIN, 1, 10.0  # 1 char between columns in a new window (ui.columns)
QUOTE_EVERY, LIST_EVERY = 2.0, 30.0
EARNINGS_EVERY = 1800.0     # earnings dates (market-metrics), and at once for symbols new to the list
_last_trade = {}            # option symbol -> its last trading date (YYYY-MM-DD, ET): never changes, kept
STALE_S = 15
CHUNK = 100                 # symbols per market-data request
NEW = object()              # the dropdown's "new…" choice
DELETE = object()           # the dropdown's "delete <list>…" choice
ET = ZoneInfo("America/New_York")
QUOTE_TYPE = {"Equity": "equity", "Future": "future", "Index": "index", "Cryptocurrency": "cryptocurrency",
              "Equity Option": "equity-option", "Future Option": "future-option"}

DEFAULT_CELLS = (5, 15)  # a new window's size in grid cells (cols, rows): the top row fits in full
link = None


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
    """Display cells (symbol, last, % change) and the change (None if unknown; it colors the %)
    for one entry and its quote (or None)."""
    sym = entry["symbol"]
    if not q:
        return [orders.short_symbol(sym), "-", "-"], None, False
    last, prev = num(q.get("last")), num(q.get("prev-close"))
    chg = last - prev if last is not None and prev is not None else None
    halted = bool(q.get("is-trading-halted"))
    pct = "halted" if halted else "-" if chg is None else f"{chg / prev * 100:+.2f}%"
    return [orders.short_symbol(sym), fmt(last, inst), pct], chg, halted


def fetch_quotes(ents):
    """symbol -> market-data item for the entries, CHUNK symbols per request."""
    out, todo = {}, [e for e in ents if e["instrument-type"] in QUOTE_TYPE]
    for i in range(0, len(todo), CHUNK):
        by = {}
        for e in todo[i:i + CHUNK]:
            by.setdefault(QUOTE_TYPE[e["instrument-type"]], []).append(urllib.parse.quote(e["symbol"], safe="/"))
        qs = "&".join(f"{t}={','.join(s)}" for t, s in by.items())
        path = f"/market-data/by-type?{qs}"  # (the same list in another window: shared)
        got, _ = shared.get(path, QUOTE_EVERY, fetch=lambda: request("GET", path, access_token()))
        for x in got["data"]["items"]:
            out[x["symbol"]] = x
    return out


def list_quotes(ents, insts):
    """A list's quotes: (fronts, quotes). fronts: its futures roots (/NNQ) -> front contract
    (None: none listed), in one request; quotes: symbol -> market-data item, CHUNK symbols per
    request, a root quoted at its front contract. insts (symbol -> Instrument, for tick sizes)
    gets the roots' contracts and, once per symbol, the stocks' and futures' (orders caches them)."""
    roots = [e["symbol"] for e in ents if e["instrument-type"] == "Future" and orders.is_future_root(e["symbol"])]
    got = orders.fronts(roots) if roots else {}
    fronts = {r: got.get(r) for r in roots}
    quotes = fetch_quotes([{"symbol": f.symbol, "instrument-type": "Future"}
                           if (f := fronts.get(e["symbol"])) else e for e in ents
                           if not (e["symbol"] in fronts and fronts[e["symbol"]] is None)])
    for root, f in fronts.items():
        quotes[root] = quotes.get(f.symbol) if f else None
        if f:
            insts[root] = f
    for e in ents:
        if e["symbol"] not in insts and e["instrument-type"] in ("Equity", "Future"):
            try:
                insts[e["symbol"]] = orders.typed(e["instrument-type"], e["symbol"])
            except LookupError:
                insts[e["symbol"]] = None
    return fronts, quotes


def wl_path(name):
    return "/watchlists/" + urllib.parse.quote(name, safe="")


def edit_list(name, change):
    """Re-read watchlist name, apply change(entries) -> entries, write it back. Returns the
    API's reply."""
    tok = access_token()
    wl = request("GET", wl_path(name), tok)["data"]
    body = {"name": wl.get("name", name), "watchlist-entries": change(entries(wl))}
    for k in ("group-name", "order-index"):
        if wl.get(k) is not None:
            body[k] = wl[k]
    return request("PUT", wl_path(name), tok, body=body)["data"]


class Watchlist:
    def __init__(self, root, st):
        self.root, self.font = root, ui.pick_font(12)
        root.configure(bg=ui.BG)
        fnt = tkfont.Font(font=self.font)
        self.cw, self.rh = fnt.measure("0"), fnt.metrics("linespace") + 4
        self.list = st.get("list")
        bar = tk.Frame(root, bg=ui.BG)
        bar.pack(fill="x", padx=ui.MARGIN, pady=(ui.MARGIN, 0))
        self.bar = bar
        self.gbtn = ui.GroupButton(bar, st.get("group"), self.set_group, self.font)
        self.gbtn.pack(side="left", padx=(0, ui.CHIP_SPACE))
        self.dd = ui.Dropdown(bar, self.font, [], self.list, self.pick_list, hint="watchlist")
        self.dd.pack_propagate(False)  # as wide as a symbol box (set below, once it is measured)
        self.dd.pack(side="left", padx=(0, ui.BOX_SPACE), fill="y")
        self.name_var = tk.StringVar()
        self.name_box = ui.entry(bar, self.font, SYMBOL_CHARS, self.name_var)  # "new…": the new list's name
        self.name_box.set_hint("name")
        self.name_box.bind("<Return>", lambda e: self.create_list())
        self.name_box.bind("<Escape>", lambda e: self.end_new())
        short = list_px(root, self.font)  # every list box's
        self.box = SymbolBox(bar, self.font, "", self.add, lambda: self.cv.focus_set(), width=FULL_SYMBOL_CHARS,
                             px=watch_px(root, self.font))  # what the top row leaves next to the list box
        self.name_box.set_px(short)
        self.box.pack(side="left", ipady=3)
        # the symbol box widens with the window, into what the chip and the list box leave
        bar.bind("<Configure>", lambda e: self.box.grow(
            e.width - self.gbtn.winfo_reqwidth() - ui.CHIP_SPACE - short - ui.BOX_SPACE), add="+")
        # deleting a list: "delete <list>?" yes / no (as wide as the controller's lock / refresh),
        # in place of the list box and the symbol box
        self.confirm = tk.Frame(bar, bg=ui.BG)
        self.confirm_l = tk.Label(self.confirm, text="", font=self.font, bg=ui.BG, fg=ui.DN, padx=0)
        self.confirm.pack_propagate(False)  # height set when shown; width from the bar
        self.confirm_l.pack(side="left")  # text left, buttons right
        ui.ButtonRow(self.confirm, self.font, [[("yes", self.delete_list, None), ("no", self.end_confirm, None)]]).pack(side="right")
        self.dd.configure(width=short)
        self.stale = False  # the data is old: its values dim (the controller board says why)
        tk.Frame(root, bg=ui.GRID, height=1).pack(fill="x", padx=ui.MARGIN, pady=(4, 0))
        root.minsize(ui.min_width(root, DEFAULT_CELLS[0]), ui.min_height(root))  # never narrower than a new window
        # optimal: every column in full, and the top row (it fills a new window)
        ui.cap_content(root, max(self.width_for(MAX_CHARS, ui.GAP_MAX) + 2 * ui.MARGIN, ui.cells_size(root, *DEFAULT_CELLS)[0]))
        self.cv = tk.Canvas(root, bg=ui.BG, highlightthickness=0, width=self.width_for(DEFAULT_CHARS), height=240)
        self.cv.pack(fill="both", expand=True, padx=ui.MARGIN, pady=(4, ui.MARGIN))
        self.cv.bind("<Configure>", lambda e: self.draw())
        self.cv.bind("<MouseWheel>", self.on_scroll)
        self.cv.bind("<ButtonRelease-1>", self.on_release)
        # a row dragged: over the list, to a new place; onto a chart / options / trade window, to it
        self.carry = ui.Carry(self.cv, self.font, self.drop, on_move=self.drag_move, on_inside=self.drag_drop)
        self.press = None     # an x pressed: {"delete": sym}
        self.dragging = None  # the symbol of the row pressed / carried
        self.drag = None      # {"sym", "gap", "y"} while that row is over the list
        self.moved = None  # a reorder written / being written: {"list", "order", "done"} (shown until
                           # a lists fetch that started after it is done)
        self.removed = {}  # (list, symbol) deleted here -> time the account took it (None: still
                           # being written); hidden until a lists fetch that started after that
        self.top = 0
        self.pos = 0.0  # where the fingers scrolled to (ui.scroll_rows); top: drawn at
        self.hover = None
        # filled by the threads, read by the Tk thread
        self.lists = None          # [watchlist] from the API, or None before the first load
        self.quotes, self.insts = {}, {}
        self.fronts = {}  # futures roots in the list (/NNQ) -> front contract (orders.front), None if none
        self.ok_at, self.failed, self.err = None, False, None
        self.cal = None             # the equity calendar (holidays), for the earnings mark
        self.earnings = {}          # stock symbol -> (expected report date, "BMO" / "AMC" / None)
        self.earn_err = None        # the last earnings fetch failed: the marks dim
        self.last_trade = {}        # futures / option symbol -> last trading date (YYYY-MM-DD, ET)
        self.trade_err = None       # the last last-trading-date fetch failed: those dates dim
        self.busy = set()          # symbols being added / deleted
        self.gone = set()          # lists being deleted: hidden until the account has dropped them
        self.wake = threading.Event()
        self.reload = None         # the lists changed then (an edit here or in another window):
                                   # re-read now, an answer from after it
        self.dirty = True
        self.msgs = []             # errors from edit threads, shown by tick()
        threading.Thread(target=self.fetch_loop, daemon=True).start()
        root.after(100, self.tick)

    def width_for(self, cols, gap=GAP):
        return 2 * PAD + (sum(cols) + gap * len(cols) + X_CHARS) * self.cw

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
    def fetch_loop(self):
        last_lists, last_earn = 0.0, 0.0
        while True:
            try:
                if self.lists is None or self.reload or time.monotonic() - last_lists >= LIST_EVERY:
                    since, self.reload = self.reload, None
                    got, t0 = shared.get("/watchlists", LIST_EVERY, since,  # (shared with mini charts)
                                         fetch=lambda: request("GET", "/watchlists", access_token()))
                    items = got["data"]["items"]
                    m = self.moved
                    if m and m["done"] and t0 > m["done"]:  # this fetch has the reorder: no override
                        self.moved = None
                    for k, done in list(self.removed.items()):  # this fetch has the delete
                        if done and t0 > done:
                            self.removed.pop(k, None)
                    # a list deleted here may still come back from a fetch that started before
                    self.gone &= {w["name"] for w in items}
                    self.lists = [w for w in items if w["name"] not in self.gone]
                    last_lists = time.monotonic()
                ents = self.current()
                self.fronts, self.quotes = list_quotes(ents, self.insts)
                self.ok_at, self.failed = time.time(), False
                self.dirty = True  # the rows are complete: draw them before fetching earnings
                stocks = {e["symbol"] for e in ents if e["instrument-type"] == "Equity"}
                since = time.monotonic() - last_earn  # (after a failure, new symbols retry once a minute)
                if stocks and (since >= EARNINGS_EVERY or stocks - set(self.earnings)
                               and (self.earn_err is None or since >= 60)):
                    try:
                        self.fetch_earnings(stocks)
                        self.earn_err = None
                    except Exception as e:  # keep the last dates; the marks dim, the board says why
                        self.earn_err = getattr(e, "reasons", None) and e.reasons() or f"{type(e).__name__}: {e}"
                    last_earn = time.monotonic()
                try:
                    self.fetch_last_trade(ents)
                    self.trade_err = None
                except Exception as e:  # keep the last dates; they dim, the board says why
                    self.trade_err = getattr(e, "reasons", None) and e.reasons() or f"{type(e).__name__}: {e}"
            except Exception as e:  # network / API: keep the last values, show the failure
                self.failed = True
                self.err = getattr(e, "reasons", None) and e.reasons() or f"{type(e).__name__}: {e}"
            self.dirty = True
            self.wake.wait(QUOTE_EVERY)
            self.wake.clear()

    def fetch_earnings(self, stocks):
        """Expected earnings report dates of the list's stocks (tastytrade market-metrics)."""
        if self.cal is None:
            self.cal = Calendar("equity", load_holidays(access_token()))
        got, syms = {}, sorted(stocks)
        for i in range(0, len(syms), CHUNK):
            q = urllib.parse.quote(",".join(syms[i:i + CHUNK]), safe=",/")
            for it in request("GET", f"/market-metrics?symbols={q}", access_token())["data"]["items"]:
                er = it.get("earnings") or {}
                got[it["symbol"]] = (er.get("expected-report-date"), er.get("time-of-day")) if er.get("visible") else (None, None)
        self.earnings = {**{s: (None, None) for s in syms}, **got}

    def fetch_last_trade(self, ents):
        """Last trading dates of the list's futures and options. Futures (a root: its front
        contract): the contract's last-trade-date, from the product listings (market.futures_contracts,
        one request for every product, cached). Options: stops-trading-at (ET date; AM-settled
        index options stop the day before expiration: SPX 12/18 on 12/17), one request per
        option, once (kept for the process: it never changes), after the rows are drawn. A
        failed one is tried again at the next fetch."""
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
            if sym not in _last_trade:
                path = "/instruments/" + ("equity-options/" if kind == "Equity Option" else "future-options/")
                try:
                    d = request("GET", path + urllib.parse.quote(sym, safe=""), access_token())["data"]
                    t = d.get("stops-trading-at") or d.get("expires-at")
                    _last_trade[sym] = (datetime.fromisoformat(t.replace("Z", "+00:00")).astimezone(ET).date().isoformat()
                                        if t else d.get("expiration-date"))
                except Exception as x:  # (the others still go; this one again next time)
                    err = x
                    continue
            out[sym] = _last_trade[sym]
        self.last_trade = out
        if err:
            raise err

    def date_text(self, sym, kind):
        """The date column: a stock's next earnings report (earnings_date); a futures contract's
        or option's last trading date, MM/DD, MM/DD/YYYY when a year or more ahead (or past:
        an expired option kept in the list), "" when unknown."""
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
        """True if the regular session now open (or else the next) is sym's last before its
        earnings report."""
        d, tod = self.earnings.get(sym, (None, None))
        return bool(d and self.cal and earnings_session(d, tod, self.cal, time.time() * 1000))

    def run_edit(self, label, work):
        """work() (writes to the account) in a thread, then the lists are re-read; errors flash."""
        def go():
            try:
                work()
                self.reload = time.time()
                link.send({"op": "watchlists"})  # the other watchlist / mini charts windows re-read
            except Exception as e:
                self.msgs.append(f"{label}: " + (getattr(e, "reasons", None) and e.reasons() or str(e)))
            self.busy.discard(label)
            self.wake.set()
            self.dirty = True
        self.busy.add(label)
        self.dirty = True
        threading.Thread(target=go, daemon=True).start()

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
        """sym off the shown list: gone from the rows at once; written to the account (re-read
        first); a failure brings the row back (and the error shows)."""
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
        """Move sym to gap (0: first ... n: last, in the shown order): shown at once, written
        to the account (re-read first: sym goes before the symbol it now precedes here, so
        edits made elsewhere are kept). A failure puts the old order back."""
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

    # ---- press: click, or drag (over the list: reorder; onto a chart: the chart takes it) ----
    def press_row(self, e, sym, carried):
        """A press on a row: released in place, a click; moved past ui.Carry.SLOP px, the row's
        symbol (carried) follows the pointer: over the list a line shows where the row would go
        and the drop moves it there; onto a chart, options or trade window, it takes the symbol."""
        self.carry.start(e, carried, lambda: self.select(sym))
        self.dragging = sym

    def drag_move(self, e, inside):
        """While a row is carried: over the list, where it would go (the list scrolls at the
        top / bottom edge); elsewhere, no line."""
        sym = self.dragging
        order = [x["symbol"] for x in self.current()]
        if not inside or sym not in order or any(b.startswith("move ") for b in self.busy):
            if self.drag:
                self.drag = None
                self.draw()
            return
        y = e.y_root - self.cv.winfo_rooty()
        new = self.drag is None
        if new:
            self.drag = {"sym": sym, "gap": order.index(sym), "y": y}
            self.hover = None
        self.drag["y"] = y
        gap = self.gap_at(y)
        if new or gap != self.drag["gap"]:
            self.drag["gap"] = gap
            self.draw()
        if new:
            self.autoscroll()

    def drag_drop(self, e):
        """Released over the list: the row moves to where the line shows."""
        d, self.drag, self.dragging = self.drag, None, None
        if d:
            self.move(d["sym"], d["gap"])
        self.draw()

    def gap_at(self, y):
        n = len(self.current())
        return max(0, min(n, round((y + self.top) / self.rh - 1)))  # (row 0: the header)

    def autoscroll(self):
        """While dragging with the pointer at the top / bottom edge, the list scrolls."""
        d = self.drag
        if not d:
            return
        h = self.cv.winfo_height()
        step = -self.rh if d["y"] < self.rh else self.rh if d["y"] > h - self.rh / 2 else 0
        if step:
            self.pos += step
            self.draw()
            d["gap"] = self.gap_at(d["y"])
            self.draw()
        self.cv.after(120, self.autoscroll)

    def on_release(self, e):
        p, self.press = self.press, None
        if p and p.get("delete"):  # an x, released
            self.delete(p["delete"])

    def pick_list(self, v):
        if v is DELETE:
            self.dd.set(self.list)
            self.ask_delete()
            return
        if v is NEW:
            self.dd.set(self.list)
            self.dd.pack_forget()
            self.name_var.set("")
            self.name_box.pack(side="left", padx=(0, ui.BOX_SPACE), ipady=3, before=self.box.entry.box)
            self.name_box.focus_set()
            return
        self.show_list(v)

    def ask_delete(self):
        """"delete <list>?" yes / no in place of the list box and the symbol box."""
        if not self.list:
            return
        self.confirm_l.configure(text=f"delete {self.list}?")
        # as tall as the boxes it stands in for, so the row keeps its height
        self.confirm.configure(height=self.bar.winfo_reqheight())
        self.dd.pack_forget()
        self.box.entry.box.pack_forget()
        self.confirm.pack(side="left", fill="both", expand=True)

    def end_confirm(self):
        self.confirm.pack_forget()
        self.dd.pack(side="left", padx=(0, ui.BOX_SPACE), fill="y")
        self.box.pack(side="left", ipady=3)

    def delete_list(self):
        """Confirmed: delete the shown list from the account; the next list shows."""
        name = self.list
        self.end_confirm()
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
        self.list, self.top, self.pos, self.quotes = name, 0, 0.0, {}
        self.dd.set(name)
        link.report(list=name)
        self.wake.set()
        self.dirty = True

    def end_new(self):
        self.name_box.box.pack_forget()
        self.dd.pack(side="left", padx=(0, ui.BOX_SPACE), fill="y", before=self.box.entry.box)
        self.cv.focus_set()

    def create_list(self):
        name = self.name_var.get().strip()
        self.end_new()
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
        names = [x["name"] for x in self.lists or []]
        self.dd.choices = ([(n, n) for n in names] + [(NEW, "new…")]
                           + ([(DELETE, f"delete {self.list}…")] if self.list in names else []))
        self.dd.set(self.list)
        if self.lists is None:
            return
        if self.list not in names:
            msg = "no watchlists: make one with new…" if not names else "pick a list"
            if self.list and any(b.startswith("new list") for b in self.busy):
                msg = "creating…"
            cv.create_text(PAD, self.rh / 2, text=msg, anchor="w", font=self.font, fill=ui.DIM)
            return
        ents = self.current()
        if not ents:
            cv.create_text(PAD, self.rh / 2, text="no symbols", anchor="w", font=self.font, fill=ui.DIM)
            return
        avail = (w - 2 * PAD) // self.cw - X_CHARS  # the columns and their gaps (the one before the x too)
        widths, gap = ui.columns(DEFAULT_CHARS, KINDS, MAX_CHARS, avail, len(HEAD), MIN_CHARS)
        lines = [(HEAD, None, False, None, None)]
        for e in ents:
            cells, chg, halted = row(e, self.quotes.get(e["symbol"]), self.insts.get(e["symbol"]))
            lines.append((cells + [""], chg, halted, e["symbol"], e["instrument-type"]))  # (date: drawn below)
        self.pos, self.top = ui.scroll_rows(self.pos, self.rh, len(lines) * self.rh, h, self.top)
        for k, (cells, chg, halted, sym, kind) in enumerate(lines):
            y = k * self.rh - self.top
            if y + self.rh < 0 or y > h:
                continue
            x, ym, tag = PAD, y + self.rh / 2, f"row{k}"
            if k:
                rect = cv.create_rectangle(0, y, w, y + self.rh, fill=ui.BG, outline="", tags=tag)
            for i, (text, n) in enumerate(zip(cells, widths)):
                fg = ui.DIM if not k else ui.FG
                if k and i == 2 and (chg or halted):  # %: green up, red down; "halted" in red
                    fg = ui.DN if halted or chg < 0 else ui.UP
                if k and i and self.stale:  # old values: dim, not current-looking
                    fg = ui.DIM
                right = i in RIGHT
                if k and i == 3:  # date: a stock's next report (highlighted in the session to act in
                    ed = self.date_text(sym, kind)  # before it); futures / options: the last trading date
                    if ed:
                        stock = kind not in ("Future", "Equity Option", "Future Option")
                        mark = stock and self.earnings_mark(sym)
                        err = self.earn_err if stock else self.trade_err
                        ed = clip(ed, n)
                        if mark:
                            cv.create_rectangle(x, y + 1, x + len(ed) * self.cw, y + self.rh - 1, outline="",
                                                fill=ui.SEL_BG, tags=tag)
                        cv.create_text(x, ym, text=ed, anchor="w", font=self.font, tags=tag,
                                       fill=ui.DIM if err else ui.HI if mark else ui.FG)
                    x += (n + gap) * self.cw
                    continue
                f = self.fronts.get(sym) if k and i == 0 else None
                if f and f.symbol.startswith(text) and len(f.symbol) <= n:  # a root: /NNQ, then Z6 dim
                    cv.create_text(x, ym, text=text, anchor="w", font=self.font, fill=fg, tags=tag)
                    cv.create_text(x + len(text) * self.cw, ym, text=f.symbol[len(text):], anchor="w",
                                   font=self.font, fill=ui.DIM, tags=tag)
                else:
                    cv.create_text(x + n * self.cw if right else x, ym, text=clip(text, n),
                                   anchor="e" if right else "w", font=self.font, fill=fg, tags=tag)
                x += (n + gap) * self.cw
            if not k:
                continue
            f = self.fronts.get(sym)
            ui.clickable_row(cv, tag, rect, sym, self, None)
            cv.tag_bind(tag, "<Button-1>", lambda e, s_=sym, c=f.symbol if f else sym: self.press_row(e, s_, c))
            if f"delete {sym}" not in self.busy:  # x: deletes the symbol from the list (on release)
                xt = f"x{k}"
                cv.create_text(x + self.cw, ym, text="x", anchor="e", font=self.font, fill=ui.DN, tags=xt)  # after the last column, a gap apart (any rest: right of it)
                cv.tag_bind(xt, "<Enter>", lambda e, t=xt: cv.itemconfigure(t, fill=ui.HI))
                cv.tag_bind(xt, "<Leave>", lambda e, t=xt: cv.itemconfigure(t, fill=ui.DN))
                cv.tag_bind(xt, "<Button-1>", lambda e, s_=sym: setattr(self, "press", {"delete": s_}))
            if self.drag and self.drag["sym"] == sym:  # the held row: highlighted as selected text
                cv.itemconfigure(rect, fill=ui.SEL_BG)
                for i in cv.find_withtag(tag):
                    if i != rect and cv.itemcget(i, "fill") == ui.FG:
                        cv.itemconfigure(i, fill=ui.HI)
        if self.drag:  # where it will go: a line between the rows
            ly = (self.drag["gap"] + 1) * self.rh - self.top
            cv.create_line(0, ly, w, ly, fill=ui.HI, width=2)

    def select(self, sym):
        """A row click: the watchlist's link group takes the symbol, and every ungrouped trade
        window (none: one opens beside this window)."""
        def done(r):
            if not r.get("ok"):
                self.flash(r.get("error", "failed"))
        f = self.fronts.get(sym)
        link.request({"op": "link_symbol", "symbol": f.symbol if f else sym,  # a futures root: its contract
                      "trade": True, "free": True}, done)

    def drop(self, symbol, pid):
        """A row dropped on a window (process pid): a chart, options or trade window there takes
        the symbol, and its link group (session op drop)."""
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
            if op == "set" and "group" in m:  # (a symbol from the group: nothing to show)
                self.set_group(m["group"])
            if op == "watchlists":  # edited in another window: re-read now
                self.reload = time.time()
                self.wake.set()
        while self.msgs:
            self.flash(self.msgs.pop(0))
        if not self.ok_at:
            link.health("quotes", f"watchlist: {self.err}" if self.failed else None)
        else:
            stale = self.failed or time.time() - self.ok_at > STALE_S
            link.health("quotes", f"watchlist: {self.err if self.failed else 'no update'}" if stale else None)
            if stale != self.stale:
                self.stale, self.dirty = stale, True
        link.health("earnings", f"watchlist earnings dates: {self.earn_err}" if self.earn_err else None)
        link.health("last_trade", f"watchlist last trading dates: {self.trade_err}" if self.trade_err else None)
        if self.list is None and self.lists:  # first run: the first list
            self.show_list(self.lists[0]["name"])
        if self.dirty:
            self.dirty = False
            self.draw()
        self.root.after(200, self.tick)


def main():
    global link
    wid, a = parse_args(lambda p: None)
    st = a.state if wid is not None else {}
    link = Link(wid)
    root = tk.Tk()
    root.title("watchlist")
    setup_window(root, link, st.get("geometry"), cells=DEFAULT_CELLS)
    w = Watchlist(root, st)
    link.report(group=w.gbtn.group)
    root.protocol("WM_DELETE_WINDOW", root.destroy)
    root.mainloop()


if __name__ == "__main__":
    main()
