"""Instruments and trading calendar: symbol resolution, asset kind, tick size, sessions."""
import re
import urllib.parse
import threading
from datetime import datetime, timedelta
from decimal import Decimal
from functools import lru_cache
from zoneinfo import ZoneInfo

from .api import ApiError, reads, request
from .timing import KEEP, age

NY = ZoneInfo("America/New_York")
_futures = {}        # product code -> (when it was asked for, [contract item])
_futures_lock = threading.Lock()
CODES = 20           # product codes per request: the answer lists every contract of each, and with 65 codes it never came within LATE s (measured: 20 in 1.3 s, 50 in 1.9 s)


def clear_futures():
    """Forget the listed contracts (a refresh)."""
    with _futures_lock:
        _futures.clear()


def futures_contracts(codes, access):
    """Every listed contract of these futures product codes (NNQ, MES, ...): code -> [contract item]. The codes not already known are fetched together, CODES per request, and each is kept for KEEP s, so a watchlist's futures roots don't cost a round trip each, and a roll shows within that time. A request that fails raises; what came before it is kept, so the next try asks only for the rest."""
    codes = [str(c).upper() for c in codes]
    with _futures_lock:
        out = {c: got[1] for c in codes if (got := _futures.get(c)) and age(got[0]) < KEEP}
    todo = [c for c in codes if c not in out]
    todo = sorted(set(todo))
    for i in range(0, len(todo), CODES):
        part = todo[i:i + CODES]
        path = "/instruments/futures?" + "&".join(f"product-code[]={c}" for c in part)
        items = request("GET", path, access)["data"]["items"]
        at = reads.at(path)
        fresh = {c: [] for c in part}
        for it in items:
            fresh.setdefault(it.get("product-code"), []).append(it)
        with _futures_lock:
            for c in part:  # (a code the reply didn't mention has none listed: remember that too)
                _futures[c] = (at, fresh[c])
        out.update({c: fresh[c] for c in part})
    return {c: out.get(c, []) for c in codes}


def pick_contract(items):
    """The front contract of one product's listed contracts: tastytrade's active month, else the nearest expiration still trading. None if there is none."""
    return (next((f for f in items if f.get("active-month")), None)
            or min((f for f in items if not f.get("is-closing-only")),
                   key=lambda f: f["expiration-date"], default=None))


def futures_contract(sym, access):
    """A typed futures symbol -> its tastytrade contract item (symbol, streamer-symbol, tick-size, ...). Root /NNQ: the front contract; /NNQZ6, /NNQZ26 or /NNQZ26:XCME (the feed's year and exchange): that contract. Product listings are cached (futures_contracts). LookupError if nothing is listed. Callers that want the tick size as well as the streamer symbol should use this rather than resolve_symbol, which throws the rest of the item away."""
    sym = sym.strip().upper().split(":")[0]  # the feed's /MNQZ26:XCME: its exchange suffix off
    m, pick = FUT_ROOT.match(sym), None
    if m:  # it reads as a contract: tastytrade's /MBTZ6 or the feed's /MBTZ26, among its product's listed ones (looked for first: its listing is usually known already, and asking for "MBTZ6" as a product was a request per contract for nothing)
        listed = futures_contracts([m.group(1)], access)[m.group(1)]
        pick = next((f for f in listed if sym in (f["symbol"], f["streamer-symbol"].split(":")[0])), None)
    if pick is None:
        items = futures_contracts([sym[1:]], access).get(sym[1:]) or []
        if items:  # a bare root
            pick = pick_contract(items)
        else:      # not under a product code: ask by symbol
            items = request("GET", f"/instruments/futures?symbol[]={sym}", access)["data"]["items"]
            pick = items[0] if items else None
    if not pick:
        raise LookupError(f"no futures contract found for {sym}")
    return pick


