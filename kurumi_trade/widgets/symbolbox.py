"""Symbol box shared by widgets: an entry with tastytrade symbol-search suggestions.

Type a symbol or name: suggestions drop down; Enter / click picks. While the box has no cursor,
a symbol longer than the box shows cut with "…" (put()); clicking in shows it in full again. Exact symbols work too
(spy, /nnq, /NNQZ6, .spy261218c730, btc/usd). An exact stock / index the search leaves out is
added first (cl: Colgate, above /CL), so Enter opens it. on_pick(text) gets the pick; the widget resolves
it, then calls show(symbol) once it is showing it, or failed(reason) if it can't: the box
flashes red and the reason drops down under it in red (ui.drop_note), until the next click or key.
A search request that fails says so under the box and on the controller board ("symbol search")
until a search works again: it is the search being down, not the input.
"""
import threading
import time
import tkinter as tk
import tkinter.font as tkfont

from .. import market, ui
from ..ui import clip
from ..api import ApiError, access_token, request
from .base import Link


FULL_SYMBOL_CHARS = 24  # the long box: the longest symbols, futures options ("./ESZ6 EW2Z6
                        # 261211C6040"), in full (trade's value boxes)
SEARCH_WAIT = 10.0      # s a symbol search may take before the box says it failed
SYMBOL_CHARS = 17       # a box's width in chars before its pixels are set
BOX_GAP = (2, 1)        # chars between a box and the outline of the button next to it: wanted, cramped (ui.ButtonRow.box_gap)
_widths = {}

# Box widths, each measured once per font. Each is what a widget's new (default-size) top row
# leaves for it, so every top row fits at its default width:
#   default_px  every symbol search box but the chart's: BOX_CHARS (BOX_SYMBOL and a char)
#   list_px     the watchlist's list box and the controller's "widget" box
#   symbol_px   the chart's symbol box
#   long_px     trade's value boxes (FULL_SYMBOL_CHARS)
# A longer text shows cut with "…" (in full while typing and in the lists).


def _measure(root, font, key, fn):
    if (key, font) not in _widths:
        tmp = tk.Frame(root)
        _widths[(key, font)] = fn(tmp, tkfont.Font(font=font).measure("0"))
        tmp.destroy()
    return _widths[(key, font)]


def _req(*ws):
    """Total requested width of widgets packed in a scratch frame."""
    for w in ws:
        w.pack()
    ws[0].update_idletasks()
    return sum(w.winfo_reqwidth() for w in ws)


def _chip(tmp, font):
    return _req(ui.GroupButton(tmp, None, lambda g: None, font)) + ui.CHIP_SPACE


def _row(root, cells):
    """A top row's width in a window `cells` grid cells wide."""
    return ui.cells_size(root, cells, 1)[0] - 2 * ui.MARGIN


def long_px(root, font):
    """FULL_SYMBOL_CHARS: trade's value boxes."""
    return _measure(root, font, "long", lambda tmp, cw: _req(ui.entry(tmp, font, FULL_SYMBOL_CHARS).box))


BOX_SYMBOL = ".GOOGL261209C282.5"  # the symbol a symbol search box shows in full: an equity option
BOX_CHARS = len(BOX_SYMBOL) + 1     # the box: BOX_SYMBOL and a char more


def default_px(root, font):
    """Every symbol search box but the chart's: BOX_CHARS (BOX_SYMBOL in full and a char more)."""
    return _measure(root, font, "default", lambda tmp, cw: _req(ui.entry(tmp, font, BOX_CHARS).box))


LIST_CELLS = 6  # list_px: measured on a top row this many grid cells wide


def list_px(root, font):
    """The list boxes (watchlist, mini charts, the controller's widget box): a LIST_CELLS top
    row less its chip, BOX_SPACE and a default_px symbol box."""
    return _measure(root, font, "list", lambda tmp, cw: (
        _row(root, LIST_CELLS) - _chip(tmp, font) - ui.BOX_SPACE - default_px(root, font)))


def watch_px(root, font):
    """The watchlist's symbol box: what its new (DEFAULT_CELLS) top row leaves next to its chip,
    BOX_SPACE and its list box (list_px)."""
    from .watchlist import DEFAULT_CELLS
    return _measure(root, font, "watch", lambda tmp, cw: (
        _row(root, DEFAULT_CELLS[0]) - _chip(tmp, font) - ui.BOX_SPACE - list_px(root, font)))


