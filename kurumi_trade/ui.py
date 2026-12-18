"""Shared terminal-style look: palette, font, flat text buttons, group link button."""
import ctypes
import ctypes.util
import math
import os
import sys
import tkinter as tk
import tkinter.font as tkfont

BG, FG, HI, DIM = "#0b0b0b", "#b8b8b8", "#ffffff", "#4a4a4a"
GRID, HOVER = "#1b1b1b", "#222222"
SEL_BG = "#4f4f4f"  # terminal text selection
SEL_HOVER = "#6a6a6a"  # a selected (SEL_BG) button under the pointer
UP, DN = "#39ff88", "#ff5c57"
MARGIN = 4          # window margin on every side
TEXT_INSET = 8   # window edge to the text of a table's edge column (MARGIN + the canvas pad)
BOX_INSET = MARGIN  # window edge to a box's or a button's outline
CHIP_SPACE = 4   # px between the group chip and the box right of it
BOX_SPACE = 12   # px between neighboring boxes of a top row
BOX_ON, BOX_OFF = FG, DIM  # borders of boxes you can change / inactive (disabled) boxes

# widget link groups: widgets in the same group share the selected symbol
GROUP_COLORS = {1: "#027ff5", 2: "#f58800", 3: "#ff5a87"}  # blue, orange, pink (Robinhood Legend's link colors)


def clip(text, width):
    """text cut to width characters, ending in "…" when cut."""
    return text if len(text) <= width else text[:max(0, width - 1)] + "…"


def fit(natural, mins, avail):
    """Column widths (chars) within avail: the full widths if they fit, else all scaled by one factor, except that none goes below its minimum (min(natural, mins[i]))."""
    mins = [min(n, m) for n, m in zip(natural, mins)]
    if sum(natural) <= avail:
        return list(natural)
    at_min = set()
    while True:  # columns that would drop below their minimum are held there; rescale the rest
        free = [i for i in range(len(natural)) if i not in at_min]
        room = avail - sum(mins[i] for i in at_min)
        f = max(0.0, room / sum(natural[i] for i in free)) if free else 0.0
        low = {i for i in free if natural[i] * f < mins[i]}
        if not low:
            break
        at_min |= low
    exact = {i: natural[i] * f for i in free}
    w = [mins[i] if i in at_min else int(exact[i]) for i in range(len(natural))]
    spare = avail - sum(w)  # chars lost to rounding down: to the largest remainders
    for i in sorted(free, key=lambda i: exact[i] - int(exact[i]), reverse=True)[:max(0, spare)]:
        w[i] += 1
    return w


# table columns (ui.columns): from their least widths (a window at its least width, the default), a char at a time per level, in this order, cycling: every gap between columns, every price column, the symbol column, every other column; each up to its max
GAP_MAX = 3      # chars between columns (the gap before a table's x included)
PRICE_MAX = 10   # a price column (avg, mark, p/l, last, bid, ask, strike, price)
SYMBOL_MAX = 18  # the symbol column: an equity option's short form up to .GOOGL261209C282.5
COLUMN_LEVELS = ("gap", "price", "symbol", "other")


def column_max(kind, other_max=None):
    """A column's max width: price and symbol columns by their kind, others their own."""
    return {"price": PRICE_MAX, "symbol": SYMBOL_MAX}.get(kind, other_max)


def columns(start, kinds, maxes, avail, gaps, mins=None):
    """(widths, gap): table column widths (chars) and the chars between columns, in avail chars for the columns and their gaps (gaps of them). From start (gap 1), a char per level (COLUMN_LEVELS: all gaps, all price columns, the symbol, all others; columns at their max left out, a level with none left skipped), cycling. A level that doesn't fit in full stops it: what's left is left over, at the right of the table. Narrower than start: the columns shrink toward mins (fit), gap 1."""
    w, gap = list(start), 1
    extra = avail - sum(w) - gaps * gap
    if extra < 0:
        return fit(start, mins or start, avail - gaps), 1
    while True:
        grew = False
        for level in COLUMN_LEVELS:
            if level == "gap":
                grow = gaps if gap < GAP_MAX else 0
            else:
                idx = [i for i, k in enumerate(kinds) if k == level and w[i] < maxes[i]]
                grow = len(idx)
            if not grow:
                continue
            if grow > extra:
                return w, gap
            extra -= grow
            grew = True
            if level == "gap":
                gap += 1
            else:
                for i in idx:
                    w[i] += 1
        if not grew:
            return w, gap


def clickable_row(cv, tag, rect, key, owner, on_click, bg=None, carry=None):
    """Make canvas row `tag` (its background rectangle `rect`) behave like a TextButton: while the pointer is on it, a HOVER background and normal text (FG) brightened to HI (colored text keeps its color); nothing stays highlighted after a click. owner.hover keeps the hovered row's key so a redraw under the pointer keeps the highlight. bg: the background when not hovered (default BG). carry: (Carry, symbol): the row can be dragged onto a chart, and the click acts on release."""
    bg = bg or BG
    texts = {i: cv.itemcget(i, "fill") for i in cv.find_withtag(tag) if i != rect}

    def paint(on):
        cv.itemconfigure(rect, fill=HOVER if on else bg)
        for i, fg in texts.items():
            cv.itemconfigure(i, fill=HI if on and fg == FG else fg)

    def enter(e):
        owner.hover = key
        paint(True)

    def leave(e):
        owner.hover = None
        paint(False)
    paint(owner.hover == key)
    cv.tag_bind(tag, "<Enter>", enter)
    cv.tag_bind(tag, "<Leave>", leave)
    if carry:
        cv.tag_bind(tag, "<Button-1>", lambda e: carry[0].start(e, carry[1], on_click))
    else:
        cv.tag_bind(tag, "<Button-1>", lambda e: on_click())


class Carry:
    """Drag a row onto a window that takes symbols (chart, options, trade), from the watchlist, portfolio or options. Press a row (start), move
    past SLOP px and the row's symbol, highlighted as selected text, follows the pointer; released over another process's window, on_drop(symbol, pid) (the session gives it to that process's widget, if it takes symbols, and its link group). Released without moving: the row's click. Over its own canvas: on_move(e, inside) on every move while carried (the watchlist shows where the row would go), and released there, on_inside(e) (it reorders); without it, nothing. Released over no window: nothing."""
    SLOP = 4

    def __init__(self, cv, font, on_drop, on_move=None, on_inside=None):
        self.cv, self.font, self.on_drop = cv, font, on_drop
        self.on_move, self.on_inside = on_move, on_inside
        self.press = self.ghost = None
        cv.bind("<B1-Motion>", self.motion, add="+")
        cv.bind("<ButtonRelease-1>", self.release, add="+")

    def start(self, e, symbol, click):
        self.end()
        self.press = {"x": e.x_root, "y": e.y_root, "symbol": symbol, "click": click}

    def motion(self, e):
        p = self.press
        if not p:
            return
        if self.ghost is None:
            if abs(e.x_root - p["x"]) <= self.SLOP and abs(e.y_root - p["y"]) <= self.SLOP:
                return
            g = self.ghost = tk.Toplevel(self.cv)  # beside the pointer, not under it (the drop
            g.overrideredirect(True)               # looks up the window under the pointer)
            g.attributes("-topmost", True)
            tk.Label(g, text=p["symbol"], font=self.font, bg=SEL_BG, fg=HI, padx=4, pady=1).pack()
        self.ghost.geometry(f"+{e.x_root + 12}+{e.y_root + 10}")
        if self.on_move:
            self.on_move(e, self.over_canvas(e))

    def over_canvas(self, e):
        cv = self.cv
        x, y = e.x_root - cv.winfo_rootx(), e.y_root - cv.winfo_rooty()
        return 0 <= x < cv.winfo_width() and 0 <= y < cv.winfo_height()

    def release(self, e):
        p, carried = self.press, self.ghost is not None
        self.end()
        if not p:
            return
        if not carried:
            p["click"] and p["click"]()
            return
        if self.over_canvas(e):
            if self.on_inside:
                self.on_inside(e)
            return
        if self.on_move:
            self.on_move(e, False)  # (the drag left this canvas)
        pid = window_pid_at(e.x_root, e.y_root)
        if pid and pid != os.getpid():
            self.on_drop(p["symbol"], pid)

    def end(self):
        if self.ghost is not None:
            self.ghost.destroy()
        self.press = self.ghost = None


