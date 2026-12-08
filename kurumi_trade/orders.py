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
from datetime import datetime, timedelta, timezone
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal, InvalidOperation

from .api import ApiError, access_token, request
from .market import (FUT_ROOT, clear_futures, futures_contract, futures_contracts, pick_contract,
                     symbol_kind)

TYPES = ["Limit", "Market", "Stop", "Stop Limit"]
TIFS = ["Day", "GTC", "Ext", "GTC Ext", "Ext Overnight", "GTC Ext Overnight", "IOC"]
AUTO_MID = "Auto Mid"  # not an API type: a loop of mid-price limit orders (AutoMid)
TYPE_LABEL = {AUTO_MID: "auto mid", "Limit": "limit", "Market": "market", "Stop Limit": "stop limit",
              "Stop": "stop market"}
# time in force as the trade window splits it: time (day / gtc) and session (ext, ovn)
TIF_LABEL = {"Day": "day", "GTC": "gtc", "Ext": "day ext", "GTC Ext": "gtc ext",
             "Ext Overnight": "day ovn", "GTC Ext Overnight": "gtc ovn", "IOC": "ioc"}
DONE = {"Filled", "Cancelled", "Expired", "Rejected", "Removed", "Partially Removed"}
OPTIONS = ("Equity Option", "Future Option")
SESSIONS = ("regular", "extended", "overnight")  # each wider than the one before (contains it)
TIF_SESSION = {"Day": "regular", "GTC": "regular", "IOC": "regular", "Ext": "extended", "GTC Ext": "extended",
               "Ext Overnight": "overnight", "GTC Ext Overnight": "overnight"}
SESSION_TTL = 3600.0  # seconds a symbol's session rules are reused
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
        m = (Decimal(str(bid)) + Decimal(str(ask))) / 2
        t = self.tick_at(m)
        how = {None: ROUND_HALF_UP, "buy": ROUND_CEILING, "sell": ROUND_FLOOR}[side]
        return ((m / t).to_integral_value(how) * t).quantize(t)

    def average(self, p):
        """An average price (of several fills) as text: rounded to the tick's decimals (stocks:
        cents, 4 decimals below $1) but not snapped to the tick, since averages lie between."""
        p = Decimal(str(p))
        d = self.decimals(p)
        return f"{p.quantize(Decimal(1).scaleb(-d), ROUND_HALF_UP):,.{d}f}"

    def decimals(self, p=None):
        least = 2 if self.type == "Equity" or self.option else 0  # stock and option prices: cents
        return max(least, -self.tick_at(p).normalize().as_tuple().exponent)

    def __repr__(self):
        return f"Instrument({self.type}, {self.symbol})"


_instruments = {}


def instrument(raw):
    """Typed or streamer symbol (F, /MES, /MESZ6, /MESZ26:XCME; options: SPY   261218C00600000,
    .SPY261218C600, ./ESZ6 EW2Z6 261211C6040) -> Instrument. LookupError for unknown symbols and
    kinds that can't be ordered here (crypto, indexes)."""
    if isinstance(raw, Instrument):
        return raw
    s = str(raw).strip().upper()
    if s not in _instruments:
        access = access_token()
        if (opt := option_instrument(s)) is not None:
            _instruments[s] = opt
        elif s.startswith("/"):
            f = futures_contract(s, access)  # symbol, streamer symbol and tick from one request
            _instruments[s] = Instrument("Future", f["symbol"], Decimal(f["tick-size"]),
                                         f["streamer-symbol"])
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
FRONT_TTL = 900.0  # seconds a root's front contract is reused before it is looked up again (rolls)
_fronts = {}       # root -> (monotonic time, Instrument)


def future_root(symbol):
    """/NNQZ6 -> /NNQ; a root (or anything else) -> None."""
    m = FUT_ROOT.match(str(symbol).upper())
    return f"/{m.group(1)}" if m else None


def is_future_root(symbol):
    """/NNQ (no contract month), not /NNQZ6."""
    s = str(symbol).upper()
    return s.startswith("/") and not s.startswith("./") and future_root(s) is None


