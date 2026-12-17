"""Stock, futures and option orders on the tastytrade account: build, preview (dry-run), place,
cancel, and the feed of today's orders (working + changed today), polled while a widget shows
them. An Instrument (instrument()) carries what differs: API instrument type, order symbol, tick.
Option chains (chain()) come from tastytrade's nested chain endpoints, stocks / indexes and
futures alike; options are single legs here. Which sessions an instrument trades in here comes
from tastytrade (sessions(): stocks' overnight permission, options' session rules).

Order fields seen live (see README "Orders"): placing returns {order, buying-power-effect,
fee-calculation, order-costs, warnings}; the order's `price` is the limit price, fills are
legs[].fills[] (fill-price, quantity). Changing an order replaces it with a new id.
"""
import re
import threading
import time
import urllib.parse
import uuid
from datetime import datetime, timedelta, timezone
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal, InvalidOperation

from . import api
from .api import ApiError, access_token, request, why
from .market import (NY, FUT_ROOT, clear_futures, futures_contract, futures_contracts, pick_contract,
                     symbol_kind)
from .timing import CHECK, LATE, PACE, Offline, age

TYPES = ["Limit", "Market", "Stop", "Stop Limit"]
TIFS = ["Day", "GTC", "Ext", "GTC Ext", "Ext Overnight", "GTC Ext Overnight", "IOC"]
AUTO_MID = "Auto Mid"  # not an API type: a loop of mid-price limit orders (AutoMid)
BRACKET = "Bracket"    # not an API type: an OCO complex order closing a position (build_bracket)
TYPE_LABEL = {AUTO_MID: "auto mid", "Limit": "limit", "Market": "market", "Stop Limit": "stop limit",
              "Stop": "stop market", BRACKET: "bracket"}
TYPE_CODE = {"Limit": "lmt", "Market": "mkt", "Stop": "stp", "Stop Limit": "stl", AUTO_MID: "mid"}  # 3 chars: orders list, trade's type buttons
# time in force as the trade window splits it: time (day / gtc) and session (ext, ovn)
TIF_LABEL = {"Day": "day", "GTC": "gtc", "Ext": "day ext", "GTC Ext": "gtc ext",
             "Ext Overnight": "day ovn", "GTC Ext Overnight": "gtc ovn", "IOC": "ioc"}
DONE = {"Filled", "Cancelled", "Expired", "Rejected", "Removed", "Partially Removed"}
OPTIONS = ("Equity Option", "Future Option")
SESSIONS = ("regular", "extended", "overnight")  # each wider than the one before (contains it)
TIF_SESSION = {"Day": "regular", "GTC": "regular", "IOC": "regular", "Ext": "extended", "GTC Ext": "extended",
               "Ext Overnight": "overnight", "GTC Ext Overnight": "overnight"}
QUOTE_KIND = {"Equity": "equity", "Future": "future", "Index": "index", "Equity Option": "equity-option",
              "Future Option": "future-option"}  # instrument type -> market-data by-type key

_acct = {}


def account():
    """The account number (the first account of the login)."""
    if "n" not in _acct:
        items = request("GET", "/customers/me/accounts", access_token())["data"]["items"]
        _acct["n"] = items[0]["account"]["account-number"]
    return _acct["n"]


class Instrument:
    """What orders need to know about a symbol. type: "Equity" | "Future" | "Equity Option" |
    "Future Option"; symbol: the order symbol (F, /MESZ6, "SPY   261218C00600000",
    "./ESZ6 EW2Z6 261211C6040"); streamer: the market-data symbol (F, /MESZ26:XCME,
    .SPY261218C600); tick: price step (stocks: None = 0.01, or 0.0001 below $1); ticks:
    options' tiers [(below this price or None, step)] (e.g. 0.05 below 3, else 0.10)."""

    def __init__(self, type, symbol, tick=None, streamer=None, ticks=None):
        self.type, self.symbol, self.tick, self.streamer = type, symbol, tick, streamer or symbol
        self.ticks = ticks
        self.underlying = self.expiration = None  # options: chain key (SPX, /ES), "date root"

    @property
    def option(self):
        return self.type in OPTIONS

    @property
    def display(self):
        """How the symbol is shown and typed: equity options in their short (streamer) form."""
        return self.streamer if self.type == "Equity Option" else self.symbol

    @property
    def link(self):
        """The symbol link groups share: one every widget can open again (market data for
        stocks, futures and equity options; futures options: the order symbol, as their
        streamer symbol can't be looked up)."""
        return self.symbol if self.type == "Future Option" else self.streamer

    def tick_at(self, p):
        if self.ticks:
            for below, step in self.ticks:
                if below is None or p is None or p < below:
                    return step
            return self.ticks[-1][1]
        return self.tick or (Decimal("0.01") if p is None or p >= 1 else Decimal("0.0001"))

    def to_tick(self, p):
        """p on the tick grid, halves rounded up."""
        p = Decimal(str(p))
        t = self.tick_at(p)
        return ((p / t).quantize(Decimal(1), ROUND_HALF_UP) * t).quantize(t)

    def mid(self, bid, ask, side=None):
        """The mid on the tick grid (Decimals in, Decimal out). side None (shown): rounded to the
        nearest tick, halves up; "buy": up, toward the ask; "sell": down, toward the bid (auto
        mid's orders lean to the side that fills)."""
        return self._on_tick((Decimal(str(bid)) + Decimal(str(ask))) / 2, side)

    def _on_tick(self, m, side):
        t = self.tick_at(m)
        how = {None: ROUND_HALF_UP, "buy": ROUND_CEILING, "sell": ROUND_FLOOR}[side]
        return ((m / t).to_integral_value(how) * t).quantize(t)

    def average(self, p):
        """An average price (of several fills) as text: rounded to the tick's decimals (stocks:
        cents, 4 decimals below $1) but not snapped to the tick, since averages lie between."""
        return show_price(p, self)

    def decimals(self, p=None):
        least = 2 if self.type == "Equity" or self.option else 0  # stock and option prices: cents
        return max(least, -self.tick_at(p).normalize().as_tuple().exponent)

    def __repr__(self):
        return f"Instrument({self.type}, {self.symbol})"


_instruments = {}  # symbol -> Instrument; not a futures root: its contract changes


def _future(f):
    """The Instrument of a tastytrade contract item (one per contract)."""
    s = f["symbol"]
    if s not in _instruments:
        _instruments[s] = Instrument("Future", s, Decimal(f["tick-size"]), f["streamer-symbol"])
    return _instruments[s]


def instrument(raw):
    """Typed or streamer symbol (F, /MES, /MESZ6, /MESZ26:XCME; options: SPY   261218C00600000,
    .SPY261218C600, ./ESZ6 EW2Z6 261211C6040) -> Instrument. LookupError for unknown symbols and
    kinds that can't be ordered here (crypto, indexes)."""
    if isinstance(raw, Instrument):
        return raw
    s = str(raw).strip().upper()
    if is_future_root(s):
        return _future(futures_contract(s, access_token()))
    if s not in _instruments:
        access = access_token()
        if (opt := option_instrument(s)) is not None:
            _instruments[s] = opt
        elif s.startswith("/"):
            _instruments[s] = _future(futures_contract(s, access))
        else:
            kind = symbol_kind(s, access)
            if kind != "equity":
                raise LookupError(f"{s}: {'an ' if kind[:1] in 'aeiou' else 'a '}{kind}, can't be traded"
                                  " (stocks, futures and options only)")
            _instruments[s] = Instrument("Equity", s)
    return _instruments[s]


def typed(kind, symbol):
    """An Instrument for a symbol whose instrument type the account already gave us (a watchlist
    entry, a position), without the request instrument() needs to classify a bare symbol.
    Equities need no request at all: every stock's tick follows the same rule (cents, 0.0001
    below $1), so the Instrument is the one instrument() would return. Other kinds carry a tick
    of their own and go through instrument()."""
    if kind == "Equity":
        return Instrument("Equity", str(symbol).strip().upper())
    return instrument(symbol)