def resolve_symbol(sym, access):
    """Typed symbol -> dxfeed streamer symbol.
    Futures root /NNQ -> front contract /NNQZ26:XCME; contract /NNQZ6 -> /NNQZ26:XCME; crypto BTC/USD -> BTC/USD:CXTALP (a listed pair: BRK/A is a stock); symbols with ':' and everything else pass through."""
    if ":" in sym:
        return sym
    if "/" in sym[1:] and not sym.startswith("/"):
        return sym + ":CXTALP" if is_crypto(sym, access) else sym
    if not sym.startswith("/"):
        return sym
    return futures_contract(sym, access)["streamer-symbol"]


def is_crypto(sym, access):
    """Whether tastytrade lists sym (BTC/USD, SHIB/USD:CXTALP) as a cryptocurrency. A slash alone doesn't say: share classes have one too (BRK/A, BRK/B). Network / server errors raise."""
    pair = sym.split(":")[0].upper()
    try:
        request("GET", f"/instruments/cryptocurrencies/{urllib.parse.quote(pair, safe='')}", access)
        return True
    except ApiError as e:
        if not e.definite:  # no answer: neither, ask again next time
            raise
        return False


def symbol_kind(sym, access):
    """future | option | crypto | index | equity. Raises LookupError for unknown symbols."""
    if sym.startswith("/"):
        return "future"
    if sym.startswith("."):
        return "option"
    if sym.endswith(":CXTALP") or ("/" in sym and is_crypto(sym, access)):
        return "crypto"
    try:  # (BRK/A: a stock with a slash; the slash goes in the path encoded)
        d = request("GET", f"/instruments/equities/{urllib.parse.quote(sym, safe='')}", access)["data"]
    except ApiError as e:
        if not e.definite:  # no answer (server error): not "unknown"
            raise
        raise LookupError(f"unknown symbol {sym}") from None
    return "index" if d.get("is-index") else "equity"


FUT_ROOT = re.compile(r"^/([A-Z0-9]+?)[FGHJKMNQUVXZ]\d{1,2}(:|$)")  # /6JZ26:XCME -> 6J


def tick_size(sym, kind, access):
    """The listed tick size (Decimal) of futures and crypto; None for everything else (stocks: 0.01, below $1 0.0001) and when not listed."""
    try:
        if kind == "future" and (m := FUT_ROOT.match(sym)):
            items = futures_contracts([m.group(1)], access)[m.group(1).upper()]  # memoized
            tick = items[0]["tick-size"]
        elif kind == "crypto":
            pair = sym.split(":")[0].replace("/", "%2F")  # BTC/USD:CXTALP -> BTC%2FUSD
            tick = request("GET", f"/instruments/cryptocurrencies/{pair}", access)["data"]["tick-size"]
        else:
            return None
        return Decimal(tick)
    except ApiError as e:
        if not e.definite:  # no answer: not "unknown"
            raise
        return None
    except (LookupError, ArithmeticError):
        return None


def price_decimals(price, tick_dec, kind):
    """Decimals shown for a price: the tick size when known; else 2, more below $1
    (sub-dollar stocks tick in 0.0001; the crypto rule is only a fallback)."""
    if tick_dec is not None:
        return tick_dec
    p = abs(price or 0)
    if kind == "crypto":
        return 2 if p >= 100 else 4 if p >= 1 else 6
    return 2 if p >= 1 else 4


def load_holidays(access):
    """Equity + CME holiday / half-day lists (asked for together: a chart waits for both)."""
    got = {}

    def read(name, path):
        try:
            got[name] = request("GET", path, access)["data"]
        except Exception as e:
            got[name] = e
    t = threading.Thread(target=read, args=("cme", "/market-time/futures/holidays/CME"), daemon=True)
    t.start()
    read("equity", "/market-time/equities/holidays")
    t.join()
    for v in got.values():
        if isinstance(v, Exception):
            raise v
    return {"equity": got["equity"], "cme": got["cme"]}


