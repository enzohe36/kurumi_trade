"""Symbol boxes: tastytrade's symbol search and what a panel keeps of a box (the page draws it and its suggestions: static/ui.js SymbolBox).

Type a symbol or name: suggestions drop down; Enter / click picks. Exact symbols work too (spy, /nnq, /NNQZ6, .spy261218c730, btc/usd). An exact stock / index the search leaves out is added first (cl: Colgate, above /CL), so Enter opens it. on_pick(text) gets the pick; the panel resolves it, then calls show(symbol) once it is showing it, or failed(reason) if it can't: the box flashes red and the reason drops down under it in red, until the next click or key. A search that fails says so under the box and on the board ("symbol search") until a search works again.
"""
import re
import threading
import time
from decimal import Decimal

from .. import market, orders
from ..api import ApiError, access_token, request, why
from ..timing import LATE

FULL_SYMBOL_CHARS = 24  # the long box: the longest symbols, futures options ("./ESZ6 EW2Z6 261211C6040"), in full (trade's value boxes)
BOX_SYMBOL = ".GOOGL261209C282.5"  # the symbol a symbol search box shows in full: an equity option
BOX_CHARS = len(BOX_SYMBOL) + 1     # the box: BOX_SYMBOL and a char more
LIST_CHARS = 9  # a list box: the text it holds in full ("watchlist", "portfolio"; a longer one, "minicharts", is cut with "…" in the box and in full in its list)
KINDS = {"Index": "index", "Future": "future", "Cryptocurrency": "crypto"}


def exact_first(q, items):
    """Search results with the exact stock / index of the typed text first: tastytrade's search can leave it out (CL: /CL crude oil, no Colgate), and Enter opens an exact match."""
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


def _root_of(sym):
    """A futures symbol's root: /ESZ6 -> /ES, /ES -> /ES."""
    s = str(sym).upper()
    m = market.FUT_ROOT.match(s)
    return f"/{m.group(1)}" if m else s if s.startswith("/") else None


def futures_listed(q, items, access=None):
    """Search results with a futures product the typed text names (/ES, /ESZ: it starts with "/" and the product code) as its generic root first, then its listed contracts by expiration (the nearest first; those matching the typed text), in place of tastytrade's contracts, which come alphabetically, expired-looking years first (/ESH0 is 2030, closing only), so the months traded now fell outside the list. A root picks the front contract (trade, chart) or the root itself (watchlist); a contract that contract."""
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
                {"symbol": root, "description": (listed[0].get("future-product") or {}).get("description"), "instrument-type": "Future"})  # (the product's name, as tastytrade's own root row has it)
    contracts = [contract_row(f) for f in sorted(listed, key=lambda f: f.get("expiration-date", "")) if f["symbol"].upper().startswith(Q)]
    rest = [it for it in items if not (it.get("instrument-type") == "Future"
                                       and _root_of(it["symbol"]) == root)]
    return [head] + contracts + rest


def contract_row(f):
    """A listed futures contract as a suggestion: in words (orders.future_label). Nothing says that it is closing only (the list's description is a fixed width): the portfolio's reminders do for a position, tastytrade's refusal for an order."""
    return {"symbol": f["symbol"], "description": orders.future_label(f) or "", "instrument-type": "Future"}


def in_words(items, access):
    """Search results with every futures contract in words (orders.future_label), whichever product it is of and whatever was typed: tastytrade's own text for one ("Volatility Index June 2027") stood among rows that read "/VXM 01/20/2027" (typing /VXM lists the mini's contracts, and tastytrade adds /VXM27, the June /VX), and a text that names no product (/M) listed only tastytrade's. Their listings in one request (kept), the ones those leave out in one more; one tastytrade doesn't answer for, or a listing that can't be read, stays as tastytrade has it."""
    codes = sorted({m.group(1) for it in items if it.get("instrument-type") == "Future" and (m := market.FUT_ROOT.match(str(it["symbol"]).upper()))})
    if not codes:
        return items
    try:
        listed = market.futures_contracts(codes, access)
    except (ApiError, OSError, KeyError):
        return items
    by = {f["symbol"].upper(): f for fs in listed.values() for f in fs or []}
    more = sorted({it["symbol"].upper() for it in items if it.get("instrument-type") == "Future" and market.FUT_ROOT.match(str(it["symbol"]).upper())} - set(by))
    if more:  # contracts tastytrade's search has that its product listings leave out (the far ones, not active yet: /MNQH8): asked for by symbol, together
        try:
            got = request("GET", "/instruments/futures?" + "&".join("symbol[]=" + s.replace("/", "%2F") for s in more), access)["data"]["items"]
            by.update({f["symbol"].upper(): f for f in got})
        except (ApiError, OSError, KeyError):
            pass
    return [contract_row(by[it["symbol"].upper()]) if it.get("instrument-type") == "Future" and it["symbol"].upper() in by else it for it in items]


def option_chain(q):
    """The chain an option symbol being typed belongs to, or None: ".SPY2612" -> SPY's, ".SPXW26" -> SPX's (a weekly root: its letters less the last), "./ESZ6 EW" -> /ES's (the contract typed so far: /ES, /ESZ, /ESZ6)."""
    if q.startswith("./"):
        t = q[2:].split(" ")[0][:6]
        tries = ["/" + t[:n] for n in range(len(t), max(0, len(t) - 3), -1)]
    else:
        t = re.match(r"[A-Z]*", q[1:]).group()
        tries = [t, t[:-1]] if len(t) > 1 else [t]
    for u in tries:
        if len(u.strip("/")) < 1:
            continue
        try:
            return orders.chain(u)
        except LookupError:
            pass
    return None