def fronts(roots):
    """Front contracts of several futures roots in one request: root -> Instrument, leaving out
    a root with nothing listed. Roots whose contract is still fresh come from the cache.
    front() costs a request per root; this is what a list of them should use."""
    want = [str(r).upper() for r in roots]
    now = time.monotonic()
    out, todo = {}, []
    for r in want:
        got = _fronts.get(r)
        if got and now - got[0] < FRONT_TTL:
            out[r] = got[1]
        else:
            todo.append(r)
    if not todo:
        return out
    by = futures_contracts([r[1:] for r in todo], access_token())
    for r in todo:
        pick = pick_contract(by.get(r[1:]) or [])
        if pick is None:
            continue
        inst = Instrument("Future", pick["symbol"], Decimal(pick["tick-size"]), pick["streamer-symbol"])
        _instruments[r] = inst  # as instrument(): a root keeps its contract until front() rolls it
        _fronts[r] = (time.monotonic(), inst)
        out[r] = inst
    return out


def front(root):
    """The front contract (tastytrade's active month, else the nearest still trading) of a
    futures root, looked up again after FRONT_TTL so a roll shows (instrument() keeps a root's
    contract for the whole session). LookupError if there is none."""
    root = root.upper()
    got = _fronts.get(root)
    if got and time.monotonic() - got[0] < FRONT_TTL:
        return got[1]
    _instruments.pop(root, None)
    inst = instrument(root)
    _fronts[root] = (time.monotonic(), inst)
    return inst


# ---- options ----
OCC = re.compile(r"^([A-Z0-9]{1,6}) *(\d{6})([CP])(\d{8})$")         # SPY   261218C00600000
EQ_STREAMER = re.compile(r"^\.([A-Z0-9]{1,6})(\d{6})([CP])(\d+(?:\.\d+)?)$")  # .SPY261218C600
FUT_OPTION = re.compile(r"^\./([A-Z0-9]+?)[FGHJKMNQUVXZ]\d{1,2} ")      # ./ESZ6 EW2Z6 261211C6040
CHAIN_TTL = 600.0  # seconds a fetched chain is reused
_chains = {}       # underlying -> (monotonic time, chain())
_chains_lock = threading.Lock()


def _ticks(tick_sizes):
    return [(Decimal(t["threshold"]) if t.get("threshold") else None, Decimal(t["value"])) for t in tick_sizes]


def chain(underlying, fresh=False):
    """The option chain of a stock / ETF / index (SPY, SPX) or futures product (/ES, /ESZ6):
    {"underlying", "kind": "Equity Option" | "Future Option", "hidden": non-standard chains
    left out (adjusted after splits etc.: not 100 shares), "expirations": [{"date", "root",
    "underlying" (its quote symbol), "underlying_type" (QUOTE_KIND key), "settlement",
    "stops" (datetime or None), "ticks", "strikes": [{"strike", "call", "put", "call_streamer",
    "put_streamer"}]}] sorted by date}. Cached CHAIN_TTL s. LookupError if it has no options."""
    u = underlying.strip().upper()
    if u.startswith("/"):
        m = FUT_ROOT.match(u) or re.match(r"^/([A-Z0-9]+)$", u)
        key = "/" + m.group(1) if m else u
    else:
        key = u
    with _chains_lock:
        hit = _chains.get(key)
        if hit and not fresh and time.monotonic() - hit[0] < CHAIN_TTL:
            return hit[1]
    access = access_token()
    exps, hidden = [], 0
    if key.startswith("/"):
        try:
            d = request("GET", f"/futures-option-chains/{key[1:]}/nested", access)["data"]
        except ApiError:
            raise LookupError(f"no options for {key}") from None
        for oc in d.get("option-chains", []):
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
            items = request("GET", f"/option-chains/{key}/nested", access)["data"]["items"]
        except ApiError:
            raise LookupError(f"no options for {key}") from None
        utype = "Index" if symbol_kind(key, access) == "index" else "Equity"
        for c in items:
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
        _chains[key] = (time.monotonic(), out)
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
        except ApiError:
            raise LookupError(f"no option {s.strip()}") from None
        under, kind = d["underlying-symbol"], "Equity Option"
    elif (m := FUT_OPTION.match(s)):
        under, kind = "/" + m.group(1), "Future Option"
    else:
        return None
    for e in chain(under)["expirations"]:
        for x in e["strikes"]:
            for side in ("call", "put"):
                if x[side] == s:
                    inst = Instrument(kind, s, streamer=x[f"{side}_streamer"], ticks=e["ticks"])
                    inst.underlying, inst.expiration = chain(under)["underlying"], f"{e['date']} {e['root']}"
                    return inst
    raise LookupError(f"option {s.strip()} not in the {under} chain")


