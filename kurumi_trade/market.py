"""Instruments and trading calendar: symbol resolution, asset kind, tick size, sessions."""
import json
import re
import urllib.parse
import threading
import time
from datetime import datetime, timedelta
from decimal import Decimal
from functools import lru_cache
from zoneinfo import ZoneInfo

from .api import ApiError, request
from .paths import DATA_DIR

NY = ZoneInfo("America/New_York")
CAL_FILE = DATA_DIR / "market_calendar.json"  # holidays / half days (equity + CME)
CAL_MAX_AGE_DAYS = 30  # re-download after this; exchanges add special closures occasionally


FUTURES_TTL = 300.0  # seconds a product's listed contracts are reused
_futures = {}        # product code -> (monotonic time, [contract item])
_futures_lock = threading.Lock()


def clear_futures():
    """Forget the listed contracts (a refresh)."""
    with _futures_lock:
        _futures.clear()


def futures_contracts(codes, access):
    """Every listed contract of these futures product codes (NNQ, MES, ...): code -> [contract
    item]. The codes not already known are fetched together in one request, and each is kept for
    FUTURES_TTL s. So a watchlist's futures roots cost one round trip instead of one each, and
    the streamer symbol and the tick size of the same product no longer cost one apiece (the two
    used to ask for the identical URL). Shorter than orders.FRONT_TTL, so a roll still shows."""
    codes = [str(c).upper() for c in codes]
    now = time.monotonic()
    with _futures_lock:
        out = {c: got[1] for c in codes if (got := _futures.get(c)) and now - got[0] < FUTURES_TTL}
    todo = [c for c in codes if c not in out]
    if todo:
        q = "&".join(f"product-code[]={c}" for c in todo)
        items = request("GET", f"/instruments/futures?{q}", access)["data"]["items"]
        fresh = {c: [] for c in todo}
        for it in items:
            fresh.setdefault(it.get("product-code"), []).append(it)
        with _futures_lock:
            for c in todo:  # (a code the reply didn't mention has none listed: remember that too)
                _futures[c] = (time.monotonic(), fresh.get(c, []))
        out.update({c: fresh.get(c, []) for c in todo})
    return {c: out.get(c, []) for c in codes}


def pick_contract(items):
    """The front contract of one product's listed contracts: tastytrade's active month, else the
    nearest expiration still trading. None if there is none."""
    return (next((f for f in items if f.get("active-month")), None)
            or min((f for f in items if not f.get("is-closing-only")),
                   key=lambda f: f["expiration-date"], default=None))


def futures_contract(sym, access):
    """A typed futures symbol -> its tastytrade contract item (symbol, streamer-symbol,
    tick-size, ...). Root /NNQ: the front contract; /NNQZ6, /NNQZ26 or /NNQZ26:XCME (the feed's
    year and exchange): that contract. Product listings are cached (futures_contracts).
    LookupError if nothing is listed. Callers that want the tick size as well as the streamer
    symbol should use this rather than resolve_symbol, which throws the rest of the item away."""
    sym = sym.strip().upper().split(":")[0]  # the feed's /MNQZ26:XCME: its exchange suffix off
    items = futures_contracts([sym[1:]], access).get(sym[1:]) or []
    if items:  # a bare root
        pick = pick_contract(items)
    else:      # a contract: tastytrade's /MBTZ6 or the feed's /MBTZ26, among its product's listed ones
        m = FUT_ROOT.match(sym)
        listed = futures_contracts([m.group(1)], access)[m.group(1)] if m else []
        pick = next((f for f in listed if sym in (f["symbol"], f["streamer-symbol"].split(":")[0])), None)
        if pick is None:  # not under that product code (or not a month code): ask by symbol
            items = request("GET", f"/instruments/futures?symbol[]={sym}", access)["data"]["items"]
            pick = items[0] if items else None
    if not pick:
        raise LookupError(f"no futures contract found for {sym}")
    return pick


def resolve_symbol(sym, access):
    """Typed symbol -> dxfeed streamer symbol.
    Futures root /NNQ -> front contract /NNQZ26:XCME; contract /NNQZ6 -> /NNQZ26:XCME;
    crypto BTC/USD -> BTC/USD:CXTALP (a listed pair: BRK/A is a stock); symbols with ':' and
    everything else pass through."""
    if ":" in sym:
        return sym
    if "/" in sym[1:] and not sym.startswith("/"):
        return sym + ":CXTALP" if is_crypto(sym, access) else sym
    if not sym.startswith("/"):
        return sym
    return futures_contract(sym, access)["streamer-symbol"]


_crypto = {}  # symbol with a slash -> listed as a cryptocurrency (per process)


def is_crypto(sym, access):
    """Whether tastytrade lists sym (BTC/USD, SHIB/USD:CXTALP) as a cryptocurrency. A slash alone
    doesn't say: share classes have one too (BRK/A, BRK/B). Network / server errors raise (not cached)."""
    pair = sym.split(":")[0].upper()
    if pair not in _crypto:
        try:
            request("GET", f"/instruments/cryptocurrencies/{urllib.parse.quote(pair, safe='')}", access)
            _crypto[pair] = True
        except ApiError as e:
            if not e.definite:  # no answer: neither, ask again next time
                raise
            _crypto[pair] = False
    return _crypto[pair]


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