def pad_total(v):
    """Both sides of a pack padding as pack_info() gives it (a single value pads both)."""
    vals = [int(float(x)) for x in str(v).replace("(", " ").replace(")", " ").replace(",", " ").split()]
    return 2 * vals[0] if len(vals) == 1 else sum(vals)


def blend(fg, bg, a):
    """Mix two #rrggbb colors: a=1 -> fg, a=0 -> bg."""
    f, b = (tuple(int(c[i:i + 2], 16) for i in (1, 3, 5)) for c in (fg, bg))
    return "#" + "".join(f"{round(x * a + y * (1 - a)):02x}" for x, y in zip(f, b))


def pick_font(size=12):
    fams = set(tkfont.families())
    fam = next((f for f in ("JetBrains Mono", "IBM Plex Mono", "SF Mono", "Menlo",
                            "Monaco", "Courier New") if f in fams), "Courier")
    return (fam, size)


class TextButton(tk.Label):
    """Flat terminal-style button. Selected (a persistent state: the chart's bar size, lock): highlighted gray as selected text (SEL_BG, as the options spot button), lighter under the pointer (SEL_HOVER); dim when disabled."""

    def __init__(self, parent, text, command, font, fg=FG):
        super().__init__(parent, text=f" {text} ", font=font, bg=BG, fg=fg, padx=4, pady=2)
        self.command, self.fg = command, fg
        self.selected, self.disabled, self.hover = False, False, False
        self.bind("<Button-1>", lambda e: None if self.disabled else self.command())
        self.bind("<Enter>", lambda e: self._set(hover=True))
        self.bind("<Leave>", lambda e: self._set(hover=False))

    def _set(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)
        if self.selected:
            bg, fg = (SEL_HOVER if self.hover else SEL_BG), HI
        elif self.disabled:
            bg, fg = BG, DIM
        else:
            bg, fg = (HOVER, HI if self.fg == FG else self.fg) if self.hover else (BG, self.fg)
        self.config(bg=bg, fg=fg)


def cluster_width(cw, chars, gap, space):
    """Width (px) of each button of a cluster (one width, texts centered, buttons gap px apart) whose closest neighboring texts are space px apart; chars: each button's text length."""
    if len(chars) < 2:
        return max(chars, default=0) * cw
    return max(max(chars) * cw, math.ceil(max((a + b) / 2 for a, b in zip(chars, chars[1:])) * cw + space - gap))