_sessions = {}  # stock / underlying symbol -> (monotonic time, instruments/equities data)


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
    hit = _sessions.get(sym)
    if not hit or time.monotonic() - hit[0] > SESSION_TTL:
        try:
            d = request("GET", f"/instruments/equities/{urllib.parse.quote(sym, safe='')}", access_token())["data"]
        except (ApiError, OSError, KeyError):
            return None
        hit = _sessions[sym] = (time.monotonic(), d)
    d = hit[1]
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
    hours = _option_sessions(_sessions[inst.underlying][1], inst.type)
    ses = next((hours[s] for s in ("overnight", "extended") if s in hours), None)
    try:
        o, c = (datetime.fromisoformat(x.replace("Z", "+00:00")).astimezone(NY) for x in ses)
    except (TypeError, ValueError, AttributeError):
        return None
    return o.strftime("%H:%M"), (c.date() - o.date()).days, c.strftime("%H:%M")


def auto_session(inst, type):
    """The session an "auto" order goes in: the widest inst trades in (sessions()), for limit
    orders (auto mid too: limits); market and stop orders: regular (outside it orders are
    limit only)."""
    allowed = sessions(inst) or ["regular"]
    return allowed[-1] if type in ("Limit", AUTO_MID) else "regular"


def clear_caches():
    """Forget looked-up instruments, option chains, session rules and listed futures contracts
    (a refresh)."""
    _instruments.clear()
    _sessions.clear()
    _fronts.clear()
    clear_futures()
    with _chains_lock:
        _chains.clear()


def _inst(x):
    """An Instrument, or a plain stock symbol (no lookup)."""
    return x if isinstance(x, Instrument) else Instrument("Equity", str(x).upper())


def position(inst):
    """Signed quantity held (long > 0, short < 0) and its average open price."""
    inst = _inst(inst)
    items = request("GET", f"/accounts/{account()}/positions", access_token())["data"]["items"]
    for p in items:
        if p["symbol"] == inst.symbol and p["instrument-type"] == inst.type:
            q = Decimal(str(p["quantity"]))
            return (-q if p.get("quantity-direction") == "Short" else q), Decimal(p["average-open-price"])
    return Decimal(0), None


def quote(inst):
    """(bid, ask) now, from the REST market data snapshot."""
    inst = _inst(inst)
    sym = urllib.parse.quote(inst.symbol, safe="/")
    q = request("GET", f"/market-data/by-type?{QUOTE_KIND[inst.type]}={sym}", access_token())["data"]["items"][0]
    return Decimal(q["bid"]), Decimal(q["ask"])


def to_tick(p):
    """A price on the stock tick grid (0.01, below $1 0.0001), halves rounded up."""
    return Instrument("Equity", "").to_tick(p)


def buying_power(inst=None):
    """What an order can use (after working orders): equity buying power for stocks,
    derivative buying power for futures and options."""
    b = request("GET", f"/accounts/{account()}/balances", access_token())["data"]
    deriv = inst is not None and _inst(inst).type != "Equity"
    return Decimal(b["derivative-buying-power" if deriv else "equity-buying-power"])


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
    try:
        d = Decimal(str(v).strip())
    except (InvalidOperation, ValueError):
        raise ValueError(f"{name}: not a number") from None
    if positive and d <= 0:
        raise ValueError(f"{name} must be > 0")
    return d


def build(inst, side, quantity, type, tif, price=None, stop=None, held=0):
    """Order body for one leg. inst: Instrument or stock symbol. side: buy | sell. held: current
    signed position; it decides open vs close (selling a long closes it, selling with none opens
    a short)."""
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
    return body


def preview(body):
    """Dry run: {order, buying-power-effect, fee-calculation, order-costs, warnings}. Raises ApiError."""
    return request("POST", f"/accounts/{account()}/orders/dry-run", access_token(), body=body)["data"]


def place(body):
    """Submit for real. Same reply shape as preview(), with order.id. Raises ApiError."""
    return request("POST", f"/accounts/{account()}/orders", access_token(), body=body)["data"]


def get(oid):
    return request("GET", f"/accounts/{account()}/orders/{oid}", access_token())["data"]


def cancel(oid):
    return request("DELETE", f"/accounts/{account()}/orders/{oid}", access_token())["data"]