# ---- futures roots (a watchlist's /NNQ: always the front contract) ----
def future_root(symbol):
    """/NNQZ6 -> /NNQ; a root (or anything else) -> None."""
    m = FUT_ROOT.match(str(symbol).upper())
    return f"/{m.group(1)}" if m else None


def is_future_root(symbol):
    """/NNQ (no contract month), not /NNQZ6."""
    s = str(symbol).upper()
    return s.startswith("/") and not s.startswith("./") and future_root(s) is None


def fronts(roots):
    """Front contracts (tastytrade's active month, else the nearest still trading) of several
    futures roots in one request: root -> Instrument, leaving out a root with nothing listed."""
    roots = [str(r).upper() for r in roots]
    if not roots:
        return {}
    by = futures_contracts([r[1:] for r in roots], access_token())
    picks = {r: pick_contract(by.get(r[1:]) or []) for r in roots}
    return {r: _future(f) for r, f in picks.items() if f}


# ---- options ----
OCC = re.compile(r"^([A-Z0-9]{1,6}) *(\d{6})([CP])(\d{8})$")         # SPY   261218C00600000
EQ_STREAMER = re.compile(r"^\.([A-Z0-9]{1,6})(\d{6})([CP])(\d+(?:\.\d+)?)$")  # .SPY261218C600
# a futures option: "." then two 6-char fields padded with spaces (the future, the option
# contract), then date, C / P, strike: ./ESZ6 E2BZ6 261208C7045, ./MNQZ6MN2BZ6261208C26600 (no
# space: both fields full), ./6EH7 EUUF7 270108C1.13
FUT_MONTH = re.compile(r"^/([A-Z0-9]+)[FGHJKMNQUVXZ]\d{1,2}$")  # /MNQZ6 -> MNQ


def fut_option(s):
    """A futures option symbol's parts: (future /MNQZ6, product /MNQ, date YYMMDD, C / P,
    strike text), or None if s isn't one."""
    s = str(s).upper()
    if not s.startswith("./") or len(s) < 21:
        return None
    future, code = s[1:7].rstrip(), s[7:13].rstrip()
    m = re.match(r"^(\d{6})([CP])(\d+(?:\.\d+)?)$", s[13:])
    f = FUT_MONTH.match(future)
    if not m or not f or " " in future or not code or " " in code or not code.isalnum():
        return None
    return future, "/" + f.group(1), m.group(1), m.group(2), m.group(3)


def short_symbol(s):
    """How a symbol is shown in lists: an equity option in its short (streamer) form,
    "SPY   261218C00600000" -> .SPY261218C600; anything else as it is (futures options: their
    order symbol, ./ESZ6 EW2Z6 261211C6040, as Instrument.link)."""
    m = OCC.match(str(s).strip())
    if not m:
        return s
    root, d, cp, k = m.groups()
    return f".{root}{d}{cp}{(Decimal(k) / 1000).normalize():f}"


def option_label(s):
    """An option symbol in words for window titles: "SPY 12/08 call 730" (equity options: their
    root, so SPXW stays apart from SPX; futures options: the underlying contract, /ESZ6 12-11
    call 6040). None if s isn't an option symbol."""
    s = str(s).strip()
    m = EQ_STREAMER.match(s) or OCC.match(s)
    if m:
        root, d, cp, k = m.groups()
        strike = Decimal(k) / (1000 if OCC.match(s) else 1)
    elif (f := fut_option(s)):
        root, _, d, cp, k = f
        strike = Decimal(k)
    else:
        return None
    return f"{root} {d[2:4]}/{d[4:6]} {'call' if cp == 'C' else 'put'} {strike.normalize():f}"


_chains = {}       # underlying -> (the answer it was made from, chain())
_chains_lock = threading.Lock()


def _ticks(tick_sizes):
    return [(Decimal(t["threshold"]) if t.get("threshold") else None, Decimal(t["value"])) for t in tick_sizes]


def chain(underlying):
    """The option chain of a stock / ETF / index (SPY, SPX) or futures product (/ES, /ESZ6):
    {"underlying", "kind": "Equity Option" | "Future Option", "hidden": non-standard chains
    left out (adjusted after splits etc.: not 100 shares), "expirations": [{"date", "root",
    "underlying" (its quote symbol), "underlying_type" (QUOTE_KIND key), "settlement",
    "stops" (datetime or None), "ticks", "strikes": [{"strike", "call", "put", "call_streamer",
    "put_streamer"}]}] sorted by date}. LookupError if it has no options."""
    u = underlying.strip().upper()
    if u.startswith("/"):
        m = FUT_ROOT.match(u) or re.match(r"^/([A-Z0-9]+)$", u)
        key = "/" + m.group(1) if m else u
    else:
        key = u
    with _chains_lock:
        hit = _chains.get(key)
    access = access_token()
    exps, hidden = [], 0
    if key.startswith("/"):
        try:
            got = request("GET", f"/futures-option-chains/{key[1:]}/nested", access)
        except ApiError as e:
            if not e.definite:  # no answer (server error): not "no options"
                raise
            raise LookupError(f"no options for {key}") from None
        if hit and hit[0] is got:  # (the same answer: already made)
            return hit[1]
        for oc in got["data"].get("option-chains", []):
            for e in oc["expirations"]:
                stops = e.get("stops-trading-at") or e.get("expires-at")
                exps.append({"date": e["expiration-date"], "root": e.get("option-root-symbol", oc["root-symbol"]),
                             "underlying": e["underlying-symbol"], "underlying_type": "Future",
                             "settlement": e.get("settlement-type"),
                             "stops": datetime.fromisoformat(stops) if stops else None,
                             "ticks": _ticks(e.get("tick-sizes") or [{"value": "0.01"}]),
                             "strikes": _strikes(e["strikes"])})
        kind = "Future Option"
    else:
        try:
            got = request("GET", f"/option-chains/{urllib.parse.quote(key, safe='')}/nested", access)
        except ApiError as e:
            if not e.definite:  # no answer (server error): not "no options"
                raise
            raise LookupError(f"no options for {key}") from None
        if hit and hit[0] is got:
            return hit[1]
        utype = "Index" if symbol_kind(key, access) == "index" else "Equity"
        for c in got["data"]["items"]:
            if c.get("option-chain-type") != "Standard" or int(c.get("shares-per-contract", 100)) != 100:
                hidden += 1
                continue
            for e in c["expirations"]:
                exps.append({"date": e["expiration-date"], "root": c["root-symbol"],
                             "underlying": c["underlying-symbol"], "underlying_type": utype,
                             "settlement": e.get("settlement-type"), "stops": None,
                             "ticks": _ticks(c.get("tick-sizes") or [{"value": "0.01"}]),
                             "strikes": _strikes(e["strikes"])})
        kind = "Equity Option"
    if not exps:
        raise LookupError(f"no options for {key}")
    exps.sort(key=lambda e: (e["date"], e["root"]))
    out = {"underlying": key, "kind": kind, "hidden": hidden, "expirations": exps}
    with _chains_lock:
        _chains[key] = (got, out)
    return out


def _strikes(items):
    return sorted(({"strike": Decimal(x["strike-price"]), "call": x["call"], "put": x["put"],
                    "call_streamer": x.get("call-streamer-symbol"), "put_streamer": x.get("put-streamer-symbol")}
                   for x in items), key=lambda x: x["strike"])