def tick_decimals(sym, kind, access):
    """Decimal places of the instrument's tick size: futures (/6J 0.0000005 -> 7, /ES 0.25 -> 2)
    and crypto (SHIB/USD 0.00000001 -> 8). None for everything else and when not listed."""
    tick = tick_size(sym, kind, access)
    return None if tick is None else max(0, -tick.normalize().as_tuple().exponent)


def tick_size(sym, kind, access):
    """The listed tick size (Decimal) of futures and crypto; None for everything else (stocks:
    0.01, below $1 0.0001) and when not listed."""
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
    except (ApiError, OSError, LookupError, KeyError, ArithmeticError):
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
    """Equity + CME holiday / half-day lists, cached in CAL_FILE and re-downloaded when older
    than CAL_MAX_AGE_DAYS (the old copy is used when offline)."""
    cached = None
    if CAL_FILE.exists():
        try:
            cached = json.loads(CAL_FILE.read_text())
            age = (datetime.now().date() - datetime.fromisoformat(cached["fetched"]).date()).days
            if age <= CAL_MAX_AGE_DAYS:
                return cached
        except (ValueError, KeyError):
            cached = None
    try:
        d = {"fetched": datetime.now().date().isoformat(),
             "equity": request("GET", "/market-time/equities/holidays", access)["data"],
             "cme": request("GET", "/market-time/futures/holidays/CME", access)["data"]}
        CAL_FILE.parent.mkdir(exist_ok=True)
        CAL_FILE.write_text(json.dumps(d, indent=1))
        return d
    except (ApiError, OSError) as e:
        if cached:
            print(f"holiday calendar refresh failed ({e}); using copy from {cached['fetched']}")
            return cached
        print(f"holiday calendar unavailable ({e}); assuming no holidays")
        empty = {"market-holidays": [], "market-half-days": []}
        return {"equity": empty, "cme": empty}


# Futures trading hours by product, from the exchanges' published schedules (CME Globex, Cboe),
# as segments of a trade date D in New York time: (open "HH:MM", days before D it opens, close
# "HH:MM"). A product not listed has unknown hours: its chart draws no fill bars (a gap is
# honest; a flat bar while the market is closed is not) and says so on the board.
# Sources (checked 2026-12): StoneX's hours table and tastytrade's futures-hours page, quoting
# CME (cmegroup.com refuses automated reads); cboe.com VIX futures specifications (VX; FBT / FET
# moved to CFE with the same hours). Left out, unconfirmed: 24/7 CME crypto (BTC ETH MBT MET),
# 1OZ / SIC (24/7), mini and micro grains, VXM, S5C, MXP, GE.
FUTURE_HOURS = {
    # Sun-Fri 17:00-16:00 CT, daily halt 16:00-17:00 CT
    "globex": (("18:00", 1, "17:00"),),
    # grains: 19:00-07:45 CT, then 08:30-13:20 CT
    "grains": (("20:00", 1, "08:45"), ("09:30", 0, "14:20")),
    # livestock: 08:30-13:05 CT only
    "livestock": (("09:30", 0, "14:05"),),
    # CFE: 17:00 CT the day before -> 16:00 CT (extended, regular 08:30-15:00, extended), halt 16-17
    "cfe": (("18:00", 1, "17:00"),),
}
FUTURE_GROUP = {
    **{r: "globex" for r in (
        "ES NQ RTY YM MES MNQ M2K MYM NES NNQ N2K NDOW "      # equity index (E-nano: as E-mini)
        "CL NG RB HO BZ QM QG MCL MNG "                      # energy
        "GC SI HG PL PA MGC SIL MHG "                        # metals
        "6A 6B 6C 6E 6J 6M 6N 6S M6A M6B M6E MCD "           # FX
        "ZN ZB ZF ZT UB TN SR3 10Y 2YY 30Y 5YY").split()},  # rates
    **{r: "grains" for r in "ZC ZS ZW KE".split()},
    **{r: "livestock" for r in "LE HE".split()},
    **{r: "cfe" for r in "VX FBT FET".split()},
}


def future_product(symbol):
    """/ESZ26:XCME, /ESZ6, /ES -> ES."""
    s = str(symbol).upper()
    s = s[1:7].rstrip() if s.startswith("./") else s.split()[0]  # a futures option: its future (chars 1-6)
    m = FUT_ROOT.match(s)
    return m.group(1) if m else s.lstrip("/").split(":")[0] or None


def future_hours(symbol):
    """The product's segments (FUTURE_HOURS), or None if unknown."""
    return FUTURE_HOURS.get(FUTURE_GROUP.get(future_product(symbol)))


# Cash indexes calculated beyond the regular session (ET; else 09:30-16:00): Cboe's VIX also
# in its global trading hours (seen in the feed: changing values 03:15-09:25, then 09:30-16:15)
INDEX_HOURS = {
    "VIX": (("03:15", 0, "09:25"), ("09:30", 0, "16:15")),
}