def symbol_px(root, font):
    """The chart's new (START_CELLS) toolbar less its chip, the cramped BOX_GAP and its buttons,
    cramped (as Chart.fit_bar)."""
    from .chart import BAR_MIN, PERIODS, START_CELLS

    def fn(tmp, cw):
        row = ui.ButtonRow(tmp, font, [[(p, None, None) for p in PERIODS], [("trade", None, BAR_MIN)],
                                       [("-", None, None), ("+", None, None)]])
        cramped = row.layout(row.SPACE[1] * cw, [len(b.label) for b in row.all()])[0]
        return _row(root, START_CELLS[0]) - _chip(tmp, font) - BOX_GAP[1] * cw - cramped
    return _measure(root, font, "symbol", fn)


def exact_first(q, items):
    """Search results with the exact stock / index of the typed text first: tastytrade's search
    can leave it out (CL: /CL crude oil, no Colgate), and Enter opens an exact match."""
    Q = q.strip().upper()
    if not Q.isalnum() or any(it["symbol"].upper() == Q for it in items):
        return items
    try:
        d = request("GET", f"/instruments/equities/{Q}", access_token())["data"]
    except ApiError:
        return items
    if not d.get("active", True):
        return items
    return [{"symbol": d.get("symbol") or Q, "description": d.get("description"),
             "instrument-type": "Index" if d.get("is-index") else "Equity", "etf": d.get("is-etf")}] + items


def date_text(iso):
    """A date with its year, as the project writes one: MM/DD/YYYY ("2026-12-18" -> "12/18/2026")."""
    s = str(iso or "")
    return f"{s[5:7]}/{s[8:10]}/{s[:4]}" if len(s) >= 10 else s


def _root_of(sym):
    """A futures symbol's root: /ESZ6 -> /ES, /ES -> /ES."""
    s = str(sym).upper()
    m = market.FUT_ROOT.match(s)
    return f"/{m.group(1)}" if m else s if s.startswith("/") else None


def futures_listed(q, items, access=None):
    """Search results with a futures product the typed text names (/ES, /ESZ: it starts with
    "/" and the product code) as its generic root first, then its listed contracts by
    expiration (the nearest first; those matching the typed text), in place of tastytrade's
    contracts, which come alphabetically, expired-looking years first (/ESH0 is 2030, closing
    only), so the months traded now fell outside the list. A root picks the front contract
    (trade, chart) or the root itself (watchlist); a contract that contract."""
    Q = q.strip().upper()
    if not Q.startswith("/") or Q.startswith("./"):
        return items
    roots = []
    for it in items:
        if it.get("instrument-type") == "Future":
            r = _root_of(it["symbol"])
            if r and Q.startswith(r) and r not in roots:
                roots.append(r)
    if not roots:
        return items
    root = max(roots, key=len)  # (/MES over /M...)
    try:
        listed = market.futures_contracts([root[1:]], access or access_token())[root[1:]]
    except (ApiError, OSError, KeyError):
        return items
    if not listed:
        return items
    head = next((it for it in items if it["symbol"].upper() == root),
                {"symbol": root, "description": None, "instrument-type": "Future"})
    contracts = [{"symbol": f["symbol"], "description": date_text(f.get("expiration-date"))
                  + (" closing only" if f.get("is-closing-only") else ""), "instrument-type": "Future"}
                 for f in sorted(listed, key=lambda f: f.get("expiration-date", ""))
                 if f["symbol"].upper().startswith(Q)]
    rest = [it for it in items if not (it.get("instrument-type") == "Future"
                                       and _root_of(it["symbol"]) == root)]
    return [head] + contracts + rest


