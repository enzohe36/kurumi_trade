"""Options panel: the option chain of an underlying (stock, ETF, index, or futures product), one expiration at a time: calls left, strikes in the middle, puts right.

- Top bar: link-group chip, symbol box for the underlying, the expiration ("SPY 12/08/2026 Tue 0d": option root, date with its year (as a contract spelled out: orders.option_label), weekday, days left; exp_label). The underlying's price is the spot button on the chain.
- Dragged onto a chart, options or trade panel, a call / put side gives it the option, and its link group follows (static/ui.js carry, session op drop; clicks act on release).
- Link group: a call or put side is one button (as a watchlist row): clicking it selects it, the group takes that option (charts chart it, trade panels open it, auto mid by default), and so does every ungrouped trade panel (none: nothing opens). An option from the group opens its underlying at its expiration, the option selected. Calls / puts light up only while hovered (as orders / portfolio rows); nothing stays highlighted; a plain symbol from the group (or typed) opens its chain with nothing selected, and the group takes it as it came (a contract, /MCLF7, stays that contract: the chain's own name, /MCL, would switch the group to the front contract). A symbol without options (from the group or typed) empties the chain: "no options", nothing of the last chain kept.
- Spot (the price line's button, in the money shading, P(T)): the underlying's own price; an index's own value is old while it isn't calculated (SPX outside 09:30-16:00 while its options trade overnight), so then the options' implied price (implied_spot: put-call parity at the strike where the call and put mids are closest; far expirations: the forward), shown with "~"; without one, the index's old value dim, and no P(T) or shading from it.
- Columns per side: vol, oi, P(T), bid, ask (calls), mirrored for puts (bid, ask, P(T), oi, vol). Missing values show "-", never 0 (open interest 0 is a real 0). A new panel (CELLS) holds the columns at SIDE_CHARS / STRIKE_CHARS, 1 char apart; a wider one widens them by the table rules (static/ui.js columns: gaps, the price columns (bid, ask, strike), others (none: vol, oi and P(T) are at their max), a char each in turn); what's left over is at the right edge.
- Quotes: only the strikes on screen, asked for again as it scrolls (a strike scrolled into view shows its last quote, dim once it is old, or "-", until its first one); an index whose value isn't calculated also the strikes next to its price, on screen or not (the implied price comes from them). The page owns the scrolling and its size: each open page says which strikes it shows (ev_see: the first and the count, again every few seconds; one not heard from for SEEN_KEEP s no longer counts), and the strikes any of them shows are quoted.
- P(T), per option (as thinkorswim's "Probability of Touching"): the probability the underlying trades at the strike before the expiration, from that option's own IV (tastytrade's "volatility"; a strike's call and put can differ). touch_prob: driftless lognormal, 2·N(-|ln(K/S)|/(σ√t)); S the underlying's price as on the spot button, t calendar time to the settlement (expires_at). A model value, not a market price: "-" without an IV or a price; dim with the rest when the quotes are old.
- Strikes descending, the largest at the top; a line at the underlying's price (its mark) between the strikes, with the price boxed on it as a button; in-the-money cells shaded. The chain opens centered on that line (every load: a new symbol or option, a restart, a refresh, a new expiration); the trackpad scrolls. Scrolled away, the price button stays at the top / bottom edge; clicking it centers the chain on the price again.
- Only standard chains (100 shares per contract) are shown: adjusted chains (after splits, special dividends) deliver something else and their prices mislead (left out without a note). Expirations that have stopped trading are left out (futures: their stop time; equity options: after 16:15 ET on the day, AM-settled ones from the day itself).
- Quotes: from the session every second (tastytrade's REST snapshot, as the trade panel and auto mid) for the rows on screen and the underlying. None for LATE s: the last values stay, dim (the problem itself is on the controller board).

The view, in parts: "cols" (the columns' widths and rules), "exps" (the contract box), "chain" (the expiration's strikes, the largest first, each with its call's and put's link symbol; sent when the chain or the expiration changes; gen: a new one opens centered on the price), "quotes" (every second, small: the spot and the cells of the strikes on screen).
"""
import math
import threading
import time
from datetime import date, datetime, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from .. import market, orders
from ..api import ApiError, access_token, why
from ..timing import LATE, PACE, Trouble, age
from .base import Panel
from .symbols import Box
from .table import column_max