def option_instrument(s):
    """An option's Instrument (its tick tiers and symbols from its chain), None if s isn't an
    option symbol, LookupError if it is one that isn't listed."""
    if (m := EQ_STREAMER.match(s)):  # .SPY261218C600 -> SPY   261218C00600000
        strike = (Decimal(m.group(4)) * 1000).to_integral_value()
        s = f"{m.group(1):<6}{m.group(2)}{m.group(3)}{int(strike):08d}"
    if OCC.match(s):
        try:
            d = request("GET", "/instruments/equity-options/" + urllib.parse.quote(s), access_token())["data"]
        except ApiError as e:
            if not e.definite:  # no answer (server error): not "no options"
                raise
            raise LookupError(f"no option {s.strip()}") from None
        under, kind = d["underlying-symbol"], "Equity Option"
    elif (f := fut_option(s)):
        under, kind = f[1], "Future Option"
    else:
        return None
    ch = chain(under)
    for e in ch["expirations"]:
        for x in e["strikes"]:
            for side in ("call", "put"):
                if x[side] == s:
                    inst = Instrument(kind, s, streamer=x[f"{side}_streamer"], ticks=e["ticks"])
                    inst.underlying, inst.expiration = ch["underlying"], f"{e['date']} {e['root']}"
                    return inst
    raise LookupError(f"option {s.strip()} not in the {under} chain")


_sessions = {}  # stock / underlying symbol -> its instruments/equities data, as last read


def sessions(inst):
    """The sessions (SESSIONS order) inst can be traded in on tastytrade, or None if that can't
    be looked up (then the broker decides). Futures (CME, nearly around the clock) and futures
    options: regular (Day / GTC). Stocks: regular, extended, and overnight where tastytrade
    permits it (overnight-trading-permitted: AAPL yes, SOFI no). Equity options: the sessions
    whose rules (the underlying's aggregated-trading-sessions) take equity options (XSP / SPX:
    overnight; AAPL: extended; most: regular)."""
    inst = _inst(inst)
    if inst.type in ("Future", "Future Option"):
        return ["regular"]
    sym = inst.symbol if inst.type == "Equity" else inst.underlying
    if not sym:
        return None
    try:
        _sessions[sym] = request("GET", f"/instruments/equities/{urllib.parse.quote(sym, safe='')}", access_token())["data"]
    except (ApiError, OSError, KeyError):  # (the last ones stand)
        if sym not in _sessions:
            return None
    d = _sessions[sym]
    if inst.type == "Equity":
        return ["regular", "extended"] + (["overnight"] if d.get("overnight-trading-permitted") else [])
    found = {"regular"} | set(_option_sessions(d, inst.type))
    return [s for s in SESSIONS if s in found]


def _option_sessions(d, itype):
    """{session: (opens-at, closes-at)} of the sessions in d (instruments/equities data) whose
    rules take itype."""
    out = {}
    for day in d.get("aggregated-trading-sessions") or []:
        for ses in day if isinstance(day, list) else [day]:
            if isinstance(ses, dict) and any(itype in r.get("instrument-types", [])
                                             for r in ses.get("eligibility-rules", [])):
                out[str(ses.get("identifier", "")).lower()] = (ses.get("opens-at"), ses.get("closes-at"))
    return out


def session_hours(inst):
    """An equity option's widest trading session as clock times in New York, for charts:
    (open "HH:MM", days before the trade date it opens, close "HH:MM"), e.g. XSP / SPX
    ("20:15", 1, "17:00"); None if only the regular session (or unknown)."""
    if inst.type != "Equity Option" or sessions(inst) in (None, ["regular"]):
        return None
    from .market import NY
    hours = _option_sessions(_sessions[inst.underlying], inst.type)
    ses = next((hours[s] for s in ("overnight", "extended") if s in hours), None)
    try:
        o, c = (datetime.fromisoformat(x.replace("Z", "+00:00")).astimezone(NY) for x in ses)
    except (TypeError, ValueError, AttributeError):
        return None
    return o.strftime("%H:%M"), (c.date() - o.date()).days, c.strftime("%H:%M")


OVERNIGHT = ((20, 0), (4, 0))  # stocks' overnight session, ET: the night before a trading day
PREMARKET = (7, 0)  # stocks' pre-market start, ET (tastytrade's pre-market, 6:00 CT; the API's start-at, 08:15, is later:
                    # F traded and took Ext orders at 07:49 with start-at 08:15); the earlier of the two
_hours = []  # [/market-time/equities/sessions/current data, as last read]


def load_hours():
    """Keep tastytrade's equity market times (previous, current and next sessions) current.
    Network: call off the Tk thread. Raises when they can't be read (the last ones stand)."""
    _hours[:] = [request("GET", "/market-time/equities/sessions/current", access_token())["data"]]


def _ts(v):
    return datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()


def _equity_windows():
    """[(session, start, end)] (epoch s) of the stock sessions around now, from load_hours'
    data: regular open-at -> close-at; extended PREMARKET (or start-at, if earlier) -> open-at and
    close-at -> close-at-ext;
    overnight 20:00 -> 04:00 ET before each session date (OVERNIGHT)."""
    if not _hours:
        return []
    d, out = _hours[0], []
    for ses in (d.get("previous-session"), d, d.get("next-session")):
        if not ses:
            continue
        try:
            start, op, cl, ext = (_ts(ses[k]) for k in ("start-at", "open-at", "close-at", "close-at-ext"))
        except (KeyError, TypeError, ValueError):
            continue
        day = datetime.fromtimestamp(op, NY).date()
        start = min(start, datetime(day.year, day.month, day.day, *PREMARKET, tzinfo=NY).timestamp())
        (h0, m0), (h1, m1) = OVERNIGHT
        night = (datetime(day.year, day.month, day.day, h0, m0, tzinfo=NY) - timedelta(days=1)).timestamp()
        dawn = datetime(day.year, day.month, day.day, h1, m1, tzinfo=NY).timestamp()
        out += [("overnight", night, dawn), ("extended", start, op), ("regular", op, cl), ("extended", cl, ext)]
    return out


def session_at(inst, allowed=None, t=None):
    """The session inst trades in on tastytrade at t (default now): "regular", "extended" or
    "overnight", or None (none open for it, or the times aren't loaded yet: load_hours /
    sessions). allowed: sessions(inst), as the caller has it (None: regular and extended).
    Futures and futures options: regular. Stocks: load_hours' times, overnight only where
    permitted. Equity options: the underlying's session rules (opens-at / closes-at, as
    tastytrade lists them: QQQ extended 07:30-16:15, XSP overnight from the close before; AAPL's
    extended spans the whole day, when tastytrade takes Ext orders and rests them while closed),
    from the sessions() cache; regular wins where they overlap; an underlying with none listed
    (SOFI): the stock regular session. No network."""
    inst, t = _inst(inst), time.time() if t is None else t
    if inst.type in ("Future", "Future Option"):
        return "regular"
    allowed = allowed or ["regular", "extended"]
    if inst.type == "Equity":
        found = [name for name, a, b in _equity_windows() if a <= t < b]
    else:
        hit = _sessions.get(inst.underlying)
        rules = _option_sessions(hit, inst.type) if hit else {}
        found = [] if rules or not hit else [n for n, a, b in _equity_windows() if n == "regular" and a <= t < b]
        for name, (a, b) in rules.items():
            try:
                if _ts(a) <= t < _ts(b):
                    found.append(name)
            except (TypeError, ValueError):
                continue
    found = [x for x in SESSIONS if x in found and x in allowed]
    return found[0] if found else None


def clear_caches():
    """Forget every answer and what was made from it (a refresh)."""
    api.clear()
    _instruments.clear()
    _no_ticks.clear()
    _sessions.clear()
    _hours.clear()
    clear_futures()
    with _chains_lock:
        _chains.clear()


def _inst(x):
    """An Instrument, or a plain stock symbol (no lookup)."""
    return x if isinstance(x, Instrument) else Instrument("Equity", str(x).upper())


def position(inst):
    """Signed quantity held (long > 0, short < 0) and its average open price."""
    return held(request("GET", f"/accounts/{account()}/positions", access_token())["data"]["items"], inst)


