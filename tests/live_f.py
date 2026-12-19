"""Trading behavior against tastytrade itself: REAL orders of 1 share of F (Ford). Not part of pytest (which is offline). Run in the regular session, not while trading F by hand:

    python3 tests/live_f.py

Drives the real session code (Session.handle, as the windows and scripts do) without windows, control socket or layout file, beside a running app. guard() lets no order out but 1 share of F stock; at the end (also after a failure) whatever it placed is cancelled and the share it bought is sold. Costs the spread of a round trip, a day trade, and uses one account stream.
"""
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta
from decimal import Decimal as D
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from kurumi_trade import orders, session  # noqa: E402
from kurumi_trade.market import NY  # noqa: E402

results, placed, log = [], [], []
lose = [None]  # what place() does instead of giving the answer (once)
real = {n: getattr(orders, n) for n in ("place", "get")}


def guard(body):
    """Refuse anything but 1 share of F."""
    for o in body.get("orders", [body]):
        for lg in o["legs"]:
            if (lg["symbol"], lg["instrument-type"], int(lg["quantity"])) != ("F", "Equity", 1):
                raise SystemExit(f"guard: not 1 share of F: {lg}")


def place(body):
    guard(body)
    data = real["place"](body)
    placed.append(data["order"]["id"])
    if lose[0]:
        how, lose[0] = lose[0], None
        how()
    return data


def get(oid):
    log.append((time.monotonic(), oid))
    return real["get"](oid)


class Conn:
    """A window's end of the session: what it was sent."""

    def __init__(self):
        self.sent = []

    def send(self, m):
        self.sent.append((time.monotonic(), m))

    def last(self, op):
        return next((m for _, m in reversed(list(self.sent)) if m["op"] == op), None)


class Proc:
    pid = 0

    def poll(self):
        return None


class Below:
    """Books far below the market, moved by the test: an order priced from it can't fill."""

    def __init__(self, bid):
        self.bid, self.n, self.c = bid, 0, threading.Condition()

    def watch(self, inst, first=False): pass
    def unwatch(self, inst): pass
    def latest(self, inst): return self.bid, self.bid + D("0.02"), None, None
    def book(self, inst): return self.latest(inst)
    def token(self, inst): return self.n

    def up(self, cents):
        with self.c:
            self.bid, self.n = self.bid + D(cents) / 100, self.n + 1
            self.c.notify_all()

    def wait_new(self, inst, token, timeout):
        with self.c:
            self.c.wait_for(lambda: self.n != token, timeout)
            return self.n


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(f"{'ok  ' if ok else 'FAIL'} {name}{'  ' + str(detail) if detail != '' else ''}", flush=True)
    return ok


def until(cond, timeout=10):
    """Seconds until cond() holds, None if it doesn't within timeout."""
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if cond():
            return time.monotonic() - t0
        time.sleep(0.01)
    return None


def fills(oids):
    """Net shares of F these orders traded."""
    n = D(0)
    for oid in oids:
        o = real["get"](oid)
        for lg in o["legs"]:
            q = sum(D(str(f["quantity"])) for f in lg.get("fills", []))
            n += q if lg["action"].startswith("Buy") else -q
    return n


def main():
    orders.place, orders.get = place, get
    orders.load_hours()
    if orders.session_at(orders.instrument("F")) != "regular":
        raise SystemExit("F's regular session isn't open")
    if any(o["status"] not in orders.DONE and o["legs"][0]["symbol"] == "F" for o in orders.live()):
        raise SystemExit("F has working orders: not testing beside them")
    tmp = Path(tempfile.mkdtemp(prefix="live_f"))
    from kurumi_trade import account
    account.MISS_LOG = tmp / "misses.log"
    s = session.Session(lambda module, args: Proc())
    win = {}
    for kind, want in (("orders", ["orders"]), ("portfolio", ["account"]), ("trade", ["orders", "account"])):
        wid, win[kind] = s.open(kind), Conn()
        s.handle(win[kind], {"op": "hello", "id": wid, "want": want})
    s.account.start()
    s.conds.start()  # (conditional orders: watched as in the server, not kept in a file)
    try:
        scenarios(s, win)
    except Exception as e:
        check("no error", False, f"{type(e).__name__}: {e}")
    finally:
        clean(s)
        miss = account.MISS_LOG
        check("the stream missed nothing", not miss.exists(), miss.read_text() if miss.exists() else "")
    print(f"{sum(results)} of {len(results)} ok")
    sys.exit(not all(results))