CALLS = ["vol", "oi", "P(T)", "bid", "ask"]
PUTS = ["bid", "ask", "P(T)", "oi", "vol"]
SIDE_CHARS = {"vol": 6, "oi": 6, "P(T)": 4, "bid": 6, "ask": 6}  # a new panel's; P(T): "100%", "37%", "<1%"
SIDE_KIND = {"vol": "other", "oi": "other", "P(T)": "other", "bid": "price", "ask": "price"}
SIDE_TOP = {"vol": 6, "oi": 6, "P(T)": 4}  # the others' max (vol, oi: 999999 covers any one strike)
SIDE_MIN = {"vol": 3, "oi": 3, "P(T)": 3, "bid": 4, "ask": 4}
STRIKE_CHARS, STRIKE_MIN = 8, 5  # the strike (a price column): 8 chars in a new (11-cell) panel
SPOT_CHARS = 10  # the spot button's price: a longer one is cut with "…" (never rounded)
YEAR_S = 365.25 * 86400  # calendar time
ET = ZoneInfo("America/New_York")

MIN_ROWS = 7  # the least height in grid cells (the other list panels: 4)
DEFAULT_CELLS = (11, 14)  # a new panel's size in grid cells (cols, rows): the columns at SIDE_CHARS / STRIKE_CHARS, 1 char apart, fill it
TICK = 0.2        # s between looks at what changed (as the window's loop)
SEEN_KEEP = 10.0  # s a page's strikes on screen count without it saying so again (a closed page's are dropped)
SEEN_MAX = 200    # strikes a page can have on screen
PAGES_MAX = 8     # pages whose strikes are kept


def num(v):
    try:
        d = Decimal(str(v))
    except ArithmeticError:
        return None
    return d if d.is_finite() else None


def pos(v):
    d = num(v)
    return d if d is not None and d > 0 else None


def mid(q):
    """A quote's mid, or None unless it is two-sided (bid > 0, ask >= bid)."""
    bid, ask = pos((q or {}).get("bid")), pos((q or {}).get("ask"))
    return (bid + ask) / 2 if bid is not None and ask is not None and ask >= bid else None


def implied_spot(strikes, quotes):
    """The underlying price an expiration's options imply (put-call parity without carry: strike + call mid - put mid) at the strike where the call and put mids are closest; None if no strike has a two-sided call and put. For far expirations it is the forward price."""
    best = None
    for st in strikes:
        c, p = mid(quotes.get(st["call"])), mid(quotes.get(st["put"]))
        if c is None or p is None:
            continue
        if best is None or abs(c - p) < best[0]:
            best = (abs(c - p), st["strike"] + c - p)
    return None if best is None else best[1]


def strike_text(k):
    return f"{k.normalize():f}"


def open_expirations(exps, now=None):
    """The expirations still trading at now (aware datetime)."""
    now = now or datetime.now(timezone.utc)
    et = now.astimezone(ET)
    today = et.date().isoformat()
    out = []
    for e in exps:
        if e["stops"] is not None:
            ok = e["stops"] > now
        elif e["date"] != today:
            ok = e["date"] > today
        else:
            ok = e["settlement"] != "AM" and (et.hour, et.minute) < (16, 15)
        if ok:
            out.append(e)
    return out


def exp_key(e):
    return f"{e['date']} {e['root']}"


WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]  # (not %a: it follows the locale)


def exp_label(e, today, futures=False):
    """An expiration in the contract dropdown: option root, the date with its year (as a contract spelled out, orders.option_label), weekday, days left ("SPY 12/08/2026 Tue 0d"; the root tells SPXW from SPX, EW2 from ES)."""
    d = date.fromisoformat(e["date"])
    return f"{e['root']} {d:%m/%d/%Y} {WEEKDAYS[d.weekday()]} {(d - today).days}d"


CONTRACT_LABEL = "GOOGL 12/09/2027 Wed 374d"  # the contract box shows this in full: 25 chars, the longest a stock or index option's expiration gets (a 5-letter root with 3-digit days, LEAPS staying under 1000; 4-digit days come with roots of 4 at most, "NDX 12/20/2030 Fri 1461d"): static/panels/options.css w-contract


def link_of(strike, side, ch):
    """The link-group symbol of a chain row's call / put (orders.Instrument.link)."""
    return strike[side] if ch["kind"] == "Future Option" else strike[f"{side}_streamer"]


