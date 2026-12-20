"""Held orders: an ordinary order (auto mid, market or limit) the server keeps until its time has come (after: a send time) and its condition is met (another symbol's last price ≥ / ≤ a value); one of the two, or both: the condition is then watched from the send time on. Nothing of it is at tastytrade until then; then it is placed as if the user had clicked at that moment. So it only works while the server runs: tastytrade's own stop and stop limit orders are the backup that doesn't.

The rules, one place each:
- Fixed when submitted (Session.hold): symbol (a futures root: its front contract then), side, quantity, open or close (by the position then), type, limit price, time (day: until the symbol's trading day ends, expiry(); gtc: until cancelled), the session picked (none: the one open when it triggers).
- Checked (step(), after every quote read: once a second, and at the moment a send time comes) from its send time on, on a last price read from tastytrade within LATE s (a quiet or halted symbol's last price is a current answer, just an unchanged one: nothing triggers while it doesn't trade), and only while the order could be sent (tif_now(): its symbol in a session its type can use; met when that opens: sent then).
- Triggered (fire()): one at a time per symbol and side. A closing order first cancels every working order of that symbol and side, whoever placed it (tastytrade takes one closing order per position; a futures order beside it could overfill), each cancel confirmed; then the position is read, and it is sent only if it still fits. Marked fired on disk before it is sent, so a restart never sends it twice.
- The position changed, for any reason (check_fit()): a closing order for more than is held is cancelled, once a direct read of the position says the same. Opening ones are tastytrade's to refuse when sent.
- Nothing fails unseen: what ended one without the user (cancelled by the position, refused, rejected, not sent), an order it cancelled to send its own, and a stretch the server didn't run are lines on the board until dismissed (notes); what stops one for now (a cancel not confirmed, no quote) is a line while it lasts (trouble).
- Kept in a file (path), so they go on after a restart, a refresh and a quit.
"""
import json
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from . import orders
from .api import ApiError, why
from .market import NY
from .timing import LATE, PACE, age

TYPES = (orders.AUTO_MID, "Market", "Limit")  # what the server can send itself
KEEP_DONE = 24 * 3600  # s a finished one stays in the orders list
BEAT = 5.0             # s between the marks that the conditions are being watched (the beat file's time)
GAP = 30.0             # a mark this old at the start: they weren't watched meanwhile
FUT_DAY_END = (17, 0)  # a futures trading day's end, ET
STOCK_DAY_END = (20, 0)  # a stock trading day's end (the extended session's), ET, when tastytrade's times aren't there


class Hold(Exception):
    """A triggered order can't be sent yet (tried again, a line on the board meanwhile)."""


def span(s):
    s = int(s)
    return f"{s} s" if s < 120 else f"{s // 60} min" if s < 7200 else f"{s // 3600} h"


def next_weekday(now, hm):
    """The next hm (ET) on a weekday after now (epoch s)."""
    t = datetime.fromtimestamp(now, NY).replace(hour=hm[0], minute=hm[1], second=0, microsecond=0)
    while t.timestamp() <= now or t.weekday() >= 5:
        t += timedelta(days=1)
    return t.timestamp()


def expiry(inst, now):
    """When a day order of inst submitted now ends (epoch s): the end of its trading day. Stocks and their options: the extended close of the session date now belongs to (tastytrade's times, orders.load_hours: an order of the overnight session or of a weekend is the next session's), else the next weekday 20:00 ET; futures: the next weekday 17:00 ET."""
    if inst.type in ("Future", "Future Option"):
        return next_weekday(now, FUT_DAY_END)
    wins = orders._equity_windows()
    opens = {a for name, a, b in wins if name == "regular"}
    ends = sorted(b for name, a, b in wins if name == "extended" and b > now and b not in opens)  # (not the pre-market's end, the open)
    return ends[0] if ends else next_weekday(now, STOCK_DAY_END)