class ButtonRow(tk.Frame):
    """The buttons of a top row, at its right, in clusters (e.g. the chart's bar sizes | trade | zoom). Spacing is measured between the displayed texts of neighboring buttons:
    - within a cluster, the closest pair of texts is 2 chars apart; the button that pair needs widest sets the width of every button of the cluster (texts centered), so other pairs end up further apart;
    - between clusters, the closest texts are 3 chars apart;
    - cramped (the row doesn't fit so): both 1 char less, 1 and 2 (SPACE: wanted, cramped);
    - a button is text in a box: its text centered, at least PAD_MIN from its outline each side, so at the window's edge (outline BOX_INSET in) its text is at least TEXT_INSET in, as a table's edge column.
    Below that, buttons with a least width (shrink) cut their text with "…". Pack it side="right" in the bar, after the left-hand items; call fit(room) with the width it may take; least is the narrowest it gets. clusters: [[(text, command, shrink or None), ...], ...]; .buttons: text -> TextButton."""
    GAP = 1            # px between the buttons of a cluster
    SPACE = (2, 1)     # chars between the closest texts in a cluster: wanted, cramped
    BETWEEN = 3        # chars between the closest texts of neighboring clusters (cramped: 1 less, as within them: always SPACE + 1)
    SOLO_PAD = 0.5     # chars of padding each side of a button alone in its cluster
    PAD_MIN = TEXT_INSET - BOX_INSET  # px of padding each side of every button's text, at least

    def __init__(self, bar, font, clusters):
        super().__init__(bar, bg=BG)
        self.cw = tkfont.Font(font=font).measure("0")
        self.buttons, self.clusters = {}, []
        for items in clusters:
            row = []
            for t, cmd, shrink in items:
                b = TextButton(self, t, cmd, font)
                b.label, b.least = t, min(len(t), shrink or len(t))
                b.configure(text=t, bd=0, highlightthickness=0, anchor="center", pady=2)
                b.pack(side="left")
                self.buttons[t] = b
                row.append(b)
            self.clusters.append(row)
        self.state = None
        self.fit(10 ** 6)

    def all(self):
        return [b for row in self.clusters for b in row]

    def layout(self, space, chars):
        """(total width, [(pad, width chars) per cluster], [gap px before each cluster]) with the closest texts in a cluster `space` px apart (between clusters: 1 char more) and texts `chars` (per button) long."""
        cw, it = self.cw, iter(chars)
        sizes, ends = [], []
        for row in self.clusters:
            n = [next(it) for _ in row]
            widest = max(n)
            if len(row) > 1:
                need = cluster_width(cw, n, self.GAP, space)
                pad = max(self.PAD_MIN, math.ceil((need - widest * cw) / 2))
            else:
                pad = max(self.PAD_MIN, round(self.SOLO_PAD * cw))
            w = widest * cw + 2 * pad
            sizes.append((pad, widest))
            ends.append(((w - n[0] * cw) / 2, (w - n[-1] * cw) / 2, len(row) * w + (len(row) - 1) * self.GAP))
        between = space + (self.BETWEEN - self.SPACE[0]) * cw
        gaps = [0] + [max(0, math.ceil(between - ends[k][1] - ends[k + 1][0]))
                      for k in range(len(ends) - 1)]
        return sum(e[2] for e in ends) + sum(gaps), sizes, gaps

    @property
    def least(self):
        return self.layout(self.SPACE[1] * self.cw, [b.least for b in self.all()])[0]

    def box_gap(self, space):
        """px from a box to the first button's outline: as within a cluster (space)."""
        return space

    def fit(self, room, box=False):
        """Lay the buttons out in room px. box: room starts at a box's right edge, and the first button's outline keeps the box gap from it (as within a cluster: 2 chars, cramped 1)."""
        bs = self.all()
        full = [len(b.label) for b in bs]
        chars = full
        for space in (self.SPACE[0] * self.cw, self.SPACE[1] * self.cw):  # 2 / 3 chars, cramped 1 / 2
            total, sizes, gaps = self.layout(space, full)
            if total + (self.box_gap(space) if box else 0) <= room:
                break
        else:  # cramped and still too wide: cut the texts that may shrink
            space = self.SPACE[1] * self.cw
            room -= self.box_gap(space) if box else 0
            fixed = self.layout(space, [0] * len(bs))[0]
            chars = fit(full, [b.least for b in bs], max(0, (room - fixed) // self.cw))
            total, sizes, gaps = self.layout(space, chars)
        self.space = space  # px between the closest texts within a cluster (for checks)
        state = (tuple(sizes), tuple(gaps), tuple(chars))
        if state == self.state:
            return
        self.state = state
        k = 0
        for row, (pad, widest), gap in zip(self.clusters, sizes, gaps):
            for i, b in enumerate(row):
                n = chars[k]
                k += 1
                text = b.label if n >= len(b.label) else clip(b.label, n)
                b.configure(text=text, width=widest, padx=pad)
                b.pack_configure(padx=(gap if i == 0 else self.GAP, 0) if (i or gap) else 0)


def show_text(label, on, before=None):
    """A top-row status text (e.g. "stale" in red): left-aligned after the row's other text (text goes left, buttons right), or taken away."""
    if on and not label.winfo_ismapped():
        label.pack(side="left", before=before)
    elif not on and label.winfo_ismapped():
        label.pack_forget()


class FillButton(tk.Frame):
    """A filled button (as a selected toolbar button): text in the background color, centered, on `color`; a lighter fill under the pointer, a dim one when disabled. sub: a second line under the text (set_sub; dim: its text faded into the fill)."""

    def __init__(self, parent, text, command, font, color, sub=False):
        super().__init__(parent, bg=color)
        self.command, self.color = command, color
        self.disabled, self.hover, self.sub_dim = False, False, False
        self.label = tk.Label(self, text=text, font=font, bg=color, fg=BG, padx=0, pady=0, anchor="center")
        self.label.pack(fill="x", pady=(2, 0 if sub else 2))
        self.sub = None
        if sub:
            self.sub = tk.Label(self, text="", font=font, bg=color, fg=BG, padx=0, pady=0, width=1,
                                anchor="center")
            self.sub.pack(fill="x", pady=(0, 2))
        for w in self.parts():
            w.bind("<Button-1>", lambda e: None if self.disabled else self.command())
            w.bind("<Enter>", lambda e: self._set(hover=True))
            w.bind("<Leave>", lambda e: self.after_idle(self.left))

    def parts(self):
        return [self, self.label] + ([self.sub] if self.sub else [])

    def left(self):
        """The pointer left one of its parts: unhovered unless it is still over another."""
        try:
            over = self.winfo_containing(*self.winfo_pointerxy())
        except (tk.TclError, KeyError):
            over = None
        if over not in self.parts():
            self._set(hover=False)

    def set_sub(self, text, dim=False):
        if self.sub and (self.sub.cget("text") != text or self.sub_dim != dim):
            self.sub.config(text=text)
            self._set(sub_dim=dim)

    def _set(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)
        if self.disabled:
            bg = blend(self.color, BG, 0.35)
        else:
            bg = blend(self.color, HI, 0.8) if self.hover else self.color
        for w in self.parts():
            w.config(bg=bg)
        if self.sub:
            self.sub.config(fg=blend(BG, bg, 0.5) if self.sub_dim else BG)


class Entry(tk.Entry):
    """Text box in the shared style: the active border (BOX_ON) whenever it can be changed, dim (BOX_OFF) when disabled, and one character of space before the text. The border is a frame around the entry (self.box); pack / grid / place position that frame."""

    def __init__(self, parent, font, width, var=None):
        self.box = tk.Frame(parent, bg=BG, highlightthickness=1, highlightbackground=BOX_ON,
                            highlightcolor=BOX_ON)
        self.var = var if var is not None else tk.StringVar()
        super().__init__(self.box, textvariable=self.var, width=width, font=font, bg=BG, fg=HI,
                         insertbackground=HI, relief="flat", bd=0, highlightthickness=0,
                         selectbackground=SEL_BG, selectforeground=HI, disabledbackground=BG,
                         disabledforeground=DIM)
        self.inset = tkfont.Font(font=font).measure("0")
        tk.Entry.pack(self, fill="both", expand=True, padx=(self.inset, 0))
        self.box.bind("<Button-1>", lambda e: self.click())
        self.hint_l = None

    def set_px(self, px):
        """Make the box exactly px wide (the text width in chars follows, for cutting text)."""
        self.box.update_idletasks()
        cw = tkfont.Font(font=self["font"]).measure("0")
        extra = self.box.winfo_reqwidth() - int(self["width"]) * cw
        self.configure(width=max(1, (px - extra) // cw))
        self.box.configure(width=px, height=self.box.winfo_reqheight())
        self.box.pack_propagate(False)

    def click(self):
        if str(self["state"]) == "normal":
            self.focus_set()

    def set_hint(self, text):
        """A dim placeholder (e.g. "symbol") over the box while it is empty and not focused; not part of the text (get() stays "")."""
        self.hint_l = tk.Label(self.box, text=text, font=self["font"], bg=BG, fg=DIM, padx=0, pady=0)
        self.hint_l.bind("<Button-1>", lambda e: self.click())
        self.var.trace_add("write", lambda *a: self.show_hint())
        self.bind("<FocusIn>", lambda e: self.show_hint(), add="+")
        self.bind("<FocusOut>", lambda e: self.show_hint(), add="+")
        self.show_hint()

    def hint(self, text):
        """Set (or change) the dim placeholder: a demo value, live ones included (the trade window's mid); "" for none."""
        if self.hint_l is None:
            self.set_hint(text)
        elif self.hint_l.cget("text") != text:
            self.hint_l.configure(text=text)

    def show_hint(self):
        if self.hint_l is None:
            return
        if not self.var.get() and self.focus_get() is not self:
            self.hint_l.place(x=self.inset, rely=0.5, anchor="w")
        else:
            self.hint_l.place_forget()

    def pack(self, **kw):
        self.box.pack(**kw)

    def grid(self, **kw):
        self.box.grid(**kw)

    def place(self, **kw):
        self.box.place(**kw)

    def pack_forget(self):
        self.box.pack_forget()


def entry(parent, font, width, var=None):
    return Entry(parent, font, width, var)


def set_enabled(e, on):
    """Enable / disable an entry() box; a disabled one has a dim border."""
    border = BOX_ON if on else BOX_OFF
    e.configure(state="normal" if on else "disabled")
    e.box.configure(highlightbackground=border, highlightcolor=border)


def scroll_rows(pos, rh, content, view, shown=0):
    """Vertical scrolling of every list of rows (DropList, orders, portfolio, watchlist, options): pos is where the fingers have scrolled to (points, SCROLL_PT per unit of delta; zero deltas change nothing), clamped to the list so nothing banks up past an end. The list is drawn in whole rows (the last row in full at the bottom), and the drawn offset (shown) only moves once pos is a full row away from it: a trackpad's bounce at an end (a unit is 10 pt, over half a row) flipped a row back and forth. Returns (pos, the offset to draw at)."""
    if not rh:
        return 0.0, 0
    last = math.ceil((content - view) / rh) * rh if content > view else 0
    pos = max(0.0, min(pos, last))
    shown = max(0, min(shown, last))
    if abs(pos - shown) >= rh or pos in (0, last):
        shown = int(pos / rh + 0.5) * rh
    return pos, shown


class DropList(tk.Frame):
    """Dropdown list of text rows (search suggestions, widget kinds): left-aligned, the selected row looks like terminal-selected text. on_pick(k) when row k is clicked; the owner places / packs the frame and moves the selection with move(). limit(n): only n rows show at a time (a list taller than the window); the trackpad scrolls them. Scrolling only changes the text of the n row labels shown (no repacking: that flickered). The scroll position is in points, following the fingers as the orders / portfolio lists (SCROLL_PT per unit of delta), clamped to the list (nothing banks up past an end); the rows shown are it rounded to whole rows. Zero deltas (slow trackpad movement) do nothing: once read as "down", they alternated with "up" at the bottom and the list flickered. Open it with drop_list() (every dropdown does)."""
    SCROLL_PT = 10.0  # points per unit of scroll delta (as the chart and the other lists)

    def __init__(self, parent, font, on_pick):
        super().__init__(parent, bg=GRID)
        self.font, self.on_pick = font, on_pick
        self.texts, self.slots = [], []   # all rows' text; the labels shown
        self.off = set()                  # rows that can't be picked: dim, skipped
        self.sel, self.navigated, self.first = 0, False, 0
        self.pos = 0.0  # scroll position in points (first = pos / row height, rounded)
        self.bind("<MouseWheel>", self.on_wheel)
        self.bind("<Leave>", self.on_leave)

    def set(self, texts):
        self.texts, self.sel, self.navigated, self.first, self.pos = list(texts), 0, False, 0, 0.0
        self.make_slots(len(self.texts))

    def make_slots(self, n):
        for r in self.slots:
            r.destroy()
        self.slots = []
        for i in range(n):
            row = tk.Label(self, font=self.font, anchor="w", bg=BG, fg=FG, padx=0, pady=2)
            row.pack(fill="x", padx=1, pady=(1 if i == 0 else 0, 1 if i == n - 1 else 0))
            row.bind("<Enter>", lambda e, i=i: self.select(self.first + i if self.first + i not in self.off else None))
            row.bind("<Button-1>", lambda e, i=i: self.first + i not in self.off and (
                self.select(self.first + i, True), self.on_pick(self.first + i)))
            row.bind("<MouseWheel>", self.on_wheel)
            row.bind("<Leave>", self.on_leave)
            self.slots.append(row)
        self.paint()

    def paint(self):
        for i, row in enumerate(self.slots):
            k = self.first + i
            text = f" {self.texts[k]}" if k < len(self.texts) else ""
            bg, fg = (SEL_BG, HI) if k == self.sel else (BG, DIM if k in self.off else FG)
            if row.cget("text") != text or row.cget("bg") != bg or row.cget("fg") != fg:
                row.configure(text=text, bg=bg, fg=fg)

    def row_height(self):
        return self.slots[0].winfo_reqheight() if self.slots else 0

    def limit(self, n):
        """Show at most n rows at a time (n >= 1), the selected one among them."""
        n = max(1, n)
        if n < len(self.texts):
            self.make_slots(n)
            self.select(self.sel, self.navigated)

    def scroll_to(self, first):
        first = max(0, min(first, len(self.texts) - len(self.slots)))
        self.pos = first * max(1, self.row_height())
        if first != self.first:
            self.first = first
            self.paint()

    def on_wheel(self, e):
        last = len(self.texts) - len(self.slots)
        if last <= 0 or not e.delta:
            return "break"
        rh = max(1, self.row_height())  # content follows the fingers (scroll_rows, as every list)
        self.pos, off = scroll_rows(self.pos - e.delta * self.SCROLL_PT, rh, len(self.texts) * rh, len(self.slots) * rh,
                                    self.first * rh)
        first = off // rh
        if first != self.first:
            self.first = first
            self.paint()
        return "break"

    def select(self, k, navigated=False):
        self.sel, self.navigated = k, self.navigated or navigated
        if k is None:
            self.paint()
            return
        n = len(self.slots)
        if n < len(self.texts) and not self.first <= k < self.first + n:  # keep it in view
            self.first = max(0, min(k if k < self.first else k - n + 1, len(self.texts) - n))
            self.pos = self.first * max(1, self.row_height())
        self.paint()

    def move(self, d):
        if self.texts and len(self.off) < len(self.texts):  # nothing selected: down starts at the
            k = (d - 1 if d > 0 else d) if self.sel is None else self.sel + d  # first row, up at the last
            while k % len(self.texts) in self.off:  # (disabled rows are skipped)
                k += 1 if d > 0 else -1
            self.select(k % len(self.texts), True)
        return "break"

    def on_leave(self, e):
        """The pointer left a row: once it is off the whole list, no row is selected (none stays highlighted); the arrow keys select again. Enter then acts as with no list (sel None)."""
        self.after_idle(self._check_leave)

    def _check_leave(self):
        if not self.winfo_exists():
            return
        x, y = self.winfo_pointerxy()
        w = self.winfo_containing(x, y)
        if w is not None and str(w).startswith(str(self)):
            return  # still on the list (moved to another row)
        self.sel, self.navigated = None, False
        self.paint()


_open_lists = {}  # toplevel -> [(list, anchor, on_outside)]: the dropdown lists open in it


def _click_outside(top, e):
    """A click in the window: every open list whose own box (anchor) and rows it isn't on closes, nothing picked (on_outside)."""
    w = str(e.widget)
    for m, anchor, on_outside in list(_open_lists.get(top, [])):
        if not (w.startswith(str(m)) or w.startswith(str(anchor))) and m.winfo_exists():
            on_outside()


_notes = {}  # toplevel -> the drop_note shown in it (one at a time)


def drop_note(anchor, font, text, over=False):
    """A failed action's message (red), dropped like a dropdown list just below anchor (the control used: a symbol box, a top bar), or over its top (over=True: a list's own area). It reaches from the anchor's left edge to the window's right margin and wraps, so nothing is cut. It stays until the next click or key in the window (it never times out unread); a new note replaces it. Returns it (a frame; .close())."""
    top = anchor.winfo_toplevel()
    old = _notes.pop(top, None)
    if old is not None and old.winfo_exists():
        old.destroy()
    top.update_idletasks()
    x = anchor.winfo_rootx() - top.winfo_rootx()
    y = anchor.winfo_rooty() - top.winfo_rooty() + (0 if over else anchor.winfo_height() + 2)
    width = max(60, top.winfo_width() - x - MARGIN)
    m = tk.Frame(top, bg=GRID)
    inner = tk.Frame(m, bg=BG)
    inner.pack(fill="x", padx=1, pady=1)
    cw = tkfont.Font(font=font).measure("0")  # text starts one char in, as the box's and the lists'
    lab = tk.Label(inner, text=text, font=font, bg=BG, fg=DN, anchor="w", justify="left", padx=0, pady=2,
                   wraplength=max(20, width - 2 - 2 * cw))
    lab.pack(fill="x", padx=(cw, cw))

    def close(e=None):
        if e is not None and not m.armed:  # the click / key that made it: not a reaction to it
            return
        if _notes.get(top) is m:
            del _notes[top]
        if m.winfo_exists():
            m.destroy()
    m.close, m.armed = close, False
    m.after_idle(lambda: setattr(m, "armed", True))
    if not getattr(top, "_note_keys", False):  # one key handler per window: any key closes it
        top._note_keys = True
        top.bind("<Key>", lambda e: (n := _notes.get(top)) is not None and n.close(e), add="+")
    lab.bind("<Button-1>", close)
    _track(top, m, m, lambda: close(True))
    m.place(x=x, y=y, width=width)
    m.lift()
    _notes[top] = m
    return m


def close_note(top):
    """Close top's failure note, if any (what it was about has been replaced)."""
    n = _notes.get(top)
    if n is not None:
        n.close(True)


def _track(top, m, anchor, on_outside):
    """Close m with on_outside() on a click in top outside m and anchor."""
    if top not in _open_lists:  # one handler per window, for all its lists
        _open_lists[top] = []
        top.bind("<Button-1>", lambda e: _click_outside(top, e), add="+")
    entry = (m, anchor, on_outside)
    _open_lists[top].append(entry)
    m.bind("<Destroy>", lambda e: e.widget is m and entry in _open_lists[top] and _open_lists[top].remove(entry))


def drop_list(anchor, font, texts, on_pick, sel=None, width=None, x=None, on_outside=None, off=()):
    """The one dropdown of the app (ui.Dropdown's, also the symbol search and the controller's widget list): a new DropList of texts under anchor, or above it when there is more room there; cut to the room (the trackpad scrolls the rest) and kept inside the window (Tk on macOS doesn't draw a placed child that sticks out). sel: the row selected at first. width: at least this wide (default: the anchor's); x: its left edge (default: the anchor's).
    on_outside(): a click in the window outside the list and its box: close it, picking nothing
    (every dropdown passes it). Returns it placed; the caller destroys it when it closes (a list is never re-filled)."""
    top = anchor.winfo_toplevel()
    m = DropList(top, font, on_pick)
    m.off = set(off)  # rows that can't be picked (dim)
    if on_outside:
        _track(top, m, anchor, on_outside)
    m.set(texts)
    if sel is not None and sel not in m.off:
        m.select(sel)
    ax = anchor.winfo_rootx() - top.winfo_rootx()
    below = anchor.winfo_rooty() - top.winfo_rooty() + anchor.winfo_height() + 2
    above = anchor.winfo_rooty() - top.winfo_rooty() - 2  # room above the anchor
    m.update_idletasks()
    room_below = top.winfo_height() - below - MARGIN
    if m.winfo_reqheight() > room_below:  # too tall: open where there's more room, cut to fit
        room = max(room_below, above - MARGIN)
        if m.winfo_reqheight() > room:
            m.limit(max(1, (room - 2) // max(1, m.row_height())))
            m.update_idletasks()
    y = below if m.winfo_reqheight() <= room_below else above - m.winfo_reqheight()
    w = min(top.winfo_width(), max(width or anchor.winfo_width(), m.winfo_reqwidth()))
    x = max(0, min(ax if x is None else x, top.winfo_width() - w))
    m.place(x=x, y=max(0, y), width=w)
    m.lift()
    return m


class DropArrow(tk.Label):
    """The arrow of every box with a dropdown list (ui.Dropdown, the controller's add box): ▾ while the list is closed, ▴ while it is open (set_open, from the box's own open / close); a click toggles the list (toggle())."""

    def __init__(self, parent, font, toggle):
        super().__init__(parent, text="▾", font=font, bg=BG, fg=FG, padx=0, pady=0)
        self.bind("<Button-1>", lambda e: (toggle(), "break")[1])

    def set_open(self, on):
        text = "▴" if on else "▾"
        if self.cget("text") != text:
            self.configure(text=text)


class Dropdown(tk.Frame):
    """Value box like Entry (same border and text inset) that opens a DropList of its choices under it, or above it when the window has no room below. choices: [(value, label)];
    command(value) runs when the user picks a different value. hint: dim text while there is no
    value (e.g. "watchlist"), as Entry.set_hint."""

    def __init__(self, parent, font, choices, value, command, hint=None):
        super().__init__(parent, bg=BG, highlightthickness=1, highlightbackground=BOX_ON,
                         highlightcolor=BOX_ON)
        self.font, self.choices, self.command, self.menu = font, choices, command, None
        self.off = set()  # values that can't be picked now: dim in the list (set_off)
        self.hint = hint
        self.cw = cw = tkfont.Font(font=font).measure("0")
        self.enabled = True
        self.demo = False  # the value shown dim: a default not known to apply yet (set_demo)
        self.arrow = arrow = DropArrow(self, font, self.toggle)
        arrow.pack(side="right", padx=(cw, cw // 2))  # packed first: it stays when space runs out
        # width=1: the box can shrink with its window; the text is cut to fit (fit_text)
        self.label = tk.Label(self, font=font, bg=BG, fg=HI, anchor="w", padx=0, pady=0, width=1)
        self.label.pack(side="left", fill="x", expand=True, padx=(cw, 0), pady=1)
        self.label.bind("<Configure>", lambda e: self.fit_text())
        for w in (self, self.label):
            w.bind("<Button-1>", lambda e: self.toggle())
        top = self.winfo_toplevel()
        top.bind("<Escape>", lambda e: self.close(), add="+")  # (a click outside: drop_list)
        self.set(value)

    def set(self, value):
        self.value = value
        self.fit_text()

    def set_demo(self, on):
        """Show the value dim, as a hint (e.g. trade's session auto before the symbol's sessions are known); it is still the value."""
        if self.demo != on:
            self.demo = on
            self.fit_text()

    def set_off(self, values):
        """Choices that can't be picked now (dim in the list, skipped)."""
        self.off = set(values)

    def set_enabled(self, on):
        """Disabled: dim border and text (as a disabled Entry), clicks do nothing."""
        self.enabled = on
        border = BOX_ON if on else BOX_OFF
        self.configure(highlightbackground=border, highlightcolor=border)
        self.arrow.configure(fg=FG if on else DIM)
        self.fit_text()
        if not on:
            self.close()

    def fit_text(self):
        empty = self.value is None or self.value == ""
        text = (self.hint or "") if empty else dict(self.choices).get(self.value, str(self.value))
        self.label.configure(text=clip(text, max(1, self.label.winfo_width() // self.cw)),
                             fg=DIM if empty or not self.enabled or self.demo else HI)

    def toggle(self):
        if self.menu or not self.enabled:
            self.close()
        else:
            self.open()

    def open(self):
        values = [v for v, _ in self.choices]
        labels = [label for _, label in self.choices]
        longest = max((len(t) for t in labels), default=0)  # rows in full, though the box cuts its text
        self.menu = drop_list(self, self.font, labels, self.pick,
                              sel=values.index(self.value) if self.value in values else None,
                              width=max(self.winfo_width(), (longest + 2) * self.cw + 2), on_outside=self.close,
                              off=[k for k, v in enumerate(values) if v in self.off])
        self.arrow.set_open(True)

    def pick(self, k):
        self.close()
        v = self.choices[k][0]
        if v != self.value:
            self.set(v)
            self.command(v)

    def close(self):
        if self.menu:
            self.menu.destroy()
            self.menu = None
        self.arrow.set_open(False)



class GroupButton(tk.Label):
    """Link-group chip: hollow when unlinked, filled in the group color. Clicking it opens a dropdown of the groups; command(group) is called with the choice (None = unlinked). While the layout is locked (GroupButton.locked, set by the widget's Link) it can't be changed."""
    locked = False

    def __init__(self, parent, group, command, font):
        self.big = (font[0], font[1] + 4)  # the chip glyph reads small at the text size
        super().__init__(parent, font=self.big, bg=BG, padx=4, pady=0)
        self.command, self.menu = command, None
        self.bind("<Button-1>", lambda e: self.close_menu() if self.menu or GroupButton.locked else self.open_menu())
        self.bind("<Enter>", lambda e: GroupButton.locked or self.config(bg=HOVER))
        self.bind("<Leave>", lambda e: self.config(bg=BG))
        top = self.winfo_toplevel()  # clicks elsewhere / Esc close the dropdown
        top.bind("<Button-1>", self._click_outside, add="+")
        top.bind("<Escape>", lambda e: self.close_menu(), add="+")
        self.set(group)
        # every top row has the chip: it makes the row a box's height (top_row_px), boxes or not (the portfolio's: the chip and a label), with packing space above and below it (no width)
        extra = max(0, top_row_px(parent, font) - self.winfo_reqheight())  # (a label's requested height is known once made: no layout pass)
        self.fill_y = (extra // 2, extra - extra // 2)

    def pack(self, **kw):
        kw.setdefault("pady", self.fill_y)
        super().pack(**kw)

    def set(self, group):
        self.group = group if group in GROUP_COLORS else None
        self.config(text="■" if self.group else "□", fg=GROUP_COLORS.get(self.group, DIM))

    def open_menu(self):
        top = self.winfo_toplevel()
        self.menu = m = tk.Frame(top, bg=GRID)
        choices = [None, *GROUP_COLORS]
        for k, g in enumerate(choices):
            bg = SEL_BG if g == self.group else BG  # current group looks like selected text
            row = tk.Label(m, text="■" if g else "□", font=self.big, fg=GROUP_COLORS.get(g, DIM),
                           bg=bg, padx=6, pady=0)
            row.pack(fill="x", padx=1, pady=(1 if k == 0 else 0, 1 if k == len(choices) - 1 else 0))
            row.bind("<Enter>", lambda e, r=row, bg=bg: r.config(bg=SEL_BG if bg == SEL_BG else HOVER))
            row.bind("<Leave>", lambda e, r=row, bg=bg: r.config(bg=bg))
            row.bind("<Button-1>", lambda e, g=g: (self.close_menu(), self.command(g)))
        m.place(x=self.winfo_rootx() - top.winfo_rootx(),
                y=self.winfo_rooty() - top.winfo_rooty() + self.winfo_height() + 2)
        m.lift()

    def close_menu(self):
        if self.menu:
            self.menu.destroy()
            self.menu = None

    def _click_outside(self, e):
        w = e.widget
        if self.menu and w is not self and not str(w).startswith(str(self.menu)):
            self.close_menu()


# ---- macOS window management (Objective-C runtime via ctypes; no-ops elsewhere) ----
_objc = None
_send = {}


def _msg(restype, *argtypes):
    """objc_msgSend typed as restype f(id, SEL, *argtypes)."""
    global _objc
    if _objc is None:
        _objc = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc"))
        _objc.objc_getClass.restype = ctypes.c_void_p
        _objc.sel_registerName.restype = ctypes.c_void_p
    key = (restype, argtypes)
    if key not in _send:
        _send[key] = ctypes.CFUNCTYPE(restype, ctypes.c_void_p, ctypes.c_void_p, *argtypes)(
            ("objc_msgSend", _objc))
    return _send[key]


def _call(obj, sel, restype=ctypes.c_void_p, *args):
    argtypes = tuple(type(a) for a in args)
    return _msg(restype, *argtypes)(obj, _objc.sel_registerName(sel.encode()), *args)


def _app():
    _msg(ctypes.c_void_p)  # loads the runtime
    return _call(_objc.objc_getClass(b"NSApplication"), "sharedApplication")


def _windows():
    """This process's visible, not minimized NSWindows."""
    arr = _call(_app(), "windows")
    out = []
    for i in range(_call(arr, "count", ctypes.c_ulong)):
        w = _call(arr, "objectAtIndex:", ctypes.c_void_p, ctypes.c_ulong(i))
        if _call(w, "isVisible", ctypes.c_bool) and not _call(w, "isMiniaturized", ctypes.c_bool):
            out.append(w)
    return out


def hide_dock_icon():
    """Make this Tk process an accessory app (windows, but no dock icon / menu bar), so only the main session shows in the dock. Call after tk.Tk()."""
    if sys.platform == "darwin":
        _call(_app(), "setActivationPolicy:", ctypes.c_bool, ctypes.c_long(1))  # Accessory


def disable_resize():
    """Take away the resize handle of this process's windows. Tk's resizable(False, False) leaves the macOS window resizable by dragging; this clears NSWindowStyleMaskResizable. The program can still change the size (e.g. content growing). Call once the window is shown."""
    if sys.platform != "darwin":
        return
    for w in _windows():
        mask = _call(w, "styleMask", ctypes.c_ulong)
        _call(w, "setStyleMask:", None, ctypes.c_ulong(mask & ~8))  # 8 = Resizable


class _Rect(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double), ("w", ctypes.c_double), ("h", ctypes.c_double)]


class _Point(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


_cg = None


def _load_cg():
    """CoreGraphics / CoreFoundation window-list functions (window_pid_at, window_stack)."""
    global _cg
    cg = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    cf = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    cg.CGWindowListCopyWindowInfo.restype = ctypes.c_void_p
    cg.CGWindowListCopyWindowInfo.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
    cf.CFArrayGetCount.restype, cf.CFArrayGetCount.argtypes = ctypes.c_long, [ctypes.c_void_p]
    cf.CFArrayGetValueAtIndex.restype = ctypes.c_void_p
    cf.CFArrayGetValueAtIndex.argtypes = [ctypes.c_void_p, ctypes.c_long]
    cf.CFDictionaryGetValue.restype = ctypes.c_void_p
    cf.CFDictionaryGetValue.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    cf.CFNumberGetValue.restype = ctypes.c_bool
    cf.CFNumberGetValue.argtypes = [ctypes.c_void_p, ctypes.c_long, ctypes.c_void_p]
    cf.CFRelease.argtypes = [ctypes.c_void_p]
    _cg = cg, cf, ctypes.c_void_p.in_dll(cg, "kCGWindowOwnerPID").value


def window_pid_at(x, y):
    """Process id of the frontmost window (any app's) at screen point (x, y), in Tk coordinates (top left of the main screen); None if there is none or it can't be told."""
    if sys.platform != "darwin":
        return None
    _msg(ctypes.c_void_p)
    screens = _call(_objc.objc_getClass(b"NSScreen"), "screens")
    first = _call(screens, "objectAtIndex:", ctypes.c_void_p, ctypes.c_ulong(0))
    h = _call(first, "frame", _Rect).h  # Cocoa: origin bottom left of the first screen
    n = _call(_objc.objc_getClass(b"NSWindow"), "windowNumberAtPoint:belowWindowWithWindowNumber:",
              ctypes.c_long, _Point(x, h - y), ctypes.c_long(0))
    if n <= 0:
        return None
    if _cg is None:
        _load_cg()
    cg, cf, key = _cg
    arr = cg.CGWindowListCopyWindowInfo(8, n)  # kCGWindowListOptionIncludingWindow: just window n
    if not arr:
        return None
    try:
        if cf.CFArrayGetCount(arr) < 1:
            return None
        num = cf.CFDictionaryGetValue(cf.CFArrayGetValueAtIndex(arr, 0), key)
        pid = ctypes.c_int32()
        return pid.value if num and cf.CFNumberGetValue(num, 3, ctypes.byref(pid)) else None  # SInt32
    finally:
        cf.CFRelease(arr)


def window_stack():
    """On-screen app windows (normal level), front to back: [(pid, window number)]; None if it can't be told (not macOS)."""
    if sys.platform != "darwin":
        return None
    if _cg is None:
        _load_cg()
    cg, cf, pid_key = _cg
    num_key = ctypes.c_void_p.in_dll(cg, "kCGWindowNumber").value
    layer_key = ctypes.c_void_p.in_dll(cg, "kCGWindowLayer").value
    arr = cg.CGWindowListCopyWindowInfo(1 | 16, 0)  # on screen only, no desktop elements
    if not arr:
        return None
    out = []
    try:
        for i in range(cf.CFArrayGetCount(arr)):
            d = cf.CFArrayGetValueAtIndex(arr, i)
            vals = []
            for key in (pid_key, num_key, layer_key):
                v, x = cf.CFDictionaryGetValue(d, key), ctypes.c_int32()
                vals.append(x.value if v and cf.CFNumberGetValue(v, 3, ctypes.byref(x)) else None)
            if vals[2] == 0 and None not in vals:
                out.append((vals[0], vals[1]))
    finally:
        cf.CFRelease(arr)
    return out


def screen_area(root):
    """Usable part of the main screen (below the menu bar, beside the dock) in Tk coordinates: (left, top, width, height)."""
    if sys.platform == "darwin":
        _msg(ctypes.c_void_p)
        scr = _call(_objc.objc_getClass(b"NSScreen"), "mainScreen")
        full, vis = _call(scr, "frame", _Rect), _call(scr, "visibleFrame", _Rect)
        return vis.x, full.h - (vis.y + vis.h), vis.w, vis.h  # Cocoa's origin is bottom left
    return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight()


TITLE_BAR = 28  # points: the macOS title bar (the grid counts whole windows, title bar included)


def cells_size(root, cols, rows):
    """(width, height) of a window cols x rows grid cells big, title bar included (Tk's height excludes it)."""
    _, _, sw, sh = screen_area(root)
    return math.ceil(cols * sw / GRID_CELLS), math.floor(rows * sh / GRID_CELLS) - TITLE_BAR


def min_width(root, cols):
    """The least width of a window whose default is cols grid cells wide: that width (rounded down, so a window snapped to cols cells is never below it)."""
    _, _, sw, _ = screen_area(root)
    return math.floor(cols * sw / GRID_CELLS)


MIN_ROWS = 4  # the least height of most windows, in grid cells (not the chart's or trade's)
MSG_ROWS = 3  # a message section's least height in lines (controller board, trade status, portfolio reminders), and a scrollable main section's beside one


_top_px = {}  # font -> top_row_px


TOP_IPADY = 3  # every top-row box is packed ipady=3


def top_row_px(parent, font):
    """A top row's height: a box's (an Entry, its border, packed ipady=TOP_IPADY, as every symbol box), measured once per font. Without a layout pass (no update_idletasks: that would lay out the window being built early, before its <Configure> handlers are bound; the chart's top row then never fitted): an entry's requested height is known once it is made."""
    key = str(font)
    if key not in _top_px:
        fr = tk.Frame(parent)
        e = Entry(fr, font, 1)
        _top_px[key] = e.winfo_reqheight() + 2 * int(e.box["highlightthickness"]) + 2 * TOP_IPADY
        fr.destroy()
    return _top_px[key]


def on_width(widget, fn):
    """fn(width) whenever widget's width may have changed (<Configure>), and once after the window is built: a layout pass forced while building (a measurement's update_idletasks) can give a widget its final size before the binding is made, and then no <Configure> comes until the user resizes (the chart's buttons stayed unfitted). Before the first layout (width 1) the first call waits for the <Configure> that comes with it."""
    widget.bind("<Configure>", lambda e: fn(e.width), add="+")
    widget.after_idle(lambda: widget.winfo_width() > 1 and fn(widget.winfo_width()))


def least_height(root, px):
    """A window's least (Tk) height for content px tall: rounded to the nearest whole grid cells (title bar included), not up, so a window at its least is the content's height within half a cell. The sections fill it from the top; what rounding down takes comes off the bottommost scrollable one (MSG_ROWS rows less a few px)."""
    _, _, _, sh = screen_area(root)
    return min_height(root, max(1, round((px + TITLE_BAR) / (sh / GRID_CELLS))))


def packed_height(root):
    """The height a window's packed content asks for (each widget's requested height and its vertical padding): its least height once the parts are at their least."""
    root.update_idletasks()
    return sum(c.winfo_reqheight() + pad_total(c.pack_info().get("pady", 0)) for c in root.pack_slaves())


def min_height(root, rows=MIN_ROWS):
    """The least (Tk) height of a window rows grid cells tall, title bar excluded (rounded down)."""
    _, _, _, sh = screen_area(root)
    return math.floor(rows * sh / GRID_CELLS) - TITLE_BAR


def cap_content(root, px, cells=True):
    """The window resizes freely; its content stops widening at its optimal width: px (the content in full; cells: rounded up to whole grid cells). Past it, the extra is empty space at the right: every widget packed in the window gets it as right padding (on top of its own). Call again when px changes."""
    if cells:
        _, _, sw, _ = screen_area(root)
        px = cells_size(root, min(GRID_CELLS, max(1, math.ceil(px / (sw / GRID_CELLS) - 1e-9))), 1)[0]
    first = not hasattr(root, "_cap_px")
    root._cap_px = px
    if first:
        pads = {}  # packed widget -> its own (left, right) padding

        def two(p):  # pack_info's padx: a number or a pair
            p = p if isinstance(p, (tuple, list)) else str(p).split()
            p = [int(float(x)) for x in p] or [0]
            return p[0], p[-1]

        def apply(e=None):
            if e is not None and e.widget is not root:
                return
            extra = max(0, root.winfo_width() - root._cap_px)
            for w in root.pack_slaves():
                if w not in pads:
                    pads[w] = two(w.pack_info().get("padx", 0))
                left, right = pads[w]
                if two(w.pack_info().get("padx", 0)) != (left, right + extra):
                    w.pack_configure(padx=(left, right + extra))
        root._cap_apply = apply
        root.bind("<Configure>", apply, add="+")
    root.after_idle(root._cap_apply)


def mouse_down():
    """A mouse button is held (e.g. a window edge or title bar is being dragged)."""
    if sys.platform != "darwin":
        return False
    _msg(ctypes.c_void_p)
    return bool(_call(_objc.objc_getClass(b"NSEvent"), "pressedMouseButtons", ctypes.c_ulong))


def live_resize():
    """macOS is resizing one of this process's windows (an edge is being dragged)."""
    if sys.platform != "darwin":
        return False
    return any(_call(w, "inLiveResize", ctypes.c_bool) for w in _windows())


def lock_windows(locked):
    """Locked: this process's windows lose their close button and resize handle (they can still be moved; the program can still resize them)."""
    if sys.platform != "darwin":
        return
    for w in _windows():
        mask = _call(w, "styleMask", ctypes.c_ulong)
        mask = mask & ~(2 | 8) if locked else mask | 2 | 8  # Closable, Resizable
        _call(w, "setStyleMask:", None, ctypes.c_ulong(mask))


def _window_titled(title):
    for w in _windows():
        t = _call(w, "title")
        if t and _call(t, "UTF8String", ctypes.c_char_p) == title.encode():
            return w
    return None


def make_backdrop(title):
    """Turn this process's window `title` into desktop decoration: just above the wallpaper, under the desktop icons and every app window; clicks pass through; on every Space, out of Cmd-Tab and Mission Control; no shadow."""
    if sys.platform != "darwin":
        return
    w = _window_titled(title)
    if not w:
        return
    cg = ctypes.cdll.LoadLibrary(ctypes.util.find_library("CoreGraphics"))
    cg.CGWindowLevelForKey.restype = ctypes.c_int32
    level = cg.CGWindowLevelForKey(ctypes.c_int32(2)) + 1  # kCGDesktopWindowLevelKey, + 1
    _call(w, "setLevel:", None, ctypes.c_long(level))
    _call(w, "setIgnoresMouseEvents:", None, ctypes.c_bool(True))
    _call(w, "setHasShadow:", None, ctypes.c_bool(False))
    # CanJoinAllSpaces | Stationary | IgnoresCycle
    _call(w, "setCollectionBehavior:", None, ctypes.c_ulong(1 | 16 | 64))


GRID_CELLS = 30  # the usable screen is GRID_CELLS x GRID_CELLS cells; windows snap to them


class GridSnap:
    """Keeps a window on the screen grid: once a move / resize ends, its edges go to the nearest grid lines. Ended: no Configure for QUIET ms, no mouse button held, and macOS no longer in a live resize (three-finger drag holds no button). Dragging is free: macOS resize increments made left-edge drags oscillate (the origin and width stepping against Tk's own frame updates). The size keeps at least the window's minsize (rounded up to whole cells), and the window stays on the screen. resize=False: only the position snaps (the size follows the content). resize=True: after the first snap the content no longer sizes the window (pack_propagate off): a widget's text changing width mid-drag made Tk set the window's frame again from its stale origin, and a left-edge drag sent the right edge running."""
    QUIET = 300

    def __init__(self, root, resize=True):
        self.root, self.resize, self.job = root, resize, None
        root.bind("<Configure>", self.changed, add="+")
        root.after(300, self.first)  # a restored or first geometry onto the grid

    def first(self):
        self.snap()
        if self.resize and self.root.winfo_exists():
            self.root.pack_propagate(False)
            self.root.grid_propagate(False)

    def changed(self, e):
        if e.widget is self.root:
            if self.job is not None:
                self.root.after_cancel(self.job)
            self.job = self.root.after(self.QUIET, self.wait)

    def wait(self):
        if mouse_down() or live_resize():  # still dragging
            self.job = self.root.after(100, self.wait)
            return
        self.job = None
        self.snap()

    def snap(self):
        r = self.root
        if not r.winfo_exists() or not r.winfo_ismapped():
            return
        left, top, sw, sh = screen_area(r)
        cw, ch = sw / GRID_CELLS, sh / GRID_CELLS
        title = r.winfo_rooty() - r.winfo_y()  # title bar: the grid holds whole windows
        x, y, w, h = r.winfo_x(), r.winfo_y(), r.winfo_width(), r.winfo_height() + title
        if self.resize:
            min_w, min_h = r.minsize()
            gw = min(GRID_CELLS, max(1, round(w / cw), math.ceil(min_w / cw - 1e-9)))
            gh = min(GRID_CELLS, max(1, round(h / ch), math.ceil((min_h + title) / ch - 1e-9)))
        else:
            gw, gh = math.ceil(w / cw - 1e-9), math.ceil(h / ch - 1e-9)
        gx = max(0, min(GRID_CELLS - gw, round((x - left) / cw)))
        gy = max(0, min(GRID_CELLS - gh, round((y - top) / ch)))
        x0, y0 = round(left + gx * cw), round(top + gy * ch)
        if self.resize:
            nw, nh = round(left + (gx + gw) * cw) - x0, round(top + (gy + gh) * ch) - y0 - title
            if (x0, y0, nw, nh) != (x, y, r.winfo_width(), r.winfo_height()):
                r.geometry(f"{nw}x{nh}+{x0}+{y0}")
        elif (x0, y0) != (x, y):
            r.geometry(f"+{x0}+{y0}")


def key_window_number():
    """Window-server number of this process's key (focused) window, or None."""
    if sys.platform != "darwin":
        return None
    w = _call(_app(), "keyWindow")
    return _call(w, "windowNumber", ctypes.c_long) if w else None


def _normal(ws):
    """The windows at the normal level (not the session's grid backdrop, below every app)."""
    return [w for w in ws if _call(w, "level", ctypes.c_long) == 0]


def window_number():
    """Window-server number of this process's first visible normal-level window (the widget's, the controller's), or None."""
    if sys.platform != "darwin":
        return None
    ws = _normal(_windows())
    return _call(ws[0], "windowNumber", ctypes.c_long) if ws else None


def order_front():
    """Put this process's visible windows in front of every window, without activating it."""
    if sys.platform == "darwin":
        for w in _windows():
            _call(w, "orderFrontRegardless", None)


def come_forward():
    """Put this process's windows in front of every other window (the controller included) and ask to be activated: for a widget the user just opened. Since macOS 14 a process can't take activation for itself while another app is active (the request is ignored), so the window is ordered in front without it (orderFrontRegardless), and the session, the active app when the user opened the widget, hands activation over (activate_pid). Its activation then raises the other session windows directly below it (raise_all)."""
    if sys.platform != "darwin":
        return
    for w in _windows():
        _call(w, "orderFrontRegardless", None)
    _call(_app(), "activateIgnoringOtherApps:", None, ctypes.c_bool(True))  # works before macOS 14
    for w in _windows():
        _call(w, "makeKeyWindow", None)


def activate_pid(pid):
    """Activate another process (a widget the user just opened), its windows in front. Works from the active app: the session yields its activation to the widget."""
    if sys.platform != "darwin" or not pid:
        return
    cls = _objc.objc_getClass(b"NSRunningApplication")
    app = _call(cls, "runningApplicationWithProcessIdentifier:", ctypes.c_void_p, ctypes.c_int(pid))
    if app:
        # NSApplicationActivateAllWindows (1) | NSApplicationActivateIgnoringOtherApps (2)
        _call(app, "activateWithOptions:", ctypes.c_bool, ctypes.c_ulong(3))


def raise_windows(below=None):
    """Bring this process's visible windows in front of other apps' windows without activating the process. below: a window number (any process) to place them directly under, so the window the user just activated stays on top."""
    if sys.platform != "darwin":
        return
    for w in _normal(_windows()):
        if below:
            _call(w, "orderWindow:relativeTo:", None, ctypes.c_long(-1), ctypes.c_long(below))  # NSWindowBelow
        else:
            _call(w, "orderFrontRegardless", None)
