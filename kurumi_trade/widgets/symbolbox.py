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
import tkinter as tk
import tkinter.font as tkfont

from .. import ui
from ..ui import clip
from ..api import ApiError, access_token, request
from .base import Link


FULL_SYMBOL_CHARS = 24  # the chart's symbol box: the longest symbols, futures options
                        # ("./ESZ6 EW2Z6 261211C6040"), in full. Its width is the LONG box width
SYMBOL_CHARS = 17       # a box's width in chars before box_widths() sets its pixels
SHORT_COLS = 7          # the watchlist's default width (cells): its top row (chip, a short box,
                        # a long box) fills it, which sets the SHORT box width
_widths = {}


def box_widths(root, font):
    """(short, long) top-row box widths in px. Long: the chart's symbol box (chart and trade
    symbol boxes, trade's value boxes, the watchlist symbol box, the options expiration box).
    Short: what is left of the watchlist's default top row next to the chip and a long box (the
    watchlist's list box, the options symbol box)."""
    if font not in _widths:
        tmp = tk.Frame(root)
        e = ui.entry(tmp, font, FULL_SYMBOL_CHARS)
        chip = ui.GroupButton(tmp, None, lambda g: None, font)
        e.box.pack()
        chip.pack()
        tmp.update_idletasks()
        long_px, chip_px = e.box.winfo_reqwidth(), chip.winfo_reqwidth()
        tmp.destroy()
        row = ui.cells_size(root, SHORT_COLS, 1)[0] - 2 * ui.MARGIN
        _widths[font] = (row - (chip_px + 4) - long_px - 12, long_px)  # chip gap 4, box gap 12
    return _widths[font]  # every top-row box and dropdown (symbol boxes, the watchlist's list and name boxes, the options expiration, the controller's add box): the most that leaves a new (9-cell) chart's buttons 2 chars apart; equity options (.SPXW261218P6000, 16) fit, futures options (24) are cut with …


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


class SymbolBox:
    def __init__(self, parent, font, symbol, on_pick, blur, width=SYMBOL_CHARS, hint="+ symbol", px=None):
        """blur(): moves keyboard focus out of the box (e.g. to the widget's canvas). hint: a dim
        placeholder while the box is empty and not focused."""
        self.root = parent.winfo_toplevel()
        self.font, self.symbol, self.on_pick, self.blur = font, symbol or "", on_pick, blur
        self.var = tk.StringVar(value=self.symbol)
        self.entry = e = ui.entry(parent, font, width, self.var)
        if px:  # an exact width (box_widths)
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

    def pack(self, **kw):
        self.entry.pack(**kw)

    def put(self, text):
        """Set the box's text: in full while the box has the cursor; otherwise cut to the box's
        width with "…" (the full text comes back when it is clicked)."""
        self.full = text
        n = int(self.entry.cget("width"))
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
            except ApiError as e:
                items = e.reasons() if hasattr(e, "reasons") else str(e)
            except (OSError, KeyError) as e:
                items = f"{type(e).__name__}: {e}"
            self.new = (seq, items)  # items: a list, or why the search failed (text)
        threading.Thread(target=work, daemon=True).start()
        self.root.after(50, self._check, seq)

    def _check(self, seq):
        if seq != self.seq:
            return
        if self.new is None:
            self.root.after(50, self._check, seq)
            return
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
        self.blur()  # leave the box
        return "break"

    def dismiss(self):
        """A click outside the suggestions: close them, pick nothing, leave the box (it shows
        the current symbol again, as Escape)."""
        self.close()
        if not self.picked:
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
            self.put(self.symbol if not self.picked else self.var.get())  # cut to fit, no cursor