# Trading hours for bar filling (CLAUDE.md, Style): one row per product type, one set of blocks per date type, each covering the widest hours any product of the type trades in (slight overfilling is accepted, underfilling isn't). Blocks: (open "HH:MM", days before the trade date it opens, close "HH:MM"), New York time. Checked 12/2026 against the feed (1h bars since 03/2026, 15m / 5m since 09/2026) and the exchanges' calendars (CME, Cboe, NYSE, Nasdaq).
HOURS = {
    #                  trading day                                 half day                                  holiday
    "stock":          ((("20:00", 1, "20:00"),),                    (("20:00", 1, "17:00"),),                  ()),
    "opt_1600":       ((("09:30", 0, "16:00"),),                    (("09:30", 0, "13:00"),),                  ()),
    "opt_1615":       ((("09:30", 0, "16:15"),),                    (("09:30", 0, "13:15"),),                  ()),
    "opt_extended":   ((("07:30", 0, "09:25"), ("09:30", 0, "16:15")), (("07:30", 0, "09:25"), ("09:30", 0, "13:15")), ()),
    "opt_overnight":  ((("20:15", 1, "09:25"), ("09:30", 0, "17:00")), (("20:15", 1, "09:25"), ("09:30", 0, "13:15")),
                       (("20:15", 1, "11:30"),)),
    "stock_index":    ((("09:30", 0, "16:00"),),                    (("09:30", 0, "13:00"),),                  ()),
    "vol_index":      ((("03:15", 0, "09:25"), ("09:30", 0, "16:15")), (("03:15", 0, "09:25"), ("09:30", 0, "13:15")),
                       (("03:15", 0, "11:30"),)),
    "cur_index":      ((("08:00", 0, "17:15"),),                    (("08:00", 0, "14:15"),),                  ()),
    "fut_eqrates":    ((("18:00", 1, "17:00"),),                    (("18:00", 1, "13:15"),),                  (("18:00", 1, "13:00"),)),
    "fut_vix":        ((("18:00", 1, "17:00"),),                    (("18:00", 1, "13:15"),),                  (("18:00", 1, "11:30"),)),
    "fut_energy_metals": ((("18:00", 1, "17:00"),),                 (("18:00", 1, "14:45"),),                  (("18:00", 1, "14:30"),)),
    "fut_fx":         ((("18:00", 1, "17:00"),),                    (("18:00", 1, "14:45"),),                  (("18:00", 1, "17:00"),)),
    "fut_grains":     ((("20:00", 1, "08:45"), ("09:30", 0, "14:20")), (("20:00", 1, "08:45"), ("09:30", 0, "13:05")), ()),
    "fut_livestock":  ((("09:30", 0, "14:05"),),                    (("09:30", 0, "13:15"),),                  ()),
}
ALWAYS = ("fut_247", "crypto")  # CME 24/7 futures: closed Mon-Fri 17:00-17:02 and Sat 03:00-05:00; coins: never
DEFAULT_HOURS = {"equity": "stock", "option": "opt_1615", "index": "stock_index", "future": "fut_eqrates",
                 "crypto": "crypto"}
INDEX_TYPE = {"VIX": "vol_index", **{s: "cur_index" for s in ("XDB", "XDC", "XDE", "XDN")}}
FUTURE_TYPE = {"VX": "fut_vix", "VXM": "fut_vix", "LE": "fut_livestock", "HE": "fut_livestock",
               "1OZ": "fut_247", "SIC": "fut_247"}
SECTOR_TYPE = {"Equity Index": "fut_eqrates", "Interest Rates": "fut_eqrates", "Energy": "fut_energy_metals",
               "Metals": "fut_energy_metals", "FX": "fut_fx", "Agriculture": "fut_grains", "Cryptocurrencies": "fut_247"}