def expires_at(e):
    """When an expiration's settlement price is set: futures options at their stop time; equity and index options at 16:00 ET on the day (AM-settled: 9:30 ET, the opening prints)."""
    if e["stops"] is not None:
        return e["stops"]
    d = date.fromisoformat(e["date"])
    return datetime(d.year, d.month, d.day, *((9, 30) if e["settlement"] == "AM" else (16, 0)), tzinfo=ET)


def touch_prob(spot, strike, iv, years):
    """P(T): the probability the underlying trades at strike before expiration, driftless lognormal (reflection): 2·N(-|ln(K/S)| / (σ√t)), σ the implied volatility, t in years. None without a spot, an IV or time left."""
    if not spot or not iv or years <= 0:
        return None
    z = abs(math.log(float(strike) / float(spot))) / (float(iv) * math.sqrt(years))
    return min(1.0, math.erfc(z / math.sqrt(2)))  # 2·N(-z) = erfc(z/√2)


def pt_text(p):
    if p is None:
        return "-"
    return "<1%" if p < 0.005 else f"{p * 100:.0f}%"


def side_cells(q, inst, spot=None, strike=None, years=0):
    """Cell texts of one option (q: its market-data item or None), by column name. P(T) from the option's own IV (tastytrade's "volatility"), as thinkorswim's per-option column."""
    if not q:
        return {c: "-" for c in CALLS}
    bid, ask = pos(q.get("bid")), pos(q.get("ask"))
    oi, vol = num(q.get("open-interest")), num(q.get("volume"))
    pt = touch_prob(spot, strike, pos(q.get("volatility")), years) if spot and strike else None
    return {"bid": "-" if bid is None else f"{bid:.{inst.decimals(bid)}f}",
            "ask": "-" if ask is None else f"{ask:.{inst.decimals(ask)}f}", "P(T)": pt_text(pt),
            "oi": "-" if oi is None else f"{int(oi)}",
            "vol": "-" if vol is None else f"{int(vol)}"}


def atm_of(strikes, s):
    """Where the price line goes in strikes (the largest first): before the first strike at or under s (their count: under them all); None without a price."""
    if s is None:
        return None
    return next((i for i, st in enumerate(strikes) if st["strike"] <= s), len(strikes))


def columns():
    """The table's columns for the page (static/ui.js columns): calls, the strike, puts."""
    names = CALLS + ["strike"] + PUTS
    kinds = [SIDE_KIND[c] for c in CALLS] + ["price"] + [SIDE_KIND[c] for c in PUTS]
    return {"names": names, "side": len(CALLS), "kinds": kinds, "spot": SPOT_CHARS,
            "start": [SIDE_CHARS[c] for c in CALLS] + [STRIKE_CHARS] + [SIDE_CHARS[c] for c in PUTS],
            "mins": [SIDE_MIN[c] for c in CALLS] + [STRIKE_MIN] + [SIDE_MIN[c] for c in PUTS],
            "maxes": [column_max(k, SIDE_TOP.get(c)) for k, c in zip(kinds, names)]}