def _size(v):
    """A quote size as a Decimal above zero, else None (missing, NaN, 0: options before the open)."""
    try:
        d = Decimal(str(v))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return d if d.is_finite() and d > 0 else None


class Quote(tuple):
    """(bid, ask, bid size, ask size), with .at: the snapshot's time (updated-at, epoch s)."""
    at = None


def market_data(pairs):
    """REST market-data items for [(QUOTE_KIND value, symbol)], at most 100 (tastytrade's limit),
    in one request. A symbol it doesn't know is just missing from the answer."""
    by = {}
    for kind, sym in pairs:
        by.setdefault(kind, []).append(urllib.parse.quote(sym, safe="/"))  # (options have spaces)
    qs = "&".join(f"{k}={','.join(v)}" for k, v in by.items())
    return request("GET", f"/market-data/by-type?{qs}", access_token())["data"]["items"]


def quote_of(q):
    """The Quote of a market-data item (a size: None when missing)."""
    out = Quote((Decimal(q["bid"]), Decimal(q["ask"]), _size(q.get("bid-size")), _size(q.get("ask-size"))))
    try:
        out.at = datetime.fromisoformat(str(q["updated-at"]).replace("Z", "+00:00")).timestamp()
    except (KeyError, ValueError):
        pass
    return out


def show_price(p, inst=None):
    """A price as text, the one rule for every price shown: the decimals of inst's tick at p,
    padded with zeros and rounded halves up, not snapped to the tick (an average of fills lies
    between ticks); inst unknown (its tick couldn't be looked up): at least 2 decimals, more
    when p has them, never rounded. "-" for None."""
    if p is None:
        return "-"
    p = Decimal(str(p))
    if inst is None:
        return f"{p:.{max(2, -p.normalize().as_tuple().exponent)}f}"
    d = inst.decimals(p)
    return f"{p.quantize(Decimal(1).scaleb(-d), ROUND_HALF_UP):.{d}f}"


def to_tick(p):
    """A price on the stock tick grid (0.01, below $1 0.0001), halves rounded up."""
    return Instrument("Equity", "").to_tick(p)


def held(positions, inst):
    """position() from the account's positions as the session sends them, without a request."""
    inst = _inst(inst)
    for p in positions:
        if p["symbol"] == inst.symbol and p["instrument-type"] == inst.type:
            q = Decimal(str(p["quantity"]))
            return (-q if p.get("quantity-direction") == "Short" else q), Decimal(p["average-open-price"])
    return Decimal(0), None


def buying_power(inst, balances):
    """What an order can use (after working orders) of the account's balances: equity buying
    power for stocks, derivative buying power for futures and options."""
    deriv = inst is not None and _inst(inst).type != "Equity"
    return Decimal(balances["derivative-buying-power" if deriv else "equity-buying-power"])


def margin(inst, side, price):
    """Buying power one contract uses (futures, options: premium and fees), from a dry run of
    a 1-lot limit order at price. The dry run's buying-power effect comes back even when it is rejected."""
    body = build(inst, side, 1, "Limit", "Day", price)
    try:
        bpe = preview(body)["buying-power-effect"]
    except ApiError as e:
        import json
        try:
            bpe = json.loads(e.body)["data"]["buying-power-effect"]
        except (ValueError, KeyError, TypeError):
            raise e from None
    return Decimal(bpe["change-in-buying-power"])


def _num(v, name, positive=True):
    if v is None or not str(v).strip():
        raise ValueError(f"{name}: none entered")
    try:
        d = Decimal(str(v).strip())
    except (InvalidOperation, ValueError):
        raise ValueError(f"{name}: not a number") from None
    if positive and d <= 0:
        raise ValueError(f"{name} must be > 0")
    return d


CMP = {"gte": "≥", "lte": "≤"}              # condition comparators (tastytrade's) and how they show
COND_ACTIONS = {"route": "send", "cancel": "cancel"}  # what a met condition does, and its word here


def trigger(raw):
    """A symbol a condition can watch -> (symbol, instrument-type), as tastytrade's condition
    wants them: stocks, options, futures (a root: its front contract, /ES -> /ESZ6) and indexes
    (VIX, SPX). LookupError for unknown symbols."""
    s = str(raw).strip().upper()
    try:
        i = instrument(s)
        return i.symbol, i.type
    except LookupError:
        if not s.startswith(("/", ".")) and symbol_kind(s, access_token()) == "index":
            return s, "Index"
        raise


def condition(symbol, comparator, threshold, action="route"):
    """An order condition (tastytrade's rules.conditions item): when `symbol`'s last trade is
    comparator (gte / lte) threshold, `action`: route (send the order, held at tastytrade until
    then: status Contingent) or cancel it. Raises ValueError / LookupError."""
    if comparator not in CMP:
        raise ValueError(f"condition comparator must be one of {list(CMP)}")
    if action not in COND_ACTIONS:
        raise ValueError(f"condition action must be one of {list(COND_ACTIONS)}")
    sym, kind = trigger(symbol)
    return {"action": action, "symbol": sym, "instrument-type": kind, "indicator": "last",
            "comparator": comparator, "threshold": str(_num(threshold, "condition price"))}


def last_price(symbol, kind):
    """The last trade price now (REST snapshot), or None when tastytrade has none."""
    q = request("GET", f"/market-data/by-type?{QUOTE_KIND[kind]}={urllib.parse.quote(symbol, safe='/')}",
                access_token())["data"]["items"]
    try:
        v = Decimal(str(q[0]["last"]))
    except (IndexError, KeyError, ArithmeticError):
        return None
    return v if v > 0 else None


def condition_met(c, last):
    """Whether condition c holds at last price `last` (tastytrade would act on it at once)."""
    t = Decimal(c["threshold"])
    return last >= t if c["comparator"] == "gte" else last <= t


def condition_text(c):
    """"if AAPL ≤ 100" (route) / "cancel if AAPL ≥ 120"; options in their short form."""
    if not c:
        return ""
    words = f"if {short_symbol(c['symbol'])} {CMP.get(c['comparator'], c['comparator'])} {c['threshold']}"
    return words if c.get("action", "route") == "route" else f"{COND_ACTIONS.get(c['action'], c['action'])} {words}"


def build(inst, side, quantity, type, tif, price=None, stop=None, held=0, cond=None, after=None):
    """Order body for one leg. inst: Instrument or stock symbol. side: buy | sell. held: current
    signed position; it decides open vs close (selling a long closes it, selling with none opens
    a short). cond: a condition() (not for auto mid, which places its own orders). after: a
    send-after time (UTC datetime, order_time()): tastytrade holds the order (Contingent) until
    then."""
    inst = _inst(inst)
    if side not in ("buy", "sell"):
        raise ValueError("side must be buy or sell")
    if type not in TYPES:
        raise ValueError(f"type must be one of {TYPES}")
    if tif not in TIFS:
        raise ValueError(f"tif must be one of {TIFS}")
    allowed = sessions(inst) if TIF_SESSION[tif] != "regular" else None  # (regular: always)
    if allowed and TIF_SESSION[tif] not in allowed:
        raise ValueError(f"{inst.display} isn't traded in the {TIF_SESSION[tif]} session on tastytrade"
                         f" ({', '.join(allowed)} only)")
    qty = _num(quantity, "quantity")
    if qty != qty.to_integral_value():
        raise ValueError("quantity must be whole shares / contracts")
    held = Decimal(held)
    closing = held > 0 if side == "sell" else held < 0
    if closing and qty > abs(held):
        raise ValueError(f"position is {held:f}: at most {abs(held):f} to close in one order")
    action = ("Sell" if side == "sell" else "Buy") + (" to Close" if closing else " to Open")
    body = {"order-type": type, "time-in-force": tif,
            "legs": [{"instrument-type": inst.type, "symbol": inst.symbol, "quantity": int(qty), "action": action}]}
    if type in ("Limit", "Stop Limit"):
        body["price"] = str(_num(price, "price"))
        body["price-effect"] = "Debit" if side == "buy" else "Credit"
    if type in ("Stop", "Stop Limit"):
        body["stop-trigger"] = str(_num(stop, "stop"))
    rules = {}
    if cond:
        rules["conditions"] = [cond]
    if after:
        rules["route-after"] = _iso(after)
    if rules:
        body["rules"] = rules
    return body