class Conditions:
    """session: the Session (its quotes, account, place / start_auto, feed). path: the file they are kept in (None: not kept; tests)."""

    def __init__(self, session, path=None):
        self.s, self.path = session, path
        self.lock = threading.RLock()  # (never held while calling into the session: its lock is taken first there)
        self.items = {}    # id -> its record
        self.notes = {}    # key -> a board line until dismissed
        self.note_at = {}  # key -> when it was written (the board's time for it, also after a restart)
        self.trouble = {}  # id -> why it can't be judged or sent for now
        self.busy = set()  # (symbol, side) being sent
        self.checking = set()  # ids whose fit is being confirmed
        self.retry = {}    # id -> time.time() not tried again before
        self.insts = {}    # id -> its Instrument
        self.next, self.note_n = 1, 0
        self.started = False
        self.beat_at = 0.0
        self.load()

    # ---- kept ----
    def load(self):
        if not self.path:
            return
        try:
            d = json.loads(self.path.read_text())
        except (OSError, ValueError):
            return
        self.next, self.note_n = int(d.get("next", 1)), int(d.get("note_n", 0))
        self.items = {r["id"]: r for r in d.get("items", [])}
        self.notes = dict(d.get("notes", {}))
        self.note_at = dict(d.get("note_at", {}))
        for r in self.items.values():
            if r["status"] == "firing":  # (its checks were running: judged again on the price now)
                r["status"] = "waiting"
            if r["status"] == "fired":  # it was being sent when the server stopped
                r.update(status="done", state="Triggered", done_at=time.time())
                self.note(f"{r['id']} {self.what(r)}: triggered as the server stopped; whether its order was sent isn't known: check orders")
            elif r["status"] == "done" and r.get("state") == "Triggered" and str(r.get("order", "")).startswith("auto-") and not r.get("ran"):
                r["ran"] = True  # its auto mid run was still going (step() marks the ones that ended): it isn't taken up again; its order was cancelled by a clean stop, else it rests
                if age(r.get("done_at", 0)) < KEEP_DONE:
                    self.note(f"{r['id']} {self.what(r)}: its auto mid run ended with the server: check orders")
        try:
            gap = age(self.beat_file().stat().st_mtime)
        except OSError:
            gap = 0
        if gap > GAP and any(r["status"] == "waiting" for r in self.items.values()):
            self.note(f"conditional orders weren't watched for {span(gap)}: the server wasn't running")
        self.save()

    def beat_file(self):
        return self.path.with_suffix(".beat")

    def save(self):
        if not self.path:
            return
        with self.lock:
            d = {"next": self.next, "note_n": self.note_n, "items": list(self.items.values()), "notes": self.notes,
                 "note_at": self.note_at}
            self.path.parent.mkdir(exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(d))
            tmp.replace(self.path)

    def beat(self, now):
        """Mark that the conditions are being watched now (load() tells a gap by it)."""
        if not self.path or now - self.beat_at < BEAT:
            return
        self.beat_at = now
        try:
            f = self.beat_file()
            f.touch()
            os.utime(f, (now, now))
        except OSError:
            pass

    def note(self, text):
        with self.lock:
            self.note_n += 1
            self.notes[f"note{self.note_n}"] = text
            self.note_at[f"note{self.note_n}"] = time.time()

    def dismiss(self, key):
        with self.lock:
            if self.notes.pop(key, None) is None:
                return False
            self.note_at.pop(key, None)
            self.save()
        return True

    def problems(self):
        with self.lock:
            return {**self.notes, **{f"cond:{i}": f"{i}: {t}" for i, t in self.trouble.items()}}

    # ---- the list ----
    @staticmethod
    def what(r):
        words = [r["side"], str(r["quantity"]), orders.short_symbol(r["symbol"]), orders.TYPE_CODE[r["type"]]]
        if r.get("after"):
            words.append(f"after {datetime.fromtimestamp(r['after'], NY):%m/%d/%Y %H:%M:%S}")
        if r.get("cond"):
            words.append(orders.condition_text(r["cond"]))
        return " ".join(words)

    def start(self):
        """Watch them from now on (the server's main; a session that doesn't takes none: add())."""
        self.started = True
        self.want()
        threading.Thread(target=self.run, daemon=True).start()

    def add(self, recs):
        """Take conditional orders (Session.hold made and checked them); returns their rows."""
        if not self.started:
            raise ValueError("conditional orders aren't watched in this session (only in the server)")
        now = time.time()
        with self.lock:
            for r in recs:
                r.update(id=f"if-{self.next}", status="waiting", time=datetime.now(timezone.utc).isoformat(), at=now)
                self.next += 1
                self.items[r["id"]] = r
            self.save()
            rows = [self.row(r) for r in recs]
        self.changed()
        return rows

    def cancel(self, cid):
        with self.lock:
            r = self.items.get(cid)
            if not r:
                raise ValueError(f"no order {cid}")
            if r["status"] != "waiting":
                raise ValueError(f"{cid} is {'being sent' if r['status'] in ('firing', 'fired') else 'finished'}")
            self.end(r, "Cancelled")
        self.changed()

    def end(self, r, state, error=None, note=False):  # (lock held)
        r.update(status="done", state=state, error=error, done_at=time.time())
        self.trouble.pop(r["id"], None)
        if note:
            self.note(f"{r['id']} {self.what(r)}: {state.lower()}: {error}")
        self.save()

    def changed(self):
        """Tell the quotes which symbols are needed and the windows the new list (never with the lock held)."""
        self.want()
        self.s.feed.publish()

    def waiting(self):
        with self.lock:
            return [r for r in self.items.values() if r["status"] == "waiting"]

    def closing_waiting(self):
        return any(r["closing"] for r in self.waiting())

    def want(self):
        by = {}
        for r in self.waiting():
            if r.get("cond"):
                by.setdefault(orders.QUOTE_KIND[r["cond"]["instrument-type"]], set()).add(r["cond"]["symbol"])
        snap = self.s.books.rest
        if by:
            snap.want(self, {k: sorted(v) for k, v in by.items()})
        else:
            snap.drop(self)

    @staticmethod
    def row(r):
        """r as an orders row: waiting shows as tastytrade's own held orders (Contingent: "cond")."""
        waiting = r["status"] in ("waiting", "firing", "fired")
        return {"order_id": r["id"], "time": r["time"], "symbol": r["symbol"], "itype": r["itype"],
                "underlying": r.get("underlying") or r["symbol"],
                "action": ("Sell" if r["side"] == "sell" else "Buy") + (" to Close" if r["closing"] else " to Open"),
                "side": r["side"], "quantity": r["quantity"], "filled": "0", "fill_price": None, "type": r["type"],
                "tif": orders.SESSION_TIF[(r["life"], r.get("session") or "regular")], "session": r.get("session"),
                "price": r.get("price"), "stop": None, "status": "Contingent" if waiting else r["state"],
                "cancellable": r["status"] == "waiting", "error": r.get("error"), "tag": None, "complex_id": None,
                "after": orders._iso(datetime.fromtimestamp(r["after"], timezone.utc)) if r.get("after") else None,
                "condition": {**r["cond"], "action": "route"} if r.get("cond") else None}

    def merge(self, items):
        """The orders list with the conditional orders: each a row until it triggers; the order it then placed is marked with it ("origin": the trade window that submitted it follows that order)."""
        with self.lock:
            recs = list(self.items.values())
        by_tag = {r["tag"]: r["id"] for r in recs if r.get("tag")}
        by_order = {r["order"]: r["id"] for r in recs if r.get("order") is not None}
        out = []
        for o in items:
            origin = by_tag.get(o.get("tag")) or by_order.get(o["order_id"])
            out.append({**o, "origin": origin} if origin else o)
        return out + [self.row(r) for r in recs if not (r["status"] == "done" and r["state"] == "Triggered")]

    # ---- watching ----
    def run(self):
        snap, seen = self.s.books.rest, -1
        while True:
            due = min((r["after"] for r in self.waiting() if (r.get("after") or 0) > time.time()), default=float("inf"))
            seen = snap.wait_cycle(seen, max(0.0, min(PACE, due - time.time())))  # (a send time: looked at as it comes)
            try:
                self.step()
            except Exception as e:  # (the next round tries again)
                print(f"conditions: {type(e).__name__}: {e}", flush=True)

    def inst(self, r):
        i = self.insts.get(r["id"])
        if i is None:
            i = self.insts[r["id"]] = orders.typed(r["itype"], r["symbol"])
        return i

    def tif_now(self, r, now):
        """The API time in force r would go out with now, or None while it can't be sent: its symbol in no session, or in one its type or the session picked can't use (market: regular hours only). Futures: always (as an order placed by hand)."""
        inst = self.inst(r)
        if inst.type not in ("Equity", "Equity Option"):
            return "GTC" if r["life"] == "gtc" else "Day"
        cur = orders.session_at(inst, orders.sessions(inst), now)
        if not cur or (r["type"] == "Market" and cur != "regular"):
            return None
        pick = r.get("session")
        if pick and orders.SESSIONS.index(cur) > orders.SESSIONS.index(pick):
            return None  # (now is outside the session picked)
        return orders.SESSION_TIF[(r["life"], pick or cur)]

    def last(self, r):
        """The condition symbol's last price as read within LATE s, or None (old: the board's quotes line says so; none at tastytrade: trouble)."""
        snap, sym = self.s.books.rest, r["cond"]["symbol"]
        with snap.cond:
            sent, item = snap.sent.get(sym), snap.items.get(sym)
        if sent is None or age(sent) > LATE:
            return None
        try:
            v = Decimal(str(item["last"]))
        except (TypeError, KeyError, ArithmeticError):
            v = None
        if v is None or not v.is_finite() or v <= 0:
            self.stuck(r, f"no last price for {orders.short_symbol(sym)}")
            return None
        return v

    def stuck(self, r, text):
        """Why r can't be judged or sent for now (None: it can)."""
        with self.lock:
            if text:
                self.trouble[r["id"]] = text
            else:
                self.trouble.pop(r["id"], None)

    @staticmethod
    def fits(r, held):
        """Whether a closing r can still close: no more than is held, on the side it closes."""
        can = held if r["side"] == "sell" else -held
        return Decimal(r["quantity"]) <= can

    def step(self, now=None):
        """One look at every waiting order (run(): after each quote read)."""
        now = time.time() if now is None else now
        self.beat(now)
        self.mark_runs()
        waiting = self.waiting()
        if not waiting:
            return
        ended = False
        try:
            orders.load_hours()  # (kept by the session: asked of tastytrade only once old)
        except (ApiError, OSError, KeyError):
            pass
        pos = self.s.account.positions.list() if self.s.account.message()["ok"] else None
        for r in waiting:
            if r.get("expires") and now >= r["expires"]:
                with self.lock:
                    self.end(r, "Expired")
                ended = True
                continue
            if r["closing"] and pos is not None and r["id"] not in self.checking:
                held, _ = orders.held(pos, orders.Instrument(r["itype"], r["symbol"]))
                if not self.fits(r, held):
                    self.checking.add(r["id"])
                    threading.Thread(target=self.check_fit, args=(r,), daemon=True).start()
                    continue
            if (r["symbol"], r["side"]) in self.busy or now < self.retry.get(r["id"], 0) or r["id"] in self.checking:
                continue
            if now < (r.get("after") or 0):  # (not before its send time)
                continue
            try:
                tif = self.tif_now(r, now)
            except (ApiError, OSError, LookupError, KeyError) as e:
                self.stuck(r, f"session: {why(e)}")
                continue
            self.stuck(r, None)
            if tif is None:
                continue
            last = self.last(r) if r.get("cond") else None
            if r.get("cond") and (last is None or not orders.condition_met(r["cond"], last)):
                continue
            with self.lock:
                if r["status"] != "waiting":
                    continue
                r["status"] = "firing"  # (not kept: a restart finds it waiting, and judges it on the price then)
                self.busy.add((r["symbol"], r["side"]))
            threading.Thread(target=self.fire, args=(r, tif, last), daemon=True).start()
        with self.lock:
            old = [i for i, r in self.items.items() if r["status"] == "done" and age(r.get("done_at", 0)) > KEEP_DONE]
            for i in old:
                del self.items[i]
                self.insts.pop(i, None)
            if old:
                self.save()
        if ended or old:
            self.changed()

    def mark_runs(self):
        """The auto mid runs conditional orders started that have ended: marked, so a restart says nothing about them (load())."""
        with self.lock:
            going = [r for r in self.items.values() if str(r.get("order", "")).startswith("auto-") and not r.get("ran")]
        ended = [r for r in going if (a := self.s.auto.get(r["order"])) is not None and not a.working()]
        if ended:
            with self.lock:
                for r in ended:
                    r["ran"] = True
                self.save()

    def check_fit(self, r):
        """The account shows less than r closes: read the position itself, and cancel r if it says the same (a read that fails cancels nothing; the next look tries again)."""
        try:
            held, _ = orders.position(self.inst(r))
            if self.fits(r, held):
                return
            with self.lock:
                if r["status"] != "waiting":
                    return
                self.end(r, "Cancelled", f"position is {held:f}: nothing left for it to close" if not held else
                         f"position is {held:f}: less than it closes", note=True)
            self.changed()
        except (ApiError, OSError, LookupError):
            pass
        finally:
            self.checking.discard(r["id"])

    # ---- triggered ----
    def clear_way(self, r, inst):
        """Cancel every working order of r's symbol and side, each confirmed done (Hold: one isn't, nothing is sent). Returns what was cancelled, for the board."""
        gone = []
        for a in list(self.s.auto.values()):
            if a.working() and a.symbol == r["symbol"] and a.side == r["side"]:
                a.cancel()
                end = time.time() + 2 * LATE
                while a.working() and time.time() < end:
                    time.sleep(0.05)
                if a.working():
                    raise Hold(f"triggered, not sent: {a.id} still working after its cancel")
                gone.append(a.id)
        word = "Sell" if r["side"] == "sell" else "Buy"
        for o in orders.live():
            if o["status"] in orders.DONE or not any(
                    lg["symbol"] == inst.symbol and str(lg.get("action", "")).startswith(word) for lg in o["legs"]):
                continue
            try:
                orders.cancel_complex(o["complex-order-id"]) if o.get("complex-order-id") else orders.cancel(o["id"])
            except ApiError as e:
                if not e.definite:
                    raise
            end = time.time() + LATE
            while True:
                got = orders.get(o["id"])
                if got["status"] in orders.DONE:
                    break
                if time.time() > end:
                    raise Hold(f"triggered, not sent: #{o['id']} still {got['status'].lower()} after its cancel")
                time.sleep(0.2)
            if got["status"] == "Cancelled":
                gone.append(f"#{o['id']}")
        return gone

    def fire(self, r, tif, last):
        """r's condition is met: place its order (the module's rules). Whatever happens, r ends up waiting again (to be tried again), or done with the board saying why, or placed."""
        key, rid, sent = (r["symbol"], r["side"]), r["id"], False
        try:
            inst = self.inst(r)
            held = Decimal(0)
            if r["closing"]:
                gone = self.clear_way(r, inst)
                if gone:
                    self.note(f"{rid} {self.what(r)}: cancelled {', '.join(gone)} to send its order")
                held, _ = orders.position(inst)
                if not self.fits(r, held):
                    with self.lock:
                        self.end(r, "Cancelled", f"position is {held:f} now: less than it closes", note=True)
                    return
            tag = orders.new_tag()
            body = None if r["type"] == orders.AUTO_MID else orders.build(
                inst, r["side"], r["quantity"], r["type"], tif, r.get("price"), held=held, closing=r["closing"])
            with self.lock:
                r.update(status="fired", tag=tag, fired_at=time.time(), last=None if last is None else f"{last:f}")
                self.save()  # (before anything is sent: a restart never sends it again)
            sent = True
            what = f"{rid} {r['side']} {r['quantity']} {orders.short_symbol(r['symbol'])}"
            if r["type"] == orders.AUTO_MID:
                order = self.s.start_auto(inst, {"side": r["side"], "quantity": r["quantity"], "tif": tif}, held,
                                          closing=r["closing"])["auto"]["order_id"]
            else:
                order = self.s.place({**body, "external-identifier": tag}, what)["order"]["id"]
            with self.lock:
                r.update(status="done", state="Triggered", order=order, done_at=time.time())
                self.trouble.pop(rid, None)
                self.save()
        except Hold as e:
            self.again(r, str(e))
        except Exception as e:
            lost = isinstance(e, OSError) and not isinstance(e, ApiError)
            if not sent or (lost and not orders.lost(e)):  # nothing went out (a check failed, or no network): tried again
                self.again(r, f"triggered, not sent: {why(e) if isinstance(e, (ApiError, OSError)) else e}",
                           unless=isinstance(e, (ValueError, LookupError)) or (isinstance(e, ApiError) and e.definite))
            else:
                text = e.reasons() if isinstance(e, ApiError) else why(e) if isinstance(e, OSError) else str(e)
                with self.lock:
                    self.end(r, "Cancelled" if isinstance(e, orders.Unknown) else "Rejected", text, note=True)
        finally:
            try:
                self.changed()
            finally:
                self.busy.discard(key)

    def again(self, r, text, unless=False):
        """r wasn't sent: waiting again, tried at the next look while its condition holds (the board says why meanwhile); unless: an answer that won't change (refused): ended, with a note."""
        with self.lock:
            if unless:
                return self.end(r, "Rejected", text, note=True)
            r["status"] = "waiting"
            r.pop("tag", None)
            self.trouble[r["id"]] = text
            self.retry[r["id"]] = time.time() + PACE
            self.save()