class Options(Panel):
    CELLS = DEFAULT_CELLS
    LEAST = (DEFAULT_CELLS[0], MIN_ROWS)  # never narrower than a new panel

    def fields(self):
        st = self.state
        self.exp = st.get("expiration")
        self.gen = 0               # the list shown: a new one (a chain loaded, an expiration picked) opens centered on the price
        self.seen = {}             # page -> (first strike on its screen, their count, when it said so), of list gen
        self.selected = None       # the selected option's link symbol (orders.Instrument.link)
        self.symbol = None         # the underlying shown (chain key: SPY, /ES)
        self.chain = None          # orders.chain() of it
        self.spot_inst = None      # the underlying's Instrument (its tick: the spot button's decimals)
        self.index_cal = None      # an index underlying's Calendar (when its value is calculated)
        self.loads = 0             # chain loads asked for: only the last one's result is shown
        self.quotes = {}
        self.got = {}              # symbol -> time.time() of its last quote
        self.ok_at = None          # time.time() of the last quotes
        self.stale = False         # the quotes are old: dim
        self.dirty = True
        self.chain_err = Trouble()

    def setup(self):
        self.fields()
        self.title(self.state.get("symbol") or "options")  # (the underlying, once its chain has loaded)
        self.put("cols", columns())
        self.box = Box(self, "box", self.state.get("symbol"), self.open_symbol)
        self.open_symbol(self.state.get("symbol") or "SPY")
        threading.Thread(target=self.keep_chain, daemon=True).start()
        self.after(TICK, self.tick)

    # ---- underlying / expiration ----
    def open_symbol(self, raw):
        """An underlying (its chain, nothing selected) or an option (its underlying's chain at its expiration, the option selected)."""
        raw = raw.strip().upper()
        self.loads += 1
        seq = self.loads
        self.box.pending(raw)

        def load():
            opt = orders.instrument(raw) if (raw.startswith(".") or orders.OCC.match(raw)
                                             or orders.fut_option(raw)) else None
            try:
                ch = orders.chain(opt.underlying if opt else raw)
            except LookupError:  # no options: the chain shown goes (none: "no options")
                return raw, None, None, None, None
            spot = None  # the underlying's tick (spot button): stocks / indexes need no lookup
            cal = None  # an index underlying's hours: when its own value is calculated
            if any(e["underlying_type"] == "Index" for e in ch["expirations"]):
                try:
                    cal = market.Calendar("index", market.load_holidays(access_token()),
                                          market.index_type(ch["underlying"]))
                except (LookupError, ValueError, TypeError):  # unknown: the options' implied price where there is one
                    cal = None
            if ch["kind"] == "Future Option":
                try:
                    spot = orders.instrument(ch["underlying"])  # front contract: the product's tick
                except LookupError:  # unknown: at least 2 decimals (show_price)
                    spot = None
            return raw, ch, opt, spot, cal

        def work():
            try:
                got = self.until_answered(load, lambda: seq == self.loads, "chain", f"options {raw}")
            except Exception as e:
                got = (raw, e, None, None, None)
            if got is not None:
                self.call(lambda: self.loaded(seq, *got))
        threading.Thread(target=work, daemon=True).start()

    def loaded(self, seq, raw, res, opt, spot, cal):
        """A chain load's result (or why it failed), unless a later one was asked for."""
        if seq != self.loads:
            return
        if isinstance(res, Exception):
            self.box.failed(res.reasons() if isinstance(res, ApiError) else str(res))
        elif res is None:
            self.show_none(raw)
        else:
            self.index_cal = cal
            self.show_chain(raw, res, opt, spot)

    def show_chain(self, raw, ch, opt=None, spot=None):
        self.chain, self.symbol, self.quotes, self.got = ch, ch["underlying"], {}, {}
        self.spot_inst = spot if ch["kind"] == "Future Option" else orders.Instrument("Equity", "")
        self.box.show(ch["underlying"])
        self.title(ch["underlying"])  # the panel's title: just the symbol
        if opt is not None:
            self.exp = opt.expiration
        exps = open_expirations(ch["expirations"])
        if not any(exp_key(e) == self.exp for e in exps):
            self.exp = exp_key(exps[0]) if exps else None
        self.set_exp(self.exp)
        self.selected = opt.link if opt is not None and self.exp == opt.expiration else None
        # the symbol as it came (a contract, /MCLF7, stays one: the chain's own name, /MCL, sent back would switch the group to the front contract); an option not shown: its underlying
        self.link.report(symbol=self.selected or (ch["underlying"] if opt else raw), expiration=self.exp)

    def show_none(self, raw):
        """A symbol without options: nothing of the chain before stays."""
        self.chain, self.symbol, self.selected, self.quotes, self.got = None, raw, None, {}, {}
        self.box.show(raw)
        self.title(raw)
        self.dirty = True
        self.link.report(symbol=raw)

    def select(self, sym):
        """A call / put clicked: selected here, and the link group takes it."""
        if sym != self.selected:
            self.selected = sym
            self.dirty = True
            self.link.report(symbol=sym, expiration=self.exp)

    def trade(self, symbol):
        """A call / put click: every ungrouped trade panel takes the contract, default form (none: nothing opens)."""
        self.pick(symbol, sync=False, trade=True, free=True)

    def expiration(self):
        if not self.chain:
            return None
        return next((e for e in self.chain["expirations"] if exp_key(e) == self.exp), None)

    def pick_exp(self, key):
        self.set_exp(key)
        self.link.report(expiration=key)

    def set_exp(self, key):
        self.exp, self.seen = key, {}
        self.gen += 1  # the page centers it on the price again
        self.dirty = True

    def keep_chain(self):
        """Have the chain shown read again once it is old (new strikes are listed during the day); a newer one is shown by renew_chain (thread)."""
        while True:
            time.sleep(PACE)
            if self.closed:
                return
            old, sym = self.chain, self.symbol
            if old is None:
                continue
            try:
                ch = orders.chain(sym)
                self.chain_err.set(None)
            except Exception as e:  # (the one shown stays)
                self.chain_err.set(why(e))
                continue
            if ch is not old and self.chain is old:
                self.call(lambda old=old, ch=ch: self.chain is old and self.renew_chain(ch))

    def renew_chain(self, ch):
        """The same underlying's chain, read again: the rows on screen stay where they are (the page keeps its own in place the same way: by the strikes above its first)."""
        e = self.expiration()
        self.chain = ch
        new = self.expiration()
        if e and new and e["strikes"]:
            old = e["strikes"][::-1]
            for page, (first, count, at) in list(self.seen.items()):
                row = old[min(first, len(old) - 1)]["strike"]
                before = [sum(s["strike"] > row for s in x["strikes"]) for x in (e, new)]
                self.seen[page] = (max(0, first + before[1] - before[0]), count, at)
        self.dirty = True

    def refresh_choices(self):
        if not self.chain:
            self.put("exps", {"choices": [], "value": None})
            return
        today = datetime.now(ET).date()
        fut = self.chain["kind"] == "Future Option"
        exps = open_expirations(self.chain["expirations"])
        choices = [[exp_key(e), exp_label(e, today, fut)] for e in exps]
        if exps and self.exp not in [k for k, _ in choices]:  # this one stopped trading
            self.set_exp(exp_key(exps[0]))
            self.link.report(expiration=self.exp)
        self.put("exps", {"choices": choices, "value": self.exp})

    # ---- data ----
    def under_price(self, e):
        q = self.quotes.get(e["underlying"])
        if not q:
            return None
        return pos(q.get("mark")) or pos(q.get("last"))

    def spot(self, e):
        """(price, how): the chain's reference price. "own": the underlying's price; an index while its value isn't calculated (outside its hours, e.g. SPX overnight while its options trade): "implied", the options' price (implied_spot), or "old", its last value when they give none (drawn dim, no P(T) or in the money shading from it)."""
        own = self.under_price(e)
        if e["underlying_type"] != "Index":
            return own, "own"
        cal = self.index_cal
        if cal is not None and cal.session_at(int(time.time() * 1000)):
            return own, "own"
        imp = implied_spot(e["strikes"], self.quotes)
        if imp is not None:
            return imp, "implied"
        return own, "old" if own is not None else None

    # ---- the view ----
    def on_screen(self, strikes):
        """The strikes the open pages show (each its first and count), in list order."""
        now = time.time()
        self.seen = {p: v for p, v in self.seen.items() if 0 <= now - v[2] <= SEEN_KEEP}
        idx = sorted({i for first, count, _ in self.seen.values() for i in range(first, min(first + count, len(strikes)))})
        return [strikes[i] for i in idx]

    def draw(self):
        e = self.expiration()
        if e is None:
            self.link.want_quotes({})
            word = ("no open expirations" if self.chain is not None
                    else "no options" if self.symbol is not None else None)
            self.put("chain", {"gen": self.gen, "strikes": [], "empty": word})
            self.put("quotes", {"gen": self.gen, "rows": {}})
            return
        inst = orders.Instrument(self.chain["kind"], "", ticks=e["ticks"])
        s, how = self.spot(e)
        stext = ("~" if how == "implied" else "") + orders.show_price(s, self.spot_inst)
        live = None if how == "old" else s  # P(T) and the in the money shading: not from an old value
        years = (expires_at(e) - datetime.now(timezone.utc)).total_seconds() / YEAR_S
        strikes = e["strikes"][::-1]  # the largest at the top
        atm = atm_of(strikes, s)  # the price line: between the strikes above / below it
        kind = orders.QUOTE_KIND[self.chain["kind"]]
        shown = self.on_screen(strikes)  # only the rows on screen are quoted
        if how in ("implied", "old") and atm is not None:  # an index not calculated: its price comes from the strikes next to it, on screen or not
            shown = shown + strikes[max(0, atm - 1):atm + 1]
        syms = list(dict.fromkeys(st[k] for st in shown for k in ("call", "put")))
        if not syms and atm is None:  # price unknown yet: the middle strikes
            m = len(strikes) // 2
            syms = [st[k] for st in strikes[max(0, m - 10):m + 10] for k in ("call", "put")]
        want = {orders.QUOTE_KIND[e["underlying_type"]]: [e["underlying"]]}
        want.setdefault(kind, []).extend(syms)
        self.link.want_quotes(want)
        self.put("chain", {"gen": self.gen, "empty": None,
                           "strikes": [[strike_text(st["strike"]), link_of(st, "call", self.chain),
                                        link_of(st, "put", self.chain)] for st in strikes]})
        rows = {}
        for st in shown:
            cells, old = [], False
            for side, names in (("call", CALLS), ("put", PUTS)):
                c = side_cells(self.quotes.get(st[side]), inst, live, st["strike"], years)
                cells += [c[n] for n in names]
                old = old or st[side] in self.quotes and age(self.got.get(st[side], 0)) > LATE
            rows[strike_text(st["strike"])] = cells + [1] if old else cells  # (old: a quote from before it was scrolled away, dim until its next)
        # itm: the shading counts (not from an old value): calls under the line, puts over it; eq: the strike right under the line is at the price itself, in the money on neither side
        # settled: a price the list can be centered on for good. The underlying's own: at once. An implied one: once the strikes on both sides of its line have current two-sided quotes (what the estimate is made of), so it came from the strikes it lies between (an estimate from strikes far away moves when those come). An old value: never
        near = [st[k] for st in (strikes[max(0, atm - 1):atm + 1] if atm is not None else []) for k in ("call", "put")]
        settled = how == "own" or how == "implied" and bool(near) and all(mid(self.quotes.get(c)) is not None and age(self.got.get(c, 0)) <= LATE for c in near)
        self.put("quotes", {"gen": self.gen, "spot": stext, "atm": atm, "settled": settled, "itm": live is not None,
                            "eq": atm is not None and atm < len(strikes) and strikes[atm]["strike"] == s,
                            "dim": how == "old" or self.stale, "stale": self.stale, "rows": rows})

    # ---- from the page ----
    def ev_see(self, m):
        """The strikes on a page's screen: the first (in the list, the largest strike 0) and their count."""
        try:
            first, count, page = int(m.get("first")), int(m.get("count")), str(m.get("c"))[:40]
        except (TypeError, ValueError):
            return
        if m.get("gen") != self.gen or first < 0 or (page not in self.seen and len(self.seen) >= PAGES_MAX):
            return
        was = self.seen.get(page)
        self.seen[page] = (first, max(0, min(count, SEEN_MAX)), time.time())
        if not was or was[:2] != self.seen[page][:2]:
            self.draw()  # at once: what is kept of their quotes, and they are asked for

    def ev_exp(self, m):
        """An expiration picked in the contract box."""
        key = m.get("key")
        if self.chain and key != self.exp and any(exp_key(e) == key for e in open_expirations(self.chain["expirations"])):
            self.pick_exp(key)
            self.show()

    def ev_opt(self, m):
        """A call / put clicked: the whole side is one button (as a watchlist row): selected here, the link group takes the contract, and every ungrouped trade panel (auto mid by default)."""
        e, sym = self.expiration(), m.get("s")
        if e and any(sym == link_of(st, side, self.chain) for st in e["strikes"] for side in ("call", "put")):
            self.select(sym)
            self.trade(sym)

    # ---- main session ----
    def on_session(self, m):
        op = m.get("op")
        if op == "set":
            if m.get("symbol"):
                self.open_symbol(m["symbol"])
        elif op == "quotes":
            now = time.time()
            new, self.ok_at = {**self.quotes, **m["items"]}, now
            self.got.update(dict.fromkeys(m["items"], now))
            self.quotes, self.dirty = new, True  # (unchanged ones too: an old row's is new again)

    def show(self):
        self.dirty = False
        self.refresh_choices()
        self.draw()

    def tick(self):
        err = self.chain_err.text()
        self.link.health("renew", f"option chain {self.symbol}: {err}" if err else None)
        if self.ok_at:
            stale = bool(self.link.quoted) and age(self.ok_at) > LATE
            if stale != self.stale:  # old quotes: dim (the board says why)
                self.stale, self.dirty = stale, True
        if self.dirty:
            self.show()
        self.after(TICK, self.tick)


PANEL = Options