def _iso(t):
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


_TIME = re.compile(r"^(?:(\d{1,2})/(\d{1,2})\s+)?(\d{1,2}):(\d{2})(?::(\d{2}))?$")


def order_time(text, now=None):
    """A send / cancel time as typed, in ET: "09:45", "09:45:30" (today) or "12/11 09:45" (the
    next such date: a date before today is next year's) -> an aware datetime; None for "".
    ValueError when it isn't one, or is already past (a time meant for today that has passed is
    a mistake, not tomorrow's)."""
    text = str(text or "").strip()
    if not text:
        return None
    m = _TIME.match(text)
    if not m:
        raise ValueError(f"time {text!r}: HH:MM or MM/DD HH:MM (ET)")
    now = now or datetime.now(NY)
    mo, d, h, mi, sec = m.groups()
    year = now.year + 1 if mo and (int(mo), int(d)) < (now.month, now.day) else now.year  # 01/02 in December
    try:
        t = datetime(year, int(mo) if mo else now.month, int(d) if d else now.day, int(h), int(mi),
                     int(sec or 0), tzinfo=NY)
    except ValueError:
        raise ValueError(f"time {text!r}: no such date / time") from None
    if t <= now:
        raise ValueError(f"time {text} ET has passed")
    return t


def time_text(iso):
    """An order's rule time (API ISO, UTC) as the trade window takes it: "12/11 09:45" ET."""
    t = datetime.fromisoformat(str(iso).replace("Z", "+00:00")).astimezone(NY)
    return t.strftime("%m/%d %H:%M") + (t.strftime(":%S") if t.second else "")


_CP = re.compile(r"\d{6}([CP])[\d.]+$")  # an option symbol's call / put letter (OCC or futures option)


def gain_side(inst, held, trigger):
    """Which way of trigger (a condition's symbol) the position gains: "gte" (it rises), "lte",
    or None when that can't be told (no position, or trigger isn't the position, the same
    futures product, or an option's underlying). Long stock / futures: rising; options by the
    underlying: a long call or short put rising, a long put or short call falling."""
    held = Decimal(held or 0)
    if not held:
        return None
    t = str(trigger).strip().upper()
    sym = inst.symbol.upper()
    rise = held > 0
    def product(x):  # a futures contract's root (/ESZ6 -> /ES); anything else itself
        return (future_root(x) or x) if x.startswith("/") else x
    same = t == sym or (inst.type == "Future" and product(t) == product(sym))
    if not same and inst.option and inst.underlying:
        u = str(inst.underlying).upper()
        if product(t) == product(u):
            m = _CP.search(sym.replace(" ", ""))
            if not m:
                return None
            rise = rise == (m.group(1) == "C")
            same = True
    if not same:
        return None
    return "gte" if rise else "lte"


def build_bracket(inst, side, quantity, tif, price, stop, held=0, cond=None, stop_cond=None, after=None):
    """A bracket: tastytrade's OCO complex order closing a position, a limit order at price
    (take profit) and a stop market order at stop; once one fills the other is cancelled. Each
    side may have its own condition (cond: the limit's, stop_cond: the stop's; kept apart by
    tastytrade, seen on a real order). Only closing (one closing order per position: the
    bracket is it), and the limit on the profit side of the stop (selling: above it). after: a
    send time, on both sides (a dry run takes it; unverified live)."""
    inst = _inst(inst)
    held = Decimal(held)
    if (held <= 0 if side == "sell" else held >= 0):
        raise ValueError(f"a bracket closes a position: {'no long' if side == 'sell' else 'no short'}"
                         f" {inst.display} position to {side} (held {held:f})")
    lim = build(inst, side, quantity, "Limit", tif, price, held=held, cond=cond, after=after)
    stp = build(inst, side, quantity, "Stop", tif, stop=stop, held=held, cond=stop_cond, after=after)
    p, s = Decimal(lim["price"]), Decimal(stp["stop-trigger"])
    if (p <= s) if side == "sell" else (p >= s):
        raise ValueError(f"bracket: the limit ({p:f}) must be {'above' if side == 'sell' else 'below'} "
                         f"the stop ({s:f}) when {'selling' if side == 'sell' else 'buying'}")
    return {"type": "OCO", "orders": [lim, stp]}


def new_tag():
    """An id of our own for an order (external-identifier): tastytrade gives it back in its
    answers, the orders list and the stream, so an order whose answer never came can be found.
    It doesn't stop a second order with the same one (tested): nothing is ever sent twice."""
    return "kt-" + uuid.uuid4().hex


def tagged(body):
    """body with a tag on each of its orders (a bracket's sides: the whole takes none, tested);
    returns (body, tags)."""
    if "orders" in body:
        subs = [tagged(o) for o in body["orders"]]
        return {**body, "orders": [b for b, _ in subs]}, [t for _, ts in subs for t in ts]
    t = new_tag()
    return {**body, "external-identifier": t}, [t]


def tag_of(o):
    return o.get("external-identifier")


class Unknown(RuntimeError):
    """What became of an order or cancel was never learned (the user dismissed it)."""


def lost(e):
    """Whether tastytrade may have acted on a request that failed with e (no answer, 5xx). Else it
    was refused, or never left this Mac."""
    if isinstance(e, ApiError):
        return e.status >= 500 or e.status == 408
    return isinstance(e, OSError) and not isinstance(e, Offline)


def follow(send, find, late, dropped=lambda: False):
    """Send an order or a cancel, once, and stay with it until its outcome is known: the answer (what
    send() returns), a refusal (raised), or, once the answer is late or lost, find(): what the
    account shows of it (nothing yet: None or empty). late(e) is called every PACE s from LATE s on while
    it is unknown (e: why the request failed, None: still waiting). dropped(): the user gave up on
    it (Unknown is raised)."""
    box, done, t0, told = {}, threading.Event(), time.time(), 0.0

    def go():
        try:
            box["ok"] = send()
        except Exception as e:
            box["error"] = e
        done.set()
    threading.Thread(target=go, daemon=True).start()
    while True:
        time.sleep(0.1) if done.is_set() else done.wait(0.1)
        if "ok" in box:
            return box["ok"]
        e = box.get("error")
        if e is not None and not lost(e):
            raise e
        over = age(t0) > LATE
        if (e is not None or over) and (got := find()):
            return got
        if dropped():
            raise Unknown("outcome unknown: check orders")
        if over and age(told) >= PACE:
            late(e)
            told = time.time()


def preview_complex(body):
    """Dry run of a complex order (build_bracket). Raises ApiError."""
    return request("POST", f"/accounts/{account()}/complex-orders/dry-run", access_token(), body=body)["data"]


def place_complex(body):
    """Submit a complex order for real: {complex-order: {id, orders}, buying-power-effect, ...}."""
    return request("POST", f"/accounts/{account()}/complex-orders", access_token(), body=body, timeout=CHECK)["data"]


def cancel_complex(cid):
    """Cancel a complex order: all its orders (a bracket's two)."""
    return request("DELETE", f"/accounts/{account()}/complex-orders/{cid}", access_token(), timeout=CHECK)["data"]


def preview(body):
    """Dry run: {order, buying-power-effect, fee-calculation, order-costs, warnings}. Raises ApiError."""
    return request("POST", f"/accounts/{account()}/orders/dry-run", access_token(), body=body)["data"]