def summary(o):
    """Flat view of an order for the orders widget and clients."""
    leg = o["legs"][0]
    fills = [f for lg in o["legs"] for f in lg.get("fills", [])]
    filled = sum(Decimal(str(f["quantity"])) for f in fills)
    avg = sum(Decimal(f["fill-price"]) * Decimal(str(f["quantity"])) for f in fills) / filled if filled else None
    return {"order_id": o["id"], "time": o.get("received-at"), "symbol": leg["symbol"],
            "action": leg["action"], "side": "buy" if leg["action"].startswith("Buy") else "sell",
            "quantity": o.get("size", leg["quantity"]), "filled": f"{Decimal(filled).normalize():f}",
            "fill_price": None if avg is None else f"{avg.quantize(Decimal('0.0001')).normalize():f}",
            "type": o["order-type"], "tif": o["time-in-force"], "price": o.get("price"),
            "stop": o.get("stop-trigger"), "status": o["status"], "cancellable": o.get("cancellable", False),
            "error": (o.get("reject-reason") or "").strip() or None}  # why it was rejected


def live():
    """The account's orders that are working or changed today (any origin: this app, the
    website, a GTC from earlier days), as tastytrade's /orders/live returns them."""
    return request("GET", f"/accounts/{account()}/orders/live", access_token())["data"]["items"]


def ordered(items):
    """Working orders first, then finished ones; newest first within each."""
    by_time = sorted(items, key=lambda o: o["time"] or "", reverse=True)
    return [o for o in by_time if o["status"] not in DONE] + [o for o in by_time if o["status"] in DONE]


class OrderFeed:
    """The account's orders of today (live()), re-read every `interval` seconds while
    active() is true; on_change(orders) gets the full list after each change."""

    def __init__(self, on_change, fetch=None, interval=1.5, merge=None):
        self.on_change, self.interval = on_change, interval
        self.fetch = fetch or (lambda: live())
        self.merge = merge or (lambda items: items)  # e.g. AutoMid children -> one row
        self.lock = threading.Lock()
        self.refreshing = threading.Lock()  # one refresh at a time: an older fetch can't land last
        self.error = None   # the last refresh's failure, None once one succeeds (health check)
        self.ok_at = 0.0    # time.time() the last refresh succeeded
        self.orders = []  # summary() dicts, ordered()

    def list(self):
        with self.lock:
            return list(self.orders)

    def refresh(self):
        with self.refreshing:
            try:
                new = ordered(self.merge([summary(o) for o in self.fetch()]))
            except Exception as e:
                self.error = e.reasons() if isinstance(e, ApiError) else f"{type(e).__name__}: {e}"
                return  # network hiccup: next poll
            self.error, self.ok_at = None, time.time()
            with self.lock:
                changed, self.orders = new != self.orders, new
        if changed:
            self.on_change(new)

    def run(self, active):
        """Poll forever (daemon thread), only while active()."""
        while True:
            if active():
                self.refresh()
            time.sleep(self.interval)


STATUS_EVERY = 0.2  # auto mid: seconds between reads of the working order's status
REST_EVERY = 1.0    # auto mid without the live feed: seconds between REST quotes
FRESH_WAIT = 0.5    # auto mid: longest wait for a quote without the order just cancelled
FIRST_WAIT = 3.0    # auto mid: longest wait for the feed's first quote of the symbol