def index_hours(symbol):
    """An index's segments (INDEX_HOURS), or None: the regular session."""
    return INDEX_HOURS.get(str(symbol).strip().upper().split(":")[0])


def _hm(x):
    return tuple(map(int, x.split(":")))


class Calendar:
    """Trading sessions per asset kind. Sessions belong to a trade date D (all times ET):
      equity  D-1 20:00 -> D 20:00   overnight + pre + regular + post (half day: ext close 17:00)
      index   D 09:30 -> D 16:00     cash index, regular only (half day 13:00), close bar kept; or its
              own hours (INDEX_HOURS: VIX 03:15 -> 09:25, 09:30 -> 16:15)
      option  D 09:30 -> D 16:15     (half day 13:15); or the option's own hours from tastytrade
              (XSP / SPX: D-1 20:15 -> D 17:00, overnight included)
      future  the product's hours (FUTURE_HOURS; half day: until 13:00); unknown: no sessions
      crypto  always open"""

    def __init__(self, kind, holidays, hours=None):
        """hours: segments ((open "HH:MM", days back, close "HH:MM"), ...): an option's trading
        window when it trades beyond the regular session (orders.session_hours, from
        tastytrade: XSP / SPX ("20:15", 1, "17:00")); a future's hours (future_hours())."""
        if hours and isinstance(hours[0], str):  # one segment
            hours = (tuple(hours),)
        self.kind, self.hours = kind, hours
        self.known = kind != "future" or bool(hours)  # futures: hours unknown -> no sessions
        h = holidays
        self.eq_hol, self.eq_half = set(h["equity"]["market-holidays"]), set(h["equity"]["market-half-days"])
        self.fu_hol, self.fu_half = set(h["cme"]["market-holidays"]), set(h["cme"]["market-half-days"])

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

    @lru_cache(maxsize=4096)
    def sessions(self, d):
        """((start, end), ...) ms of the sessions that belong to trade date d."""
        k, half = self.kind, d.isoformat() in (self.fu_half if self.kind == "future" else self.eq_half)
        if k == "future":
            if not self.hours or d.weekday() >= 5 or d.isoformat() in self.fu_hol:
                return ()
            return self._segments(d, (13, 0) if half else None)
        if not self.eq_trading(d):
            return ()
        if k == "index":
            if self.hours:  # calculated beyond the regular session (VIX); half day: until 13:15
                return self._segments(d, (13, 15) if half else None)
            return ((self._ms(d, 9, 30), (self._ms(d, 13, 0) if half else self._ms(d, 16, 0)) + 1),)
        if k == "option":
            if self.hours:  # e.g. Cboe's overnight session: D-1 20:15 -> D 17:00
                return self._segments(d, (13, 15) if half else None)
            return ((self._ms(d, 9, 30), self._ms(d, 13, 15) if half else self._ms(d, 16, 15)),)
        return ((self._ms(d, 20, 0, -1), self._ms(d, 17, 0) if half else self._ms(d, 20, 0)),)

    def _segments(self, d, half_close):
        """self.hours as (start, end) ms on trade date d; a half day ends them at half_close."""
        out = []
        for o, back, c in self.hours:
            s, e = self._ms(d, *_hm(o), -back), self._ms(d, *_hm(c))
            if half_close:
                e = min(e, self._ms(d, *half_close))
            if s < e:
                out.append((s, e))
        return tuple(out)

    def session_at(self, t):
        """(start, end) ms of the session open at t, or None (crypto: the NY day of t)."""
        d = datetime.fromtimestamp(t / 1000, NY).date()
        if self.kind == "crypto":
            return self._ms(d, 0, 0), self._ms(d, 0, 0, 1)
        return next(((s, e) for day in (d, d + timedelta(days=1)) for s, e in self.sessions(day) if s <= t < e), None)

    def in_session(self, t, pmin):
        """True if the bar [t, t + pmin) overlaps a session."""
        if self.kind == "crypto":
            return True
        d, end = datetime.fromtimestamp(t / 1000, NY).date(), t + pmin * 60_000
        return any(s < end and e > t for day in (d, d + timedelta(days=1)) for s, e in self.sessions(day))



def coming_regular_day(cal, now_ms):
    """The trade date of the regular session now open, or else the next one to open (before
    today's open: today's; after its close: the next trading day's)."""
    d = datetime.fromtimestamp(now_ms / 1000, NY).date()
    r = cal.regular(d)
    if r and now_ms < r[1]:
        return d
    d += timedelta(days=1)
    while not cal.eq_trading(d):
        d += timedelta(days=1)
    return d


def last_session_before(report_date, time_of_day, cal):
    """The trade dates that can be the last regular session before an earnings report (date
    "YYYY-MM-DD"; "AMC": that day's session (the last trading day on or before it); "BMO": the
    trading day before it; unknown time: either). Empty if the date is missing / bad."""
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
    """True if the regular session now open (or else the next one) is the last one before an
    earnings report: the session to act in before the release. From the close before it until
    its own close."""
    return coming_regular_day(cal, now_ms) in last_session_before(report_date, time_of_day, cal)