def place(body):
    """Submit for real. Same reply shape as preview(), with order.id. Raises ApiError."""
    return request("POST", f"/accounts/{account()}/orders", access_token(), body=body, timeout=CHECK)["data"]


def get(oid):
    return request("GET", f"/accounts/{account()}/orders/{oid}", access_token())["data"]


def cancel(oid):
    return request("DELETE", f"/accounts/{account()}/orders/{oid}", access_token(), timeout=CHECK)["data"]


def summary(o):
    """Flat view of an order for the orders widget and clients."""
    leg = o["legs"][0]
    fills = [f for lg in o["legs"] for f in lg.get("fills", [])]
    filled = sum(Decimal(str(f["quantity"])) for f in fills)
    avg = sum(Decimal(f["fill-price"]) * Decimal(str(f["quantity"])) for f in fills) / filled if filled else None
    return {"order_id": o["id"], "time": o.get("received-at"), "symbol": leg["symbol"],
            "underlying": o.get("underlying-symbol"), "itype": leg.get("instrument-type"), "action": leg["action"], "side": "buy" if leg["action"].startswith("Buy") else "sell",
            "quantity": o.get("size", leg["quantity"]), "filled": f"{Decimal(filled).normalize():f}",
            "fill_price": None if avg is None else f"{avg.quantize(Decimal('0.0001')).normalize():f}",
            "type": o["order-type"], "tif": o["time-in-force"], "price": o.get("price"),
            "stop": o.get("stop-trigger"), "status": o["status"], "cancellable": o.get("cancellable", False),
            "error": (o.get("reject-reason") or "").strip() or None,  # why it was rejected
            "tag": tag_of(o),  # our id of it (new_tag), None: not placed here
            "complex_id": o.get("complex-order-id"),  # a bracket's sides share it (None: alone)
            "after": (o.get("rules") or {}).get("route-after"),  # send-after time (ISO), or None
            "condition": _condition_of(o)}


def _condition_of(o):
    """An API order's first condition: {symbol, comparator, threshold, action}, or None. Orders
    come back with it under rules.conditions, as they are placed (order-rule.order-conditions:
    an older name, still read)."""
    conds = (o.get("rules") or {}).get("conditions") or (o.get("order-rule") or {}).get("order-conditions") or []
    for c in conds:
        return {"symbol": c.get("symbol"), "instrument-type": c.get("instrument-type"),
                "comparator": c.get("comparator"), "threshold": c.get("threshold"),
                "action": (c.get("action") or "route").lower()}
    return None


def live():
    """The account's orders that are working or changed today (any origin: this app, the
    website, a GTC from earlier days), as tastytrade's /orders/live returns them."""
    return request("GET", f"/accounts/{account()}/orders/live", access_token())["data"]["items"]


_no_ticks = set()  # symbols tastytrade says it can't look up (not asked again until a refresh)


def with_ticks(items):
    """Order summaries with their symbol's price grid: "ticks" [[below this price or None,
    step], ...] (text), None for a stock (the stock rule: cents, 0.0001 below $1) or when it
    can't be looked up. Instruments come from the cache (one lookup per new symbol; stocks none).
    A lookup without an answer (network, server error) is tried again at the next poll; one that
    tastytrade answers "no" isn't, until a refresh (clear_caches)."""
    out = []
    for o in items:
        ticks, sym = None, o["symbol"]
        if o.get("itype") not in (None, "Equity") and sym not in _no_ticks:
            try:
                inst = typed(o["itype"], sym)
                grid = inst.ticks or ([(None, inst.tick)] if inst.tick else None)
                ticks = grid and [[None if b is None else str(b), str(t)] for b, t in grid]
            except (OSError, ApiError) as e:  # no answer (network, server error): ask at the next poll,
                if isinstance(e, ApiError) and e.definite:  # unless the answer was "no" (delisted)
                    _no_ticks.add(sym)
            except Exception:  # not listed (LookupError) or not understood: asked again after a refresh
                _no_ticks.add(sym)
        out.append({**o, "ticks": ticks})
    return out


def ordered(items):
    """Working orders first, then finished ones; newest first within each."""
    by_time = sorted(items, key=lambda o: o["time"] or "", reverse=True)
    return [o for o in by_time if o["status"] not in DONE] + [o for o in by_time if o["status"] in DONE]


def stamp(x):
    """An API object's updated-at in epoch s (orders: epoch ms; others: ISO), or None."""
    v = x.get("updated-at")
    try:
        return v / 1000 if isinstance(v, (int, float)) else datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError):
        return None


class Store:
    """API objects by key, from two sources: pushes (one object at a time) and REST answers (the
    whole list). What was pushed while an answer was on its way stands against it, and an object
    older than the one held (updated-at) changes nothing, so neither can undo the other."""

    def __init__(self, key):
        self.key, self.lock = key, threading.Lock()
        self.items, self.touched, self.loaded = {}, {}, False
        self.gone = {}  # key -> updated-at it was removed with

    def push(self, x, gone=False):
        """Take a pushed object (gone: it no longer exists); returns whether anything changed."""
        k, t = self.key(x), stamp(x)
        with self.lock:
            self.touched[k] = time.time()
            old = self.items.get(k)
            have = stamp(old) if old else self.gone.get(k)
            if t is not None and have is not None and t < have:
                return False
            if gone:
                self.gone[k] = t
                return self.items.pop(k, None) is not None
            self.items[k] = x
            return x != old

    def answer(self, items, t0):
        """Take a REST answer asked for at t0 (time.time()); returns [(key, was, is)], what it
        changed (nothing at the first load)."""
        new = {self.key(x): x for x in items}
        with self.lock:
            for k, t in self.touched.items():
                if t < t0:
                    continue
                cur, got = self.items.get(k), new.get(k)
                if got is not None and (stamp(got) or 0) > ((stamp(cur) if cur else self.gone.get(k)) or 0):
                    continue  # (newer than the push)
                if cur is None:
                    new.pop(k, None)
                else:
                    new[k] = cur
            old, self.items = self.items, new
            first, self.loaded = not self.loaded, True
            return [] if first else [(k, old.get(k), new.get(k)) for k in {**old, **new} if old.get(k) != new.get(k)]

    def get(self, k):
        with self.lock:
            return self.items.get(k)

    def pushed(self, k):
        """time.time() of k's last push (-inf: none)."""
        with self.lock:
            return self.touched.get(k, float("-inf"))

    def list(self):
        """Every object, or None before the first REST answer (pushes alone aren't the whole)."""
        with self.lock:
            return list(self.items.values()) if self.loaded else None