class SymbolBox:
    """A symbol search box. Boxes narrower than default_px (the chart's, the watchlist's) widen
    with the window (grow), up to default_px: the longest symbol (BOX_SYMBOL) and a char."""

    def __init__(self, parent, font, symbol, on_pick, blur, width=SYMBOL_CHARS, hint="symbol", px=None,
                 clearable=False):
        """blur(): moves keyboard focus out of the box (e.g. to the widget's canvas). hint: a dim
        placeholder while the box is empty and not focused. clearable: an emptied box confirmed
        (Enter, or a click outside it) picks "" (the orders filter: all symbols; trade's if box:
        no condition)."""
        self.clearable = clearable
        self.root = parent.winfo_toplevel()
        self.font, self.symbol, self.on_pick, self.blur = font, symbol or "", on_pick, blur
        self.var = tk.StringVar(value=self.symbol)
        self.entry = e = ui.entry(parent, font, width, self.var)
        self.px = self.base_px = px  # its least width (a new window's); grow() widens it
        if px:  # an exact width (symbol_px)
            e.set_px(px)
        e.bind("<FocusIn>", lambda ev: e.after_idle(e.select_range, 0, "end"), add="+")
        e.bind("<KeyRelease>", self.on_type)
        e.bind("<Return>", lambda ev: self.pick())
        e.bind("<Escape>", lambda ev: (self.put(self.symbol), self.blur()))
        e.bind("<Down>", lambda ev: self.popup and self.popup.move(1))
        e.bind("<Up>", lambda ev: self.popup and self.popup.move(-1))
        e.bind("<FocusOut>", lambda ev: self.root.after(200, self.on_leave), add="+")
        e.bind("<FocusIn>", lambda ev: self.var.get() != self.full and self.var.set(self.full), add="+")
        if hint:
            e.set_hint(hint)
        self.popup = None  # the suggestions (ui.drop_list), while open
        self.results = []
        self.seq, self.job, self.new = 0, None, None
        self.picked = None  # shown in the box until the widget calls show() / failed()
        self.full = ""      # the box's whole text (the box may show it cut: put())
        self.put(self.symbol)


    def grow(self, room):
        """Widen (or narrow back) to room px, between its least width and default_px; only
        when that changes (set_px re-measures the box)."""
        if not self.base_px:
            return
        px = max(self.base_px, min(int(room), default_px(self.root, self.font)))
        if px != self.px:
            self.px = px
            self.entry.set_px(px)
    def pack(self, **kw):
        self.entry.pack(**kw)

    def put(self, text):
        """Set the box's text: in full while the box has the cursor; otherwise cut to the box's
        width with "…" (the full text comes back when it is clicked)."""
        self.full = text
        n = int(self.entry.cget("width"))
        if self.entry.winfo_width() > 1:  # shown: as many chars as fit (a box filling its cell has width 1)
            n = max(n, self.entry.winfo_width() // tkfont.Font(font=self.font).measure("0"))
        self.var.set(text if self.root.focus_get() is self.entry else ui.clip(text, n))

    # ---- widget side ----
    def show(self, symbol):
        """The widget now shows symbol. A different one (also from elsewhere: a link group, a
        row clicked in another window) closes a failure note: it was about the pick it replaced."""
        if (symbol or "") != self.symbol:
            ui.close_note(self.root.winfo_toplevel())
        self.symbol, self.picked = symbol or "", None
        if self.root.focus_get() is not self.entry:
            self.put(self.symbol)

    def pending(self, text):
        """A pick from elsewhere (link group, control) is being resolved."""
        self.picked = text.upper()

    def failed(self, reason=None):
        """The pick couldn't be opened: flash it in red, then restore; the reason (default "not
        found") drops down under the box until the next click or key."""
        raw = (self.picked or self.var.get()).strip()
        self.picked = None
        self.close()
        text = reason or "not found"
        named = raw and raw.upper() in text.upper()  # the reason names it already (VIX: ...)
        ui.drop_note(self.entry.box, self.font, text if named or not raw else f"{raw}: {text}")
        self.entry.configure(fg=ui.DN)
        self.root.after(1500, lambda: (self.entry.configure(fg=ui.HI),
                                       self.root.focus_get() is self.entry or self.put(self.symbol)))

    # ---- typing + suggestions ----
    def on_type(self, e):
        if e.keysym in ("Return", "Escape", "Up", "Down", "Tab"):
            return
        if self.job:
            self.root.after_cancel(self.job)
        q = self.var.get().strip()
        if not q or q.startswith(".") or ":" in q:  # options / full feed symbols aren't searchable
            self.show_results([])
            return
        self.job = self.root.after(200, self.search, q)  # wait for a pause in typing

    def search(self, q):
        self.seq += 1
        seq = self.seq

        def work():  # network off the Tk thread; _check() shows the result
            try:
                items = exact_first(q, request("GET", f"/symbols/search/{q.replace('/', '%2F')}",
                                                access_token())["data"]["items"])
                items = futures_listed(q, items)
            except ApiError as e:
                items = e.reasons() if hasattr(e, "reasons") else str(e)
            except Exception as e:  # any failure says so (a dead thread left the box waiting, silent)
                items = f"{type(e).__name__}: {e}"
            if seq == self.seq:  # (a search given up on, or replaced: dropped)
                self.new = (seq, items)  # items: a list, or why the search failed (text)
        threading.Thread(target=work, daemon=True).start()
        self.root.after(50, self._check, seq, time.monotonic() + SEARCH_WAIT)

    def _check(self, seq, until):
        if seq != self.seq:
            return
        if self.new is None and time.monotonic() < until:
            self.root.after(50, self._check, seq, until)
            return
        if self.new is None:  # no answer in SEARCH_WAIT: say so; a late one is dropped
            self.seq += 1
            got, items = self.seq, f"no answer in {SEARCH_WAIT:g} s"
        else:
            (got, items), self.new = self.new, None
        if Link.current:  # the search service being down is a problem until a search works
            Link.current.health("search", f"symbol search: {items}" if isinstance(items, str) else None)
        if got == self.seq and self.root.focus_get() is self.entry:
            self.show_results(items)

    def show_results(self, items):
        """The suggestions under the box. The list always fits inside the window (Tk on macOS
        doesn't draw a placed child that sticks out): descriptions are cut to the window's
        width, and a short window shows fewer rows at a time (the trackpad scrolls them)."""
        if isinstance(items, str):  # the search failed: say why, nothing to pick
            if self.popup:
                self.popup.destroy()
                self.popup = None
            self.results = []
            ui.drop_note(self.entry.box, self.font, f"search failed: {items}")
            return
        self.results = items[:10]
        if self.popup:
            self.popup.destroy()
            self.popup = None
        if not self.results:
            return
        kinds = {"Index": "index", "Future": "future", "Cryptocurrency": "crypto"}
        cw = tkfont.Font(font=self.font).measure("0")

        def lines(chars):
            desc = max(0, min(45, chars - 9 - 6))
            return [clip(f"{it['symbol']:<9}{clip(it.get('description') or '', desc - 1):<{desc}}"
                         f"{'etf' if it.get('etf') else kinds.get(it.get('instrument-type'), ''):<6}", chars)
                    for it in self.results]
        self.popup = ui.drop_list(self.entry.box, self.font, lines(60), lambda k: self.pick(),
                                  on_outside=self.dismiss)
        over = self.popup.winfo_reqwidth() - self.root.winfo_width()
        if over > 0:  # narrower than the full list: cut by what sticks out (rows' padding measured)
            self.popup.destroy()
            self.popup = ui.drop_list(self.entry.box, self.font, lines(max(1, 60 - -(-over // cw))),
                                      lambda k: self.pick(), on_outside=self.dismiss)

    def choice(self):
        """What Enter opens: a row picked with arrows/mouse; else an exact match of the typed
        text; else the typed text if it is a specific feed/contract symbol; else the top row."""
        typed = self.var.get().strip()
        if self.results and self.popup and self.popup.navigated:
            return self.results[self.popup.sel]["symbol"]
        if any(it["symbol"].upper() == typed.upper() for it in self.results):
            return typed
        if not self.results or typed[:1] in "/." or ":" in typed:
            return typed
        return self.results[0]["symbol"]

    def pick(self):
        sym = self.choice()
        self.close()
        if sym:
            self.picked = sym.upper()
            self.put(self.picked)
            self.on_pick(sym)
        elif self.clearable:
            self.picked = None
            self.put("")
            self.on_pick("")
        self.blur()  # leave the box
        return "break"

    def emptied(self):
        """A clearable box left empty with a symbol in it: confirmed, that clears it."""
        return self.clearable and self.symbol and not self.picked and not self.var.get().strip()

    def dismiss(self):
        """A click outside the suggestions: close them, pick nothing, leave the box (it shows
        the current symbol again, as Escape; an emptied clearable box: cleared)."""
        self.close()
        if self.emptied():
            self.on_pick("")
        elif not self.picked:
            self.put(self.symbol)
        self.blur()

    def close(self):
        self.seq += 1  # ignore searches still in flight
        if self.job:
            self.root.after_cancel(self.job)
            self.job = None
        self.show_results([])

    def on_leave(self):
        if self.root.focus_get() is not self.entry:  # clicked away: close, drop half-typed text
            self.close()
            if self.emptied():  # (emptied and left: cleared, as Enter)
                self.on_pick("")
                return
            self.put(self.symbol if not self.picked else self.var.get())  # cut to fit, no cursor
