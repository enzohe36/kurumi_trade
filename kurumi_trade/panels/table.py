"""Table columns: what a panel says about them. The page lays them out (static/ui.js columns: from their least widths, a char at a time per level, cycling: every gap, every price column, the symbol column, every other column; each up to its max)."""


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


# table columns (static/ui.js columns): from their least widths (a window at its least width, the default), a char at a time per level, in this order, cycling: every gap between columns, every price column, the symbol column, every other column; each up to its max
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