def clean(s):
    """Nothing this run placed keeps working, and the shares it bought are sold."""
    for r in s.conds.waiting():
        s.cancel(r["id"])
    for a in list(s.auto.values()):
        a.cancel()
        until(lambda: not a.working(), 10)
    for oid in list(placed):
        if real["get"](oid)["status"] not in orders.DONE:
            try:
                s.cancel(oid)
            except Exception as e:
                print(f"     cancel {oid}: {e}")
    until(lambda: all(real["get"](o)["status"] in orders.DONE for o in placed), 10)
    if fills(placed) > 0:
        place(orders.build(orders.instrument("F"), "sell", 1, "Market", "Day", held=1))
        until(lambda: real["get"](placed[-1])["status"] in orders.DONE, 10)
    check("no order left working", all(real["get"](o)["status"] in orders.DONE for o in placed), f"{len(placed)} placed")
    check("as many F shares as before", fills(placed) == 0)


def scenarios(s, win):
    op = lambda **m: s.handle(None, {"op": "order", "symbol": "F", "quantity": 1, "tif": "Day", **m})  # noqa: E731

    def row(oid):
        m = win["orders"].last("orders")
        return next((o for o in m["orders"] if o["order_id"] == oid), None) if m else None

    def shown(oid, *status, timeout=10):
        return until(lambda: (r := row(oid)) and r["status"] in status, timeout)

    def held():
        m = win["portfolio"].last("account")
        return orders.held(m["positions"], "F")[0] if m and m["positions"] is not None else None

    check("the account stream comes up", until(lambda: s.account.stream.up, 15) is not None, s.account.stream.error or "")
    check("positions and balances reach the windows", until(lambda: held() is not None
          and win["trade"].last("account")["balances"], 10) is not None)
    time.sleep(2)  # (the reads that follow the stream coming up)
    s.books.watch(orders.instrument("F"))
    start, (bid, ask, *_) = held(), s.books.rest.get(orders.instrument("F"))
    far = (bid * D("0.95")).quantize(D("0.01"))
    check("F's quote is usable", orders.usable(bid, ask), f"{bid} / {ask}")

    # ---- refused before anything is sent ----
    n = len(placed)
    r = s.handle(None, {"op": "order", "symbol": "F", "side": "sell", "quantity": int(start) + 1, "type": "Market"}) \
        if start > 0 else op(side="buy", type="Limit", price=None)
    check("a wrong order is refused here", not r["ok"] and len(placed) == n, r.get("error"))
    r = op(side="buy", type="Limit", price=str(far), if_symbol="F", if_cmp="lte", if_price=str(ask * 2))
    check("a condition already met is refused", not r["ok"] and len(placed) == n, r.get("error"))
    r = op(side="buy", type="Limit", price=str(far), dry_run=True)
    check("a dry run places nothing", r["ok"] and len(placed) == n)

    # ---- a resting limit order, cancelled here, then one cancelled elsewhere ----
    oid = op(side="buy", type="Limit", price=str(far))["order"]["id"]
    check("a limit order under the market rests", shown(oid, "Live") is not None, row(oid) and row(oid)["status"])
    r = s.handle(None, {"op": "cancel", "order_id": oid})
    check("its cancel shows", r["ok"] and shown(oid, "Cancelled") is not None)
    oid = op(side="buy", type="Limit", price=str(far))["order"]["id"]
    shown(oid, "Live")
    orders.cancel(oid)  # (past the session, as from tastytrade's own app: only the push tells)
    t = shown(oid, "Cancelled")
    check("a cancel made elsewhere shows by itself", t is not None and t < 3, t and f"{t:.2f} s")

    # ---- an order whose answer is lost, or late: placed once, found by its ID ----
    def lost():
        raise OSError("timed out (made up)")
    n = len(placed)
    for what, how in (("lost", lost), ("very late", lambda: time.sleep(20))):
        lose[0] = how
        t0 = time.monotonic()
        r = op(side="buy", type="Limit", price=str(far))
        t = time.monotonic() - t0
        oid = r["order"]["id"] if r["ok"] else None
        check(f"an order whose answer is {what} is found", oid == placed[-1] and t < 4 and not s.unsure,
              f"{t:.2f} s {r.get('error', '')}")
        s.handle(None, {"op": "cancel", "order_id": placed[-1]})
        shown(placed[-1], "Cancelled")
    check("and was placed once", len(placed) == n + 2)
    lose[0] = lost
    found, s.feed.tagged = s.feed.tagged, lambda tags: None  # (hidden: as if tastytrade didn't show it)
    out = []
    threading.Thread(target=lambda: out.append(op(side="buy", type="Limit", price=str(far))), daemon=True).start()
    t = until(lambda: any("outcome unknown" in p for p in s.problems()), 6)
    found_now = bool(out)
    check("unknown: an error on the board", t is not None and not found_now, f"{t or -1:.2f} s {list(s.unsure.values())}")
    s.feed.tagged = found
    check("until it shows up", until(lambda: out, 5) is not None and out[0]["ok"] and not s.unsure, list(s.unsure.values()) or "")
    s.handle(None, {"op": "cancel", "order_id": placed[-1]})
    shown(placed[-1], "Cancelled")

    # ---- held here: a condition, a send time ----
    n = len(placed)
    rid = op(side="buy", type="Limit", price=str(far), if_symbol="F", if_cmp="gte", if_price=str((ask * 2).quantize(D("0.01"))))["conditional"][0]["order_id"]
    check("a conditional order waits here, nothing of it at tastytrade", row(rid)["status"] == "Contingent" and len(placed) == n)
    s.cancel(rid)
    check("and cancels", row(rid)["status"] == "Cancelled")
    when = (datetime.now(NY) + timedelta(seconds=10)).replace(microsecond=0)
    rid = op(side="buy", type="Limit", price=str(far), after=when.strftime("%H:%M:%S"))["conditional"][0]["order_id"]
    check("an order to send later waits here", row(rid)["status"] == "Contingent" and len(placed) == n)
    t = until(lambda: s.conds.items[rid]["status"] == "done", 30)
    late = s.conds.items[rid].get("done_at", 0) - when.timestamp()
    check("and is placed as its time comes", t is not None and len(placed) == n + 1 and shown(placed[-1], "Live") is not None
          and 0 <= late < 2, f"at tastytrade {late:.2f} s after it")
    if len(placed) == n + 1:
        s.cancel(placed[-1])
        shown(placed[-1], "Cancelled")

    # ---- auto mid outbid (books 5% under the market: no fill) ----
    market, below = s.books, Below(far)
    s.books = below
    aid = op(side="buy", type="Auto Mid")["auto"]["order_id"]
    s.books = market
    run = s.auto[aid]
    until(lambda: run.live and s.feed.state(run.live) and s.feed.state(run.live)["status"] == "Live")
    first, log0 = run.live, len(log)
    check("auto mid bids the mid of its book", run.price == far + D("0.01"), run.price)
    time.sleep(2)
    check("it stays while nobody bids more, without status reads", run.live == first and len(log) == log0)
    t0 = time.monotonic()
    below.up(4)
    t = until(lambda: run.live and run.live != first)
    check("outbid: cancelled, then placed at the new mid", t is not None and run.price == far + D("0.05")
          and real["get"](first)["status"] == "Cancelled", f"{time.monotonic() - t0:.2f} s")
    r = row(aid)
    check("both orders show as one row", r and r["status"] == "Live" and not row(first) and not row(run.live))
    s.handle(None, {"op": "cancel", "order_id": aid})
    check("its cancel ends the run", until(lambda: not run.working()) is not None and run.status == "Cancelled"
          and shown(aid, "Cancelled") is not None and real["get"](run.children[-1])["status"] == "Cancelled", run.error or "")

    # ---- an auto mid order cancelled elsewhere ----
    s.books = below
    aid = op(side="buy", type="Auto Mid")["auto"]["order_id"]
    s.books = market
    run = s.auto[aid]
    until(lambda: run.live and s.feed.state(run.live) and s.feed.state(run.live)["status"] == "Live")
    first = run.live
    orders.cancel(first)
    t = until(lambda: not run.working(), 5)
    time.sleep(1)
    check("its order cancelled elsewhere stops the run", t is not None and run.children == [first]
          and shown(aid, "Cancelled") is not None, run.error)

    # ---- a real round trip by auto mid ----
    def auto(side):
        n, t0 = len(win["trade"].sent), time.monotonic()
        a = s.auto[op(side=side, type="Auto Mid")["auto"]["order_id"]]
        t = until(lambda: not a.working(), 120)
        if t is None:
            a.cancel()
            until(lambda: not a.working(), 10)
        b, k, *_ = market.latest(orders.instrument("F"))
        px = a.summary()["fill_price"]
        ok = check(f"auto mid {side}s a share", a.status == "Filled" and a.filled() == 1
                   and abs(D(px) - (b + k) / 2) < D("0.10"), f"{px} in {t or 0:.1f} s, {len(a.children)} order(s), {a.error or b}")
        return ok, n, t0
    ok, n, t0 = auto("buy")
    if not ok:
        return
    t = until(lambda: held() == start + 1, 10)
    check("the new position reaches the windows", t is not None and t < 3, f"{t or -1:.2f} s after the run ended")

    # ---- closing it: a stop, a bracket, too many ----
    r = s.handle(None, {"op": "order", "symbol": "F", "side": "sell", "quantity": int(start) + 2, "type": "Market"})
    check("closing more than held is refused", not r["ok"], r.get("error"))
    r = op(side="sell", type="Stop", stop=str(far))
    check("a stop under the market rests", r["ok"] and shown(r["order"]["id"], "Live", "Contingent") is not None, r.get("error", ""))
    if r["ok"]:
        s.cancel(r["order"]["id"])
        shown(r["order"]["id"], "Cancelled")
    # ---- conditional orders, held here: a stop and a take profit beside a stop resting at tastytrade ----
    hi, lo = (ask * D("1.05")).quantize(D("0.01")), far
    stop = op(side="sell", type="Stop", stop=str(lo - D("0.05")))  # the backup at tastytrade
    r = op(side="sell", type="Limit", price=str(hi), if_symbol="F", if_gte=str(hi), if_lte=str(lo))
    ids = [o["order_id"] for o in r.get("conditional", [])]
    check("two conditional orders wait here, nothing of them at tastytrade", len(ids) == 2 and stop["ok"]
          and all(row(i) and row(i)["status"] == "Contingent" and row(i)["action"] == "Sell to Close" for i in ids), r.get("error", ""))
    if len(ids) == 2 and stop["ok"]:
        shown(stop["order"]["id"], "Live", "Contingent")
        rec = s.conds.items[ids[0]]  # its condition met (the price can't be moved: triggered by hand, as step() does)
        with s.conds.lock:
            rec["status"] = "firing"
            s.conds.busy.add(("F", "sell"))
        n = len(placed)
        s.conds.fire(rec, "Day", hi)
        sent = real["get"](placed[-1]) if len(placed) == n + 1 else {}
        check("triggered: the resting stop is cancelled first, then its closing order is sent",
              shown(stop["order"]["id"], "Cancelled") is not None and sent.get("status") in ("Live", "Routed", "Received")
              and sent["legs"][0]["action"] == "Sell to Close" and rec.get("order") == placed[-1], f"{rec.get('error') or sent.get('status')}")
        check("and the board says which order it cancelled", any(f"cancelled #{stop['order']['id']}" in t for t in s.conds.notes.values()))
        if sent:
            s.cancel(placed[-1])
            shown(placed[-1], "Cancelled")
        s.cancel(ids[1])
        check("the other is cancelled by its x", row(ids[1])["status"] == "Cancelled")
    elif stop["ok"]:
        s.cancel(stop["order"]["id"])

    # ---- the stream drops ----
    a = s.account
    off = a.stream.wanted
    a.stream.wanted = lambda: False  # (it doesn't reconnect)
    a.stream.restart()
    check("a dropped stream is noticed", until(lambda: not a.stream.up, 10) is not None)
    oid = op(side="buy", type="Limit", price=str(far))["order"]["id"]
    shown(oid, "Live")
    orders.cancel(oid)
    t = shown(oid, "Cancelled")
    check("without it a cancel elsewhere still shows", t is not None and t < 3, t and f"{t:.2f} s")
    auto("sell")
    t = until(lambda: held() == start, 10)
    check("and the closed position too", t is not None, f"{t or -1:.2f} s after the run ended")
    a.stream.wanted = off
    check("the stream comes back", until(lambda: a.stream.up, 20) is not None)
    time.sleep(4)
    check("and nothing changed by that", held() == start and not s.feed.error and not a.problems(), a.problems() or "")
    s.books.unwatch(orders.instrument("F"))


if __name__ == "__main__":
    main()