class OrderFeed:
    """The account's orders of today, as rows (summary()); on_change(orders) gets the full list
    after each change. Kept from pushes (push(): the account stream) and REST reads (refresh():
    live())."""

    def __init__(self, on_change, fetch=None, merge=None, ticks=None):
        self.on_change = on_change
        self.fetch = fetch or (lambda: live())
        self.merge = merge or (lambda items: items)  # e.g. AutoMid children -> one row
        self.ticks = ticks or (lambda items: items)  # with_ticks: each symbol's price grid
        self.store = Store(lambda o: o["id"])
        self.lock = threading.Lock()
        self.refreshing = threading.Lock()  # one refresh at a time: an older fetch can't land last
        self.publishing = threading.Lock()  # one list at a time: an older one can't go out last
        self.pushes = threading.Event()     # a push waits to be published (run())
        self.error = None   # the last refresh's failure, None once one succeeds (health check)
        self.failure = None  # (the exception)
        self.ok_at = 0.0    # time.time() the last refresh succeeded
        self.orders = []  # summary() dicts, ordered()

    def list(self):
        with self.lock:
            return list(self.orders)

    def state(self, oid):
        """The order as tastytrade last told it, or None (not seen yet)."""
        return self.store.get(oid)

    def tagged(self, tags):
        """The orders with these tags (new_tag), or None while any of them isn't known."""
        by = {tag_of(o): o for o in self.store.list() or []}
        return [by[t] for t in tags] if all(t in by for t in tags) else None

    def placed(self, o):
        """An order as the answer to placing or cancelling it gives it: shown without waiting for its
        push (which may have come first: that one stands)."""
        old = self.store.get(o["id"])
        if old is None or (stamp(o) or 0) > (stamp(old) or 0):
            self.push(o)

    def refresh(self):
        """Read the orders now. Returns what that changed (Store.answer), None if it failed."""
        with self.refreshing:
            t0 = time.time()
            try:
                missed = self.store.answer(self.fetch(), t0)
                self.publish()
            except Exception as e:
                self.error, self.failure = why(e), e
                return None
            self.error, self.ok_at = None, time.time()
            return missed

    def push(self, o):
        """An order the stream pushed: held at once (state()), the rows follow on run()'s thread
        (making them may ask for a tick size)."""
        old = self.store.get(o["id"])
        self.store.push({**{k: old[k] for k in ("complex-order-id", "rules") if old and k in old}, **o})
        self.pushes.set()

    def publish(self):
        """Make the rows from what is held, without a request; on_change if they differ."""
        with self.publishing:
            new = ordered(self.ticks(self.merge([summary(o) for o in self.store.list() or []])))
            with self.lock:
                changed, self.orders = new != self.orders, new
            if changed:
                self.on_change(new)

    def run(self):
        """Publish pushes forever (daemon thread)."""
        while True:
            self.pushes.wait()
            self.pushes.clear()
            try:
                self.publish()
            except Exception as e:  # (the next push or read tries again)
                print(f"orders: {type(e).__name__}: {e}", flush=True)


STRAY_EVERY = PACE  # auto mid: s between looks at an order the stopped run left working (_watch_stray)
BAD_WAIT = PACE     # auto mid: s between looks for a usable book (a side missing, bid >= ask)


def usable(bid, ask):
    """A book auto mid can price from: both sides there and the bid below the ask (a crossed or
    locked quote, a side missing: wait for the next)."""
    try:
        return bid is not None and ask is not None and 0 < bid < ask
    except TypeError:
        return False