def options(q, limit=10, now=None):
    """Options whose symbol starts with the typed text (a "." first: .SPY261218C7, ./ESZ6 EW2Z6 2612; as lists show them, orders.short_symbol), the nearest expiration first and in it the strikes nearest its underlying's last price (the call, then the put): .SPY alone lists the options at the money of the nearest expiration still trading (options.open_expirations). Without a last price: from the middle strike."""
    Q = q.strip().upper()
    ch = option_chain(Q)
    from .options import open_expirations  # (it imports this module)
    out, spots = [], {}
    for e in open_expirations((ch or {}).get("expirations", []), now):  # (an expired one is listed a while longer)
        rows = [(k["strike"], side, orders.short_symbol(k[side])) for k in e["strikes"] for side in ("call", "put") if k.get(side)]
        rows = [r for r in rows if str(r[2]).upper().startswith(Q)]
        if not rows:
            continue
        key = (e["underlying"], e["underlying_type"])
        if key not in spots:
            try:
                spots[key] = orders.last_price(*key)
            except (ApiError, OSError, KeyError):
                spots[key] = None
        ks = sorted({Decimal(str(r[0])) for r in rows})
        spot = spots[key] if spots[key] is not None else ks[len(ks) // 2]
        rows.sort(key=lambda r: (abs(Decimal(str(r[0])) - spot), r[1]))
        out += [{"symbol": sym, "description": orders.option_label(sym) or "", "kind": "option"} for _, _, sym in rows[:limit - len(out)]]
        if len(out) >= limit:
            break
    return out


def search(q):
    """The suggestions for the typed text, as the box lists them: [{"symbol", "description", "kind"}]. tastytrade's search; an option symbol being typed (a "." first): the options it could become (options())."""
    if q.strip().startswith("."):
        return options(q)
    items = exact_first(q, request("GET", f"/symbols/search/{q.replace('/', '%2F')}", access_token())["data"]["items"])
    return [{"symbol": it["symbol"], "description": it.get("description") or "",
             "kind": "etf" if it.get("etf") else KINDS.get(it.get("instrument-type"), "stock")}  # (every row says what it is)
            for it in in_words(futures_listed(q, items)[:10], access_token())]


class Box:
    """A panel's symbol box `name`: part "box:<name>" ({"symbol", "hint", "size", "clearable"}). size: "default" (BOX_CHARS), "watch", "chart" (narrower, widening with the panel), "long" (a form's value box). clearable: emptied and confirmed, it picks ""."""

    def __init__(self, panel, name, symbol, on_pick, hint="symbol", size="default", clearable=False):
        self.panel, self.name, self.on_pick = panel, name, on_pick
        self.symbol, self.conf = symbol or "", {"hint": hint, "size": size, "clearable": clearable}
        self.picked = None  # being resolved: shown in the box until show() / failed()
        self.seq = 0
        panel.boxes[name] = self
        self.send()

    def send(self):
        self.panel.put(f"box:{self.name}", {"symbol": self.symbol, "picked": self.picked, **self.conf})

    def show(self, symbol):
        """The panel now shows symbol."""
        self.symbol, self.picked = symbol or "", None
        self.send()

    def pending(self, text):
        """A pick (the box's, or from elsewhere: a link group) is being resolved."""
        self.picked = str(text).upper()
        self.send()

    def failed(self, reason=None):
        """The pick couldn't be opened: the box flashes it in red, then shows the symbol again; the reason (default "not found") drops down under it until the next click or key."""
        raw, self.picked = self.picked or "", None
        text = reason or "not found"
        named = raw and raw.upper() in text.upper()  # the reason names it already (VIX: ...)
        self.panel.emit("boxfail", box=self.name, text=text if named or not raw else f"{raw}: {text}")
        self.send()

    def picked_by_user(self, text):
        text = str(text or "").strip()
        if text:
            self.pending(text)
            self.on_pick(text)
        elif self.conf["clearable"]:
            self.picked = None
            self.on_pick("")

    def search(self, q, seq):
        """The suggestions for q, sent to the page as {"sugg": box, seq, items} (or error: why the search failed). No answer in LATE s: said so; suggestions that come later still replace that, while the same text is being asked for."""
        self.seq = seq
        done = threading.Event()
        panel = self.panel

        def answer(items=None, error=None):
            if seq != self.seq or done.is_set() and error:  # (suggestions that come after "no answer" are still shown: an option's chain can take longer the first time)
                return
            done.set()
            panel.call(lambda: panel.link.health("search", f"symbol search: {error}" if error else None))
            panel.emit("sugg", box=self.name, seq=seq, **({"error": error} if error else {"items": items}))

        def work():
            try:
                answer(items=search(q))
            except Exception as e:  # any failure says so (a dead thread left the box waiting, silent)
                answer(error=why(e))

        def wait():
            time.sleep(LATE)
            answer(error=f"no answer in {LATE:g} s")
        threading.Thread(target=work, daemon=True).start()
        threading.Thread(target=wait, daemon=True).start()