def future_product(symbol):
    """/ESZ26:XCME, /ESZ6, /ES -> ES."""
    s = str(symbol).upper()
    s = s[1:7].rstrip() if s.startswith("./") else s.split()[0]  # a futures option: its future (chars 1-6)
    m = FUT_ROOT.match(s)
    return m.group(1) if m else s.lstrip("/").split(":")[0] or None


def index_type(symbol):
    """An index's row of HOURS."""
    return INDEX_TYPE.get(str(symbol).strip().upper().split(":")[0], "stock_index")


def future_type(symbol, access):
    """A futures product's row of HOURS: a stored symbol, else its sector (tastytrade's listing, cached), else the default futures row."""
    code = future_product(symbol)
    if code in FUTURE_TYPE:
        return FUTURE_TYPE[code]
    items = futures_contracts([code], access).get(code) or [] if code else []
    sector = next(((it.get("future-product") or {}).get("market-sector") for it in items), None)
    return SECTOR_TYPE.get(sector, "fut_eqrates")


def contract_stop(item):
    """A futures contract item's end of trading (ms): the earlier of stops-trading-at and expires-at, None if neither is given."""
    ts = [datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp() for v in
          (item.get("stops-trading-at"), item.get("expires-at")) if v]
    return int(min(ts) * 1000) if ts else None


def hours_of(sym, kind, access, opt=None):
    """(row of HOURS, stop ms or None) for a resolved symbol of kind (symbol_kind), or for an option's Instrument opt (orders.option_instrument). Network: on a worker thread."""
    if opt is not None:
        stop = int(opt.stops.timestamp() * 1000) if opt.stops else None
        if opt.type == "Future Option":
            return future_type(opt.underlying, access), stop
        from .orders import option_hours
        return option_hours(opt), stop
    if kind == "future":
        try:
            stop = contract_stop(futures_contract(sym, access))
        except LookupError:
            stop = None
        return future_type(sym, access), stop
    if kind == "index":
        return index_type(sym), None
    return DEFAULT_HOURS.get(kind, "stock"), None


def _hm(x):
    return tuple(map(int, x.split(":")))