class AutoMid:
    """Buy / sell `quantity` at the mid: a limit order at the mid on the tick (buying: up,
    selling: down) of a book without any order of ours, watched on every live quote update
    (QuoteFeed; REST every REST_EVERY s if it isn't live) until everything is filled or cancel()
    is called. It stays (its place in line, partial fills included) while keep() holds: nobody
    better on its own side and the rounded mid unchanged. Otherwise it is cancelled, and once
    that is confirmed it is priced again from the book without it. tastytrade has no pegged
    order type and its feed no market depth, so the real mid without our order can only be read
    with the order out of the book. Every session the same way (no IOC): limit orders for that
    session (regular: Day). A cancel that can't be confirmed stops the run rather than place
    another order (two working orders could overfill). Shown as one order (summary()); its API
    orders are `children`."""

    def __init__(self, aid, inst, side, quantity, tif, held, on_change, quotes=None):
        self.inst = inst = _inst(inst)
        self.id, self.symbol, self.side, self.tif = aid, inst.symbol, side, tif
        self.quantity = int(_num(quantity, "quantity"))
        if tif not in TIFS or tif == "IOC":
            raise ValueError("auto mid rests limit orders: tif Day, GTC or an extended / overnight one, not IOC")
        build(inst, side, self.quantity, "Limit", "Day", "1", held=held)  # validate up front
        self.held, self.on_change = held, on_change
        self.ref = None  # the (bid, ask) the working order was priced from (a book without it)
        # a limit order for the order's session: Day (regular), Ext, Overnight (GTC ... -> ...)
        self.child_tif = "Day" if tif in ("Day", "GTC") else tif.replace("GTC ", "")
        self.children, self.fills = [], []  # API order ids; (price, quantity)
        self.quotes = quotes  # QuoteFeed: live bid / ask (None: the REST snapshot)
        # held from sending an order until its id is in children: the feed's merge waits on it,
        # so an order the feed already sees is never shown as a row of its own
        self.placing = threading.Lock()
        self.status, self.error, self.price, self.live = "Working", None, None, None
        self.cancelled = False
        self.time = datetime.now(timezone.utc).isoformat()
        self.action = build(inst, side, self.quantity, "Limit", "Day", "1", held=held)["legs"][0]["action"]

    def filled(self):
        return sum(q for _, q in self.fills)

    def summary(self):
        f = self.filled()
        avg = sum(p * q for p, q in self.fills) / f if f else None
        return {"order_id": self.id, "time": self.time, "symbol": self.symbol, "action": self.action,
                "side": self.side, "quantity": self.quantity, "filled": f"{Decimal(f).normalize():f}",
                "fill_price": None if avg is None else f"{avg.quantize(Decimal('0.0001')).normalize():f}",
                "type": AUTO_MID, "tif": self.tif, "price": None if self.price is None else f"{self.price:f}",
                "stop": None, "status": self.status, "cancellable": self.status == "Working",
                "error": self.error}

    def cancel(self):
        self.cancelled = True
        live = self.live
        if live:
            try:
                cancel(live)
            except Exception:
                pass  # already done; run() reads its final state

    @staticmethod
    def _refused(body, sent, slack=10):
        """Ids of today's Rejected orders matching body (symbol, action, quantity, price) that
        were received within `slack` s of `sent`: the order a refused place() left behind."""
        leg = body["legs"][0]
        try:
            items = live()
        except Exception:
            return []
        out = []
        for o in items:
            lg = o["legs"][0]
            try:
                at = datetime.fromisoformat(o["received-at"])
                same_price = Decimal(str(o.get("price"))) == Decimal(str(body.get("price")))
            except (KeyError, ValueError, ArithmeticError):
                continue
            if (o["status"] == "Rejected" and lg["symbol"] == leg["symbol"] and lg["action"] == leg["action"]
                    and int(Decimal(str(lg["quantity"]))) == int(leg["quantity"]) and same_price
                    and abs(at - sent) <= timedelta(seconds=slack)):
                out.append(o["id"])
        return out

    def _settle(self, oid, deadline):
        """Poll an order until it is done or the deadline passes; returns the last state."""
        while True:
            o = get(oid)
            if o["status"] in DONE or time.monotonic() > deadline:
                return o
            time.sleep(0.2)

    def book(self):
        """(bid, ask) now: the live feed (self.quotes, QuoteFeed) while it is live, else the
        REST snapshot."""
        q = self.quotes.get(self.inst.streamer) if self.quotes else None
        return q or quote(self.inst)

    def keep(self, price, ref, bid, ask):
        """Whether the working order at price stays. ref: the (bid, ask) its price came from, a
        book without it. The book now includes the order itself (it is the best price on its side
        whenever the spread is wider than a tick), and without market depth the price level
        under it can't be seen, so its own side is taken from ref while nobody is better than the
        order there. Buying: it stays while nobody bids above it and the mid of that bid and the
        ask now rounds to its price (an ask flickering by a tick that doesn't change the rounded
        mid doesn't cost its place in line); selling mirrored. Otherwise the real mid may have
        moved: it is cancelled and priced again from the book without it."""
        b0, a0 = ref
        if self.side == "buy":
            return bid <= price and self.inst.mid(b0, ask, "buy") == price
        return ask >= price and self.inst.mid(bid, a0, "sell") == price

    def _cancel_confirmed(self, oid):
        """Cancel oid and wait for its final state; raise (the run stops) if that can't be
        confirmed: it may still fill, so no other order may be placed beside it."""
        try:
            cancel(oid)
        except Exception:
            pass  # it finished meanwhile
        o = self._settle(oid, time.monotonic() + 5)
        if o["status"] not in DONE:
            raise RuntimeError(f"order {oid} still {o['status']} after cancel; stopped")
        return o

    def _watch(self, o):
        """Work order o until it is done, cancelled here, or the market moves (keep() false):
        every live quote update is checked as it comes (no feed: a REST quote every
        REST_EVERY s); the order's status is read every STATUS_EVERY s. Returns its last state."""
        sym, live = self.inst.streamer, self.quotes is not None
        seen = self.quotes.version(sym) if live else 0
        next_status = 0.0
        while True:
            now = time.monotonic()
            if now >= next_status:
                o = get(o["id"])
                next_status = now + STATUS_EVERY
                if o["status"] in DONE or self.cancelled:
                    return o
            if live and self.quotes.live():
                ver = self.quotes.wait(sym, seen, max(0.0, next_status - time.monotonic()))
                if ver == seen:
                    continue  # no update: time to read the order's status
                seen = ver
            else:
                time.sleep(REST_EVERY)
            bid, ask = self.book()
            if not self.keep(self.price, self.ref, bid, ask):
                return o

    def _fresh_book(self, old):
        """The book without our order just cancelled at price `old`: while the side it was on
        still shows `old`, the quote may predate the cancel (pricing from it would chase our own
        order), so wait for updates until it changes; still `old` after FRESH_WAIT s: someone
        else's order is there."""
        sym = self.inst.streamer
        end = time.monotonic() + FRESH_WAIT
        while True:
            seen = self.quotes.version(sym) if self.quotes is not None else 0
            bid, ask = self.book()
            if (bid if self.side == "buy" else ask) != old or time.monotonic() >= end:
                return bid, ask
            if self.quotes is not None and self.quotes.live():
                self.quotes.wait(sym, seen, max(0.0, end - time.monotonic()))
            else:
                time.sleep(0.1)

    def _first_quote(self):
        """Give the feed a moment (FIRST_WAIT s) to deliver the symbol's first live quote, so
        the first order is priced from it rather than the REST snapshot."""
        sym, end = self.inst.streamer, time.monotonic() + FIRST_WAIT
        while self.quotes.get(sym) is None and time.monotonic() < end:
            self.quotes.wait(sym, self.quotes.version(sym), max(0.0, end - time.monotonic()))

    def run(self):
        try:
            if self.quotes is not None:
                self.quotes.watch(self.inst.streamer)
                self._first_quote()
            old = None  # the price of our order just cancelled
            while not self.cancelled and self.filled() < self.quantity:
                bid, ask = self.book() if old is None else self._fresh_book(old)  # (no order of ours in it)
                self.price, self.ref = self.inst.mid(bid, ask, self.side), (bid, ask)  # toward the fill side
                body = build(self.inst, self.side, self.quantity - self.filled(), "Limit",
                             self.child_tif, self.price, held=self.held)
                with self.placing:
                    sent = datetime.now(timezone.utc)
                    try:
                        o = place(body)["order"]
                    except ApiError:
                        # refused (e.g. buying power): tastytrade still records a Rejected order,
                        # without telling its id; take it into this run so it isn't a row of its own
                        self.children += self._refused(body, sent)
                        raise
                    self.children.append(o["id"])
                    self.live = o["id"]
                self.on_change()
                o = self._watch(o)  # works on through partial fills, at its price
                if o["status"] not in DONE:  # the market moved, or cancelled by the user
                    o = self._cancel_confirmed(o["id"])
                    old = self.price
                self.live = None
                self.fills += [(Decimal(f["fill-price"]), Decimal(str(f["quantity"])))
                               for lg in o["legs"] for f in lg.get("fills", [])]
                if o["status"] == "Rejected":
                    raise RuntimeError(o.get("reject-reason") or "rejected")
                self.on_change()
            self.status = "Filled" if self.filled() >= self.quantity else "Cancelled"
        except Exception as e:  # API error (e.g. buying power), network: stop, show why
            self.status = "Rejected" if not self.fills else "Cancelled"
            self.error = e.reasons() if hasattr(e, "reasons") else str(e)
        finally:
            if self.quotes is not None:
                self.quotes.unwatch(self.inst.streamer)
        self.live = None
        self.on_change()