class AutoMid:
    """Buy / sell `quantity` quickly and as far from the far side as it can: a limit order at the
    plain mid, (bid + ask) / 2 (Instrument.mid; sizes don't count), on the tick toward the fill
    side (buying: up, selling: down), of a book without any order of ours (quotes.Books). It doesn't chase the mid: sellers hit the best bid
    first, so the order stays while it is the best price on its side (keep(): the far side moving
    changes nothing; its place in line and partial fills are kept). Outbid (someone bids above it,
    buying; asks below it, selling), it is cancelled, the cancel confirmed (never skipped: the old
    order could fill meanwhile, and two working orders could overfill), and placed again at the
    mid of the quote that showed it outbid: that quote holds nothing of ours (the better price is
    someone else's, and our order isn't on the far side), so no fresh quote is waited for; a newer
    quote still outbidding it is taken instead. Every session the same way (no IOC): limit orders
    for that session (regular: Day). Its order ended by someone else (cancelled in tastytrade's
    own app, expired) stops the run. A cancel that can't be confirmed stops the run, and the order
    it left working at the broker is what the row goes on showing (_watch_stray). Shown as one
    order (summary()); its API orders are `children`."""

    def __init__(self, aid, inst, side, quantity, tif, held, on_change, books=None, state=None, send=None):
        from .quotes import Books
        self.books = books or Books()  # (the session's, shared)
        # send(body): place an order and return it, however long its outcome takes to be known
        # (the session's: Session.place, which shows it on the board meanwhile)
        self.send = send or (lambda body: place(body)["order"])
        # state(order id): the order as last heard of (the session's: pushed by the account stream,
        # OrderFeed.state; None: not heard of yet); without a session, read each time
        self.state = state
        self.inst = inst = _inst(inst)
        self.id, self.symbol, self.side, self.tif = aid, inst.symbol, side, tif
        self.quantity = int(_num(quantity, "quantity"))
        if tif not in TIFS or tif == "IOC":
            raise ValueError("auto mid rests limit orders: tif Day, GTC or an extended / overnight one, not IOC")
        build(inst, side, self.quantity, "Limit", "Day", "1", held=held)  # validate up front
        self.held, self.on_change = held, on_change
        # a limit order for the order's session: Day (regular), Ext, Overnight (GTC ... -> ...)
        self.child_tif = "Day" if tif in ("Day", "GTC") else tif.replace("GTC ", "")
        self.children, self.fills = [], []  # API order ids; (price, quantity)
        # the tags of the orders it sent: the orders list shows none of them as a row of its own
        # (also one not answered yet, or refused)
        self.tags = set()
        self.status, self.error, self.price, self.live = "Live", None, None, None
        self.cancelled = False
        self.stray_at = 0.0  # (its updated-at)
        self.stray = None   # {id, status, cancellable}: an order the stopped run left working
        self.stopped = threading.Event()  # cancel(): ends a rest at once
        self.gone = threading.Event()     # close(): the session is quitting, stop watching
        self.time = datetime.now(timezone.utc).isoformat()
        self.action = build(inst, side, self.quantity, "Limit", "Day", "1", held=held)["legs"][0]["action"]

    def filled(self):
        return sum(q for _, q in self.fills)

    def summary(self):
        """The run as one order row. While a stopped run has an order still working at the broker
        (stray), the row is that order: its own status (Routed / In Flight ... : ongoing, not
        rejected) and tastytrade's cancellable, so the list's x is grayed out while it refuses a
        cancel. The run itself no longer moves that order."""
        f = self.filled()
        avg = sum(p * q for p, q in self.fills) / f if f else None
        status, cancellable = self.status, self.status == "Live"
        if self.stray:
            status, cancellable = self.stray["status"], self.stray["cancellable"]
        return {"order_id": self.id, "time": self.time, "symbol": self.symbol, "itype": self.inst.type,
                "underlying": getattr(self.inst, "underlying", None) or self.symbol,
                "action": self.action,
                "side": self.side, "quantity": self.quantity, "filled": f"{Decimal(f).normalize():f}",
                "fill_price": None if avg is None else f"{avg.quantize(Decimal('0.0001')).normalize():f}",
                "type": AUTO_MID, "tif": self.tif, "price": None if self.price is None else f"{self.price:f}",
                "stop": None, "status": status, "cancellable": cancellable,
                "error": self.error, "condition": None}

    def working(self):
        """Whether an order of this run is at the broker: the run is going, or it stopped and left
        one working there."""
        return self.status == "Live" or self.stray is not None

    def cancel(self):
        self.cancelled = True
        self.stopped.set()
        live = self.live or (self.stray or {}).get("id")  # (a stopped run's stray order: cancel it too)
        if live:
            try:
                cancel(live)
            except Exception:
                pass  # already done, or refused; run() / _watch_stray() read its final state

    def close(self):
        """Stop watching a stray order (the session is quitting). The order itself stays at the
        broker; cancel() is what cancels it."""
        self.gone.set()

    def _settle(self, oid, deadline):
        """Read an order until it is done or the deadline (time.time()) passes; returns the last state.
        Raises if no read is answered."""
        o = None
        while True:
            try:
                o = get(oid)
            except (OSError, ApiError) as e:
                if not api.unanswered(e) or o is None and time.time() > deadline:
                    raise
            if o and (o["status"] in DONE or time.time() > deadline):
                return o
            time.sleep(0.2)

    def book(self):
        """(bid, ask, bid size, ask size) now (a size: None when missing), from quotes.Books; all None
        while there is none recent enough to price from (run() waits)."""
        try:
            return (*self.books.book(self.inst), None, None)[:4]
        except (OSError, ApiError):
            return (None,) * 4

    def keep(self, price, bid, ask, bid_size=None, ask_size=None):
        """Whether the working order at price stays: while nobody is better on its own side
        (buying: no bid above it; selling: no ask below it). The far side moving doesn't move it
        (it stays first in line, further from the far side or closer to a fill); a bad book
        (usable() false) moves nothing."""
        if not usable(bid, ask):
            return True
        return bid <= price if self.side == "buy" else ask >= price

    def outbid(self, book, price):
        """Whether book shows someone better than price on the order's side (a book without it)."""
        if not usable(book[0], book[1]):
            return False
        return book[0] > price if self.side == "buy" else book[1] < price

    def _cancel_confirmed(self, oid):
        """Cancel oid and wait for its final state; raise (the run stops) if that can't be
        confirmed: it may still fill, so no other order may be placed beside it. Returns (the
        state, whether the cancel was this run's: tastytrade took it)."""
        try:
            cancel(oid)  # (its reply says "Cancel Requested": the status read confirms it, measured
            ours = True  # ~0.2 s later, already Cancelled at the first read)
        except Exception as e:  # refused: it finished meanwhile (filled, or cancelled by someone
            ours = not (isinstance(e, ApiError) and e.definite)  # else); no answer: likely taken
        o = self._settle(oid, time.time() + LATE)
        if o["status"] not in DONE:
            # tastytrade won't take the cancel: the order works on there, and the row shows it
            # (summary()) from here, never "rejected" (_watch_stray reads it until it is done)
            self.stray, self.stray_at = self._stray_state(o), stamp(o) or 0
            raise RuntimeError(f"order {oid} still {o['status']} after cancel; stopped")
        return o, ours

    @staticmethod
    def _stray_state(o):
        """What the row shows of an order left working at the broker: its own status and whether
        tastytrade takes a cancel for it (the list's x)."""
        return {"id": o["id"], "status": o["status"], "cancellable": bool(o.get("cancellable"))}

    def _finished(self, o):
        """o, heard to be done, as a direct read gives it (its fills count); the one heard if that
        read fails or is behind it."""
        if self.state is None:
            return o  # (it was a direct read)
        try:
            got = self._settle(o["id"], time.time() + LATE)
        except Exception:
            return o
        return got if got["status"] in DONE else o

    def _watch(self, o, token):
        """Work order o until it is done, cancelled here, or outbid: every new quote, as soon as
        it is read, is checked with keep() at once. Its status is looked up at least every 0.1 s in
        what the session holds (state(): no request), so a fill ends the run as soon as the
        account stream pushes it. token: the book it was priced from (one that came while it was
        being placed is checked first). Returns (its last state, the book that showed it outbid or
        None)."""
        while True:
            if self.cancelled:
                return get(o["id"]), None
            try:
                o = (self.state or get)(o["id"]) or o
            except Exception:  # a status read failed: it was last seen working, so the row
                self.stray = self._stray_state(o)  # shows that, not "rejected"
                raise
            if o["status"] in DONE:
                return self._finished(o), None
            new = self.books.wait_new(self.inst, token, 0.1)
            if new != token:
                token = new
                q = self.books.latest(self.inst)  # (the book that just came, not another read)
                book = (*(q or ()), None, None, None, None)[:4]  # (none: moves nothing)
                if not self.keep(self.price, *book):
                    return o, book

    def run(self):
        self.books.watch(self.inst, first=True)  # (the shared quote read is timed to it)
        left = None  # an order it placed and never saw finish (the run stops: it may still fill)
        try:
            book = None  # a book without any order of ours to price from (None: read one)
            while not self.cancelled and self.filled() < self.quantity:
                if book is None:
                    token = self.books.token(self.inst)  # (before the book: none after it is missed)
                    book = self.book()
                while not usable(book[0], book[1]) and not self.cancelled:  # (wait for a usable one)
                    self.stopped.wait(BAD_WAIT)
                    token = self.books.token(self.inst)
                    book = self.book()
                if self.cancelled:
                    break
                self.price = self.inst.mid(book[0], book[1], self.side)  # toward the fill side
                body = build(self.inst, self.side, self.quantity - self.filled(), "Limit",
                             self.child_tif, self.price, held=self.held)
                body, tags = tagged(body)
                self.tags.update(tags)  # (before it is sent: the list may see it before we do)
                o = self.send(body)
                self.children.append(o["id"])
                self.live = o["id"]
                self.on_change()
                o, shown = self._watch(o, token)  # works on through partial fills, at its price
                book = None
                ours = False  # whether this run cancelled it
                if o["status"] not in DONE:  # outbid, or cancelled by the user
                    o, ours = self._cancel_confirmed(o["id"])
                    if shown is not None:  # (the newest book, while it still shows us outbid)
                        token = self.books.token(self.inst)
                        now = (*(self.books.latest(self.inst) or ()), None, None, None, None)[:4]
                        book = now if self.outbid(now, self.price) else shown
                self.live = None
                self.fills += [(Decimal(f["fill-price"]), Decimal(str(f["quantity"])))
                               for lg in o["legs"] for f in lg.get("fills", [])]
                if o["status"] == "Rejected":
                    raise RuntimeError(o.get("reject-reason") or "rejected")
                if o["status"] != "Filled" and not ours and not self.cancelled:
                    # ended by someone else (cancelled in tastytrade's own app, expired): stop,
                    # placing another would undo what they meant
                    self.error = ("order expired; stopped" if o["status"] == "Expired" else
                                  f"order {o['status'].lower()} outside the app; stopped")
                    break
                self.on_change()
            self.status = "Filled" if self.filled() >= self.quantity else "Cancelled"
        except Exception as e:  # API error (e.g. buying power), network: stop, show why
            self.status = "Cancelled" if self.fills or isinstance(e, Unknown) else "Rejected"
            self.error = why(e) if isinstance(e, (ApiError, OSError)) else str(e)
            left = self.live  # (None: nothing was placed, or every order placed has finished)
        finally:
            self.books.unwatch(self.inst)
        self.live = None
        self.on_change()
        if left:
            self._watch_stray(left)

    def _watch_stray(self, oid):
        """The run stopped on an error with its last order perhaps still working at the broker: a
        cancel tastytrade wouldn't confirm (In Flight / Routed, not cancellable: its own trouble),
        or a status read that failed. That order is then what the row shows (summary()), looked
        at (what the session holds of it) every STRAY_EVERY s until it is done; its fills still count. The row shows it from the
        moment the run stopped (its last read, by _stray_state), so it never flashes "rejected".
        Nothing here moves or cancels it: the run is over, and auto mid never places beside an
        order that can still fill."""
        while True:
            try:
                o = self.state and self.state(oid)
                if not o or self.stray and (stamp(o) or 0) < self.stray_at:
                    o = get(oid)  # (what the session holds is older than the last read)
            except Exception:
                if self.stray is None:
                    return   # (its state was never read: the run's own status stands)
                o = None     # (keep showing the last one read; the next read may answer)
            if o is not None:
                if o["status"] in DONE:
                    return self._settled(o)
                state, self.stray_at = self._stray_state(o), stamp(o) or 0
                if state != self.stray:
                    self.stray = state
                    self.on_change()
            if self.gone.wait(STRAY_EVERY):
                return  # (quitting; the order stays at the broker)

    def _settled(self, o):
        """A stray order finished: count its fills and show how it ended (its own status, so a
        fill shows as filled and an expiry as expired), in place of the stopped run's."""
        if not self.stray:
            return  # (it was done at the first read: the run's own status and fills stand)
        self.fills += [(Decimal(f["fill-price"]), Decimal(str(f["quantity"])))
                       for lg in o["legs"] for f in lg.get("fills", [])]
        self.status = "Filled" if self.filled() >= self.quantity else o["status"]
        self.stray = None
        self.on_change()