class Calendar:
    """The trading hours a symbol's bars are filled in: blocks of its HOURS row per trade date D. Date types from tastytrade's two calendars: closed (a stock market holiday that is also a CME holiday; futures: any CME holiday), holiday (a stock market holiday that is a CME half day: Monday holidays, Thanksgiving, Juneteenth, July 3), half day (stock market half day; futures: a CME half day that isn't a stock market holiday), else a trading day; weekends have none. kind (equity, index, option, future, crypto) also gives the stock market's regular session (shading, earnings). stop: ms after which nothing is filled (the contract stops trading)."""

    def __init__(self, kind, holidays, hours=None, stop=None):
        self.kind, self.stop = kind, stop
        self.hours = hours or DEFAULT_HOURS[kind]
        self.set_holidays(holidays)

    def set_holidays(self, h):
        """The holiday lists (load_holidays); returns whether they changed."""
        if h == getattr(self, "holidays", None):
            return False
        self.holidays = h
        self.eq_hol, self.eq_half = set(h["equity"]["market-holidays"]), set(h["equity"]["market-half-days"])
        self.fu_hol, self.fu_half = set(h["cme"]["market-holidays"]), set(h["cme"]["market-half-days"])
        Calendar.regular.cache_clear()
        Calendar.sessions.cache_clear()
        return True

    @staticmethod
    def _ms(d, hh, mm, days=0):
        d = d + timedelta(days=days)
        return int(datetime(d.year, d.month, d.day, hh, mm, tzinfo=NY).timestamp() * 1000)

    def eq_trading(self, d):
        return d.weekday() < 5 and d.isoformat() not in self.eq_hol

    @lru_cache(maxsize=4096)
    def regular(self, d):
        """(open, close) ms of the equity regular session on date d, or None."""
        if not self.eq_trading(d):
            return None
        return self._ms(d, 9, 30), self._ms(d, 13, 0) if d.isoformat() in self.eq_half else self._ms(d, 16, 0)

    def day_type(self, d):
        """"trading", "half", "holiday", "closed" or None (weekend) for trade date d."""
        if d.weekday() >= 5:
            return None
        k = d.isoformat()
        if self.hours.startswith("fut_"):
            if k in self.fu_hol:
                return "closed"
            if k in self.fu_half:
                return "holiday" if k in self.eq_hol else "half"
            return "trading"
        if k in self.eq_hol:
            return "closed" if k in self.fu_hol else "holiday"
        return "half" if k in self.eq_half else "trading"

    @lru_cache(maxsize=4096)
    def sessions(self, d):
        """((start, end), ...) ms of the blocks that belong to trade date d."""
        if self.hours == "crypto":
            return ((self._ms(d, 0, 0), self._ms(d, 0, 0, 1)),)
        if self.hours == "fut_247":  # Sat 05:00 -> Mon 17:00, then 17:02 -> 17:00 daily, Fri 17:02 -> Sat 03:00
            wd = d.weekday()
            if wd == 6:
                return ()
            if wd == 5:
                return ((self._ms(d, 17, 2, -1), self._ms(d, 3, 0)),)
            return ((self._ms(d, 5, 0, -2) if wd == 0 else self._ms(d, 17, 2, -1), self._ms(d, 17, 0)),)
        dt = self.day_type(d)
        if dt in (None, "closed"):
            return ()
        blocks = HOURS[self.hours][("trading", "half", "holiday").index(dt)]
        return tuple((self._ms(d, *_hm(o), -back), self._ms(d, *_hm(c))) for o, back, c in blocks)

    def _near(self, t):
        d = datetime.fromtimestamp(t / 1000, NY).date()
        return [b for k in range(-1, 3) for b in self.sessions(d + timedelta(days=k))]

    def session_at(self, t):
        """(start, end) ms of the block open at t, or None."""
        if self.stop is not None and t >= self.stop:
            return None
        return next(((s, e) for s, e in self._near(t) if s <= t < e), None)

    def in_session(self, t, pmin):
        """True if the bar [t, t + pmin) overlaps a block (and starts before the stop)."""
        if self.stop is not None and t >= self.stop:
            return False
        end = t + pmin * 60_000
        return any(s < end and e > t for s, e in self._near(t))

    def keeps(self, t, pmin):
        """An index value's bar is kept: it overlaps a block, or starts exactly at a block's end (the closing value); outside them the feed only re-sends the close."""
        return self.in_session(t, pmin) or any(e == t for _, e in self._near(t))


def coming_regular_day(cal, now_ms):
    """The trade date of the regular session now open, or else the next one to open (before today's open: today's; after its close: the next trading day's)."""
    d = datetime.fromtimestamp(now_ms / 1000, NY).date()
    r = cal.regular(d)
    if r and now_ms < r[1]:
        return d
    d += timedelta(days=1)
    while not cal.eq_trading(d):
        d += timedelta(days=1)
    return d


def last_session_before(report_date, time_of_day, cal):
    """The trade dates that can be the last regular session before an earnings report (date "YYYY-MM-DD"; "AMC": that day's session (the last trading day on or before it); "BMO": the trading day before it; unknown time: either). Empty if the date is missing / bad."""
    try:
        d = datetime.fromisoformat(report_date).date()
    except (TypeError, ValueError):
        return []

    def last_trading(day):
        while not cal.eq_trading(day):
            day -= timedelta(days=1)
        return day
    amc, bmo = last_trading(d), last_trading(d - timedelta(days=1))
    return {"AMC": [amc], "BMO": [bmo]}.get(time_of_day, [amc, bmo])


def earnings_session(report_date, time_of_day, cal, now_ms):
    """True if the regular session now open (or else the next one) is the last one before an earnings report: the session to act in before the release. From the close before it until its own close."""
    return coming_regular_day(cal, now_ms) in last_session_before(report_date, time_of_day, cal)
