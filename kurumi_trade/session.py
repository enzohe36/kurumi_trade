"""The session: what the server keeps and does for its panels, without anything of the page (web/server.py Hub adds that).

- Widget bookkeeping: each open widget (a panel, web/server.py starts it), its state, its link to the session. Services (SERVICES) run for the whole session, restarted if they exit.
- Keeps widget link groups in sync: a symbol picked in one widget of a group is sent to the others.
- Places and cancels orders (op "order" / "cancel"), and follows each until its outcome is known.
- Gets all the data panels share, once, and sends it to those that want it: the account's orders, positions, balances and watchlists (account.Account: pushed by tastytrade's account streamer, checked over REST), every quote (quotes.Snapshots: one request a second) and the charts' bars (candles.Candles).
- Answers control requests (handle: client.py through paths.CONTROL_SOCK, and the panels'), one JSON object each.
"""
import json
import os
import queue
import shutil
import subprocess
import threading
import time

from .account import Account
from .candles import Candles
from .conditions import Conditions
from .quotes import Books
from . import api, conditions, orders, reminders
from .api import ApiError, access_token, request, why
from .paths import RUN_DIR
from .timing import CHECK, LATE, PACE, age
from .panels import WIDGETS

GROUPS = (1, 2, 3)  # the link groups (the page colors them)
SERVICES = {}  # name -> module run for the whole session (e.g. an order monitor); none yet


class Widget:
    def __init__(self, kind, state):
        self.kind, self.state = kind, state
        self.proc = None    # Popen
        self.conn = None    # ipc.Connection once the process has said hello
        self.joined = True  # next report with a group counts as joining it
        self.kept = None    # restored or refreshed: the symbol it was started with, until it reports one (Session.as_saved)
        self.want = set()   # pushed updates it asked for in hello: "orders", "account", "watchlists"
        self.started = time.time()
        self.alive = None   # time.time() of its last heartbeat (its window loop runs)
        self.problems = {}  # what it reports as not working: key -> message
        self.quote_gen = 0  # its quote requests so far: a newer one stops the older pusher (push_quotes)


WAKE_GAP = 30.0   # s the wall clock ran ahead of the monotonic one (mach_absolute_time, which stops while the Mac sleeps): the Mac just woke
NET_WAIT = CHECK  # s a wake waits for tastytrade to answer (Wi-Fi back) before refreshing anyway
SILENT_S = 15    # no heartbeat from a window for this long: "not responding" (windows opening together take a while; nothing to do with tastytrade's answers)


class Session:
    """Widget/service bookkeeping and request handling. spawn(kind, args) -> Popen-like (the server's panel: web/server.py Hub.spawn_panel). conds_path: the file the conditional orders are kept in (None: not kept)."""

    def __init__(self, spawn, conds_path=None):
        self.spawn = spawn
        self.lock = threading.RLock()
        self.widgets = {}   # id -> Widget
        self.services = {}  # name -> Popen
        self.groups = {}    # group -> symbol last selected in it
        self.next_id = 1
        self.locked = False  # layout lock: no widget added, closed or resized
        self.quitting = False
        self.refreshing = False  # refresh(): the panels are restarting (reap waits)
        self.dir = None          # the session temp dir (main sets it)
        self.ui = queue.Queue()  # requests for the server's loop: "quit"
        self.feed = orders.OrderFeed(self.push_orders, merge=self.merge_auto, ticks=orders.with_ticks)
        self.books = Books()  # every quote (the trade windows' and auto mid's, and what the others show)
        self.candles = Candles()  # every chart's and mini chart's bars
        self.account = Account(self.feed, self.wants, self.push_account, self.push_lists,
                               lambda: self.push_orders(self.feed.list()))  # started from main()
        self.auto = {}      # "auto-N" -> orders.AutoMid (this session's auto-mid orders)
        self.unsure = {}    # key -> problem: orders and cancels whose outcome isn't known (tracked())
        self.dismissed = set()  # keys of those the user gave up on
        self.unsure_n = 0
        self.seen = {}      # problem key -> (message, time.time() first seen)
        self.next_auto = 1
        self.unsure_lines = {}  # board line -> key of its unknown outcome (dismiss())
        self.conds = Conditions(self, conds_path)  # the conditional orders (watched once started: the server's main)

    # ---- widgets ----
    @staticmethod
    def as_saved(w):
        """w starts again as it was (a restart, a refresh): showing its symbol again is no pick and being in its group no joining, so neither moves another window (on_state). A group left out of step (a trade window that refused the group's index keeps its own symbol) stays as it was saved."""
        w.joined, w.kept = False, w.state.get("symbol")

    def open(self, kind, front=False, restored=False, **state):
        """Start a widget. front: the user just asked for it (the adder, a click, the open op): its window comes in front of the controller and every other window. Restored ones don't (a restart shouldn't shuffle the windows)."""
        if kind not in WIDGETS:
            raise ValueError(f"unknown widget kind {kind!r}; one of {sorted(WIDGETS)}")
        st = {**WIDGETS[kind], **{k: v for k, v in state.items() if v is not None}}
        with self.lock:
            wid, self.next_id = self.next_id, self.next_id + 1
            w = self.widgets[wid] = Widget(kind, st)
            if restored:
                self.as_saved(w)
            w.proc = self.spawn(kind,
                                ["--id", str(wid), "--state", json.dumps(st)] + (["--front"] if front else []))
        self.save()
        return wid

    def refresh(self, wait=5.0):
        """Start over from fresh data, keeping the layout: every panel closes and the same widget (id, state, geometry) starts again, after the session's temp data (cached candles etc.) is deleted and the session's own caches (instruments, option chains) are cleared. Works while locked (the layout doesn't change). Auto-mid runs and the order feed keep going."""
        with self.lock:
            if self.refreshing:
                raise ValueError("a refresh is already running")
            self.refreshing = True
            old = {i: w for i, w in self.widgets.items() if w.proc}
        try:
            for w in old.values():
                if w.conn:
                    w.conn.send({"op": "close"})  # widgets flush their data and exit
            end = time.monotonic() + wait
            for w in old.values():
                while w.proc.poll() is None and time.monotonic() < end:
                    time.sleep(0.05)
                if w.proc.poll() is None:
                    w.proc.terminate()
            for w in old.values():
                try:
                    w.proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    w.proc.kill()
                    w.proc.wait()
            if self.dir:
                for f in self.dir.iterdir():
                    shutil.rmtree(f, ignore_errors=True) if f.is_dir() else f.unlink(missing_ok=True)
            orders.clear_caches()
            self.conds.insts.clear()
            reminders.clear()  # (kept in this process, where the panels run)
            with self.lock:
                for i, w in old.items():
                    if self.widgets.get(i) is w:
                        st = {k: v for k, v in w.state.items() if k != "form"}
                        w.conn, w.alive, w.problems = None, None, {}
                        self.as_saved(w)
                        w.started = time.time()
                        w.proc = self.spawn(w.kind,
                                            ["--id", str(i), "--state", json.dumps(st)])
            self.account.soon()
        finally:
            with self.lock:
                self.refreshing = False
        return sorted(old)

    def watch_sleep(self):
        """Refresh once the Mac wakes from sleep (wake()). Sleep shows as the wall clock running ahead of the monotonic one, which stops while the Mac sleeps; checked every PACE s, so a wake is seen within a second. (Ages go by the wall clock, so nothing read before the sleep passes for current meanwhile.)"""
        last = (time.time(), time.monotonic())
        while True:
            time.sleep(PACE)
            now = (time.time(), time.monotonic())
            asleep = (now[0] - last[0]) - (now[1] - last[1])
            if asleep > WAKE_GAP:
                self.wake(asleep)
                now = (time.time(), time.monotonic())
            last = now

    def wake(self, asleep):
        """After a sleep: wait until tastytrade answers (the network may not be back yet; up to NET_WAIT s), then refresh (every widget restarts on fresh data, the caches cleared; auto mid runs and the order feed go on)."""
        print(f"woke after ~{asleep:.0f} s asleep: refreshing once tastytrade answers", flush=True)
        woke = time.time()
        while age(woke) < NET_WAIT:
            try:
                request("GET", f"/accounts/{orders.account()}/balances", access_token())
                break
            except Exception:
                time.sleep(PACE)
        self.account.restart()
        try:
            self.refresh()
        except ValueError:  # (a refresh is already running)
            pass

    def set_locked(self, locked):
        """Lock / unlock the layout: widgets lose their close button and resize handle, link groups can't change, the adder can't add, and the open / close ops are refused."""
        with self.lock:
            self.locked = bool(locked)
            for w in self.widgets.values():
                if w.conn:
                    w.conn.send({"op": "lock", "locked": self.locked})
        self.save()

    def trade_symbol(self, symbol, open_new=False, form=None):
        """Every ungrouped trade window switches to symbol and resets its form to the defaults (even if it already shows symbol). open_new: with no ungrouped trade window, open one on symbol (not while the layout is locked). form: values the trade windows fill in after the reset (quantity, type, tif, price, stop). Returns the ids that show it."""
        with self.lock:
            free = [i for i, w in self.widgets.items() if w.kind == "trade" and not w.state.get("group")]
            ids = [i for i in free if self.widgets[i].conn]
            for i in ids:
                self.widgets[i].conn.send({"op": "set", "symbol": symbol, "reset": True,  # fresh form
                                           **({"form": form} if form else {})})
            if free or not open_new:  # (one still starting counts: don't open a second)
                return ids
            if self.locked:
                raise ValueError("no ungrouped trade window, and the layout is locked")
        return [self.open("trade", front=True, symbol=symbol, group=None, **({"form": form} if form else {}))]

    def link_symbol(self, wid, symbol, sync=True, trade=False, form=None, group=None, free=False):
        """Widget wid chose symbol.
        sync (a watchlist / portfolio / option chain row click): its link group takes the symbol; group: that group instead (a watchlist's group squares). Charts, options and trade windows there switch (trade windows: form reset to the defaults). Ungrouped: nothing (ungrouped widgets neither take nor give symbols).
        trade (the exceptions): the trade windows of wid's group take it (form reset, then form: an orders row's order); ungrouped, or none in the group (a chart's trade button): every ungrouped trade window. free (a portfolio, watchlist, option chain or orders row): every ungrouped trade window, whatever wid's group (its own group's synced above). With none to take it, nothing opens. Returns the ids that show it."""
        if group is not None and group not in GROUPS:
            raise ValueError(f"no link group {group!r}")
        sent = []
        with self.lock:
            w = self.widgets.get(wid)
            if not w:
                raise ValueError(f"no widget {wid}")
            g = group if group is not None else w.state.get("group")
            if sync and g:
                if "symbol" in WIDGETS.get(w.kind, {}):
                    w.state["symbol"] = symbol
                self.groups[g] = symbol
                for i, o in self.widgets.items():
                    if i != wid and o.conn and o.state.get("group") == g and "symbol" in WIDGETS.get(o.kind, {}):
                        o.conn.send({"op": "set", "symbol": symbol, **({"reset": True} if o.kind == "trade" else {})})
                        sent.append(i)
            if not trade:
                self.save()
                return sent
            g = w.state.get("group") if "group" in WIDGETS.get(w.kind, {}) else None
            trades = [i for i, o in self.widgets.items()
                      if g and not free and o.kind == "trade" and o.state.get("group") == g]
            if not trades:  # ungrouped, or none in the group: the ungrouped ones
                trades = [i for i, o in self.widgets.items() if o.kind == "trade" and o.state.get("group") is None]
            for i in trades:
                if self.widgets[i].conn and not (i in sent and not form):  # (synced already: reset)
                    self.widgets[i].conn.send({"op": "set", "symbol": symbol, "reset": True,
                                               **({"form": form} if form else {})})
                    sent.append(i)
            self.save()
            return sent

    def drop(self, symbol, wid):
        """A watchlist / portfolio / orders row, a mini charts block or an option chain call / put dropped on widget wid: if it takes symbols (chart, options, trade), it takes this one (trade: form reset), and its link group follows, as on a row click. Returns the ids that got it."""
        with self.lock:
            w = self.widgets.get(wid)
            if not (w and w.conn and "symbol" in WIDGETS.get(w.kind, {})):
                return []
            w.conn.send({"op": "set", "symbol": symbol, **({"reset": True} if w.kind == "trade" else {})})
        return [wid] + self.link_symbol(wid, symbol)

    def send(self, wid, msg):
        w = self.widgets.get(wid)
        if not w:
            return {"ok": False, "error": f"no widget {wid}"}
        if not w.conn:
            return {"ok": False, "error": f"widget {wid} is still starting"}
        w.conn.send(msg)
        return {"ok": True}

    def wants(self, what):
        """Whether a connected widget wants what ("orders", "account", "watchlists"); the orders also while an auto mid order works (its fills come with them) or an order's outcome is unknown; the account also while a closing conditional order waits (it is cancelled once the position no longer holds what it closes)."""
        with self.lock:
            if any(what in w.want and w.conn for w in self.widgets.values()):
                return True
            if what == "orders" and (bool(self.unsure) or any(a.working() for a in self.auto.values())):
                return True
        return what == "account" and self.conds.closing_waiting()

    def push(self, what, msg):
        """Send msg to every widget that wants what (outside the lock: a widget that doesn't read must not hold the session up)."""
        with self.lock:
            conns = [w.conn for w in self.widgets.values() if what in w.want and w.conn]
        for c in conns:
            c.send(msg)

    def push_orders(self, items):
        self.push("orders", {"op": "orders", "orders": items, "ok": self.account.orders_ok()})

    def push_account(self):
        self.push("account", self.account.message())

    def push_lists(self):
        self.push("watchlists", {"op": "lists", **self.account.lists})

    # ---- quotes ----
    def watch_quote(self, wid, symbol):
        """Op quote: push symbol's bid / ask to widget wid ({"op": "quote", ...}) until it asks for another (symbol None: none) or disconnects."""
        with self.lock:
            w = self.widgets.get(wid)
            if not w:
                return
            w.quote_gen += 1
            gen = w.quote_gen
        if symbol:
            threading.Thread(target=self.push_quotes, args=(wid, gen, symbol), daemon=True).start()

    def push_quotes(self, wid, gen, symbol):
        """Send {"op": "quote", "symbol", "bid", "ask", "bid_size", "ask_size"} after every read of it (self.books: once a second, with every other window's quotes; a quiet book is sent again too: it isn't an old one); {"error": ...} when there is none."""
        def conn():
            with self.lock:
                w = self.widgets.get(wid)
                return w.conn if w and w.quote_gen == gen else None

        def send(**m):  # False once the widget is gone or wants another symbol
            c = conn()
            c and c.send({"op": "quote", "symbol": symbol, **m})
            return c is not None

        while True:
            try:
                inst = orders.instrument(symbol)
                break
            except Exception as e:
                if not send(error=why(e)) or not api.unanswered(e):
                    return
                time.sleep(PACE)
        self.books.watch(inst)
        try:
            while True:
                read = self.books.rest.reads.get(inst.symbol, 0)
                try:
                    b, a, bs, as_ = self.books.book(inst)
                    ok = send(bid=str(b), ask=str(a), bid_size=bs and str(bs), ask_size=as_ and str(as_))
                except Exception as e:  # network hiccup / no quote: the widget keeps the last
                    ok = send(error=why(e))
                if not ok:
                    return
                self.books.rest.wait_read(inst, read, LATE)
        finally:
            self.books.unwatch(inst)

    def want_quotes(self, conn, by_kind):
        """Op quotes: the symbols a window shows now ({QUOTE_KIND value: [symbols]}, in place of its last ones). It gets {"op": "quotes", "items": {symbol: quote}} after every read (quotes.Snapshots.shown) until it disconnects, on a thread of its own, so a window that doesn't read holds up no other."""
        snap = self.books.rest
        first = conn not in snap.lists
        snap.want(conn, by_kind)
        if first:
            threading.Thread(target=self.push_shown, args=(conn,), daemon=True).start()

    def push_shown(self, conn):
        snap, seen = self.books.rest, -1
        while conn in snap.lists:
            n = snap.wait_cycle(seen, PACE)
            if n == seen:
                continue
            seen = n
            items = snap.shown(conn)
            if items is not None:
                conn.send({"op": "quotes", "items": items})

    # ---- orders ----
    def order(self, msg):
        """Place a stock, futures or option order (dry_run=true: preview only). Fields: symbol (F, /MES, /MESZ6), side (buy|sell), quantity, type (Auto Mid, Market, Limit; Stop, Stop Limit: resting at tastytrade, the backup that works without the server), tif, price, stop. Returns the API reply (order, buying-power-effect, fee-calculation, order-costs, warnings).
        A condition (auto mid, market, limit only): if_symbol (AAPL, /ES, VIX, an option) and if_cmp (gte|lte) with if_price, or if_gte and / or if_lte (both: two orders, one per condition). The server holds the order and places it when if_symbol's last price is ≥ / ≤ the value (hold(), conditions.py); session (optional): the session it goes in (none: the one open then). Returns {"conditional": [rows]}.
        after (optional, ET: "09:45", "12/11 09:45"; auto mid, market, limit): the server holds the order and places it from then on (with a condition: once that is met, watched from then on); a time already past is refused. Returns {"conditional": [row]}. until (cancel-at), brackets and tastytrade-held conditions (if_action) were removed: refused, not ignored."""
        if msg.get("until"):
            raise ValueError("until: no longer supported (cancel the order yourself)")
        if msg.get("if_action"):
            raise ValueError("if_action: no longer supported (the server sends the order when its condition is met)")
        kind = msg.get("type", "Limit")
        if kind == "Bracket":
            raise ValueError("bracket: no longer supported (if_gte and if_lte make two conditional orders)")
        asked = time.time()
        conds = self.cond_fields(msg)
        code = orders.TYPE_CODE.get(kind, kind)
        if conds and kind not in conditions.TYPES:
            raise ValueError(f"{code}: no condition (it rests at tastytrade; mid, mkt and lmt can have one)")
        after = orders.order_time(msg.get("after"))
        if after and kind not in conditions.TYPES:
            raise ValueError(f"{code}: no send time (it rests at tastytrade; mid, mkt and lmt can have one)")
        try:
            inst = orders.instrument(msg["symbol"])
        except LookupError as e:
            raise ValueError(str(e)) from None
        held, _ = orders.position(inst)
        if (conds or after) and not msg.get("dry_run"):
            return self.hold(inst, msg, kind, held, conds, after)
        if conds:  # a dry run: the order itself, once its conditions are checked
            for cmp, price in conds:
                self.condition(msg["if_symbol"], cmp, price, "route", met_ok=bool(after))
        if kind == orders.AUTO_MID:
            return self.start_auto(inst, msg, held)
        what = f"{msg.get('side')} {msg.get('quantity')} {orders.short_symbol(inst.symbol)}"
        body = orders.build(inst, msg.get("side"), msg.get("quantity"), kind,
                            msg.get("tif", "Day"), msg.get("price"), msg.get("stop"), held)
        if msg.get("dry_run"):
            return {"ok": True, "dry_run": True, **orders.preview(body)}
        if age(asked) > LATE:  # what was checked, and the price the user saw, must still hold
            raise ValueError(f"not sent: the checks before it took over {LATE:g} s; try again")
        return {"ok": True, **self.place(body, what)}

    @staticmethod
    def cond_fields(msg):
        """The conditions a request asks for: [(gte|lte, price)]; [] for none. An if symbol without a price: one with none (refused as such)."""
        both = [(c, msg.get(f"if_{c}")) for c in ("gte", "lte") if str(msg.get(f"if_{c}") or "").strip()]
        if not msg.get("if_symbol"):
            if both or msg.get("if_cmp") or msg.get("if_price"):
                raise ValueError("condition: no if symbol")
            return []
        if msg.get("if_cmp") or not both:
            both = [(msg.get("if_cmp") or "gte", msg.get("if_price"))] + both
        if len({c for c, _ in both}) != len(both):
            raise ValueError("condition: ≥ or ≤ given twice")
        return both

    def hold(self, inst, msg, kind, held, conds, after=None):
        """Take a held order (a send time, a condition, or both), or two (one per condition), all checked before any is taken: what is fixed from here on (conditions.py) and each condition (condition(): not met already, unless it is only watched from a send time on)."""
        side, tif = msg.get("side"), msg.get("tif", "Day")
        price = str(orders._num(msg.get("price"), "price")) if kind == "Limit" else None  # (no dim mid: it would be the mid of another moment)
        if tif not in orders.TIFS or tif == "IOC":
            raise ValueError("tif: Day or GTC (or an extended / overnight one)")
        body = orders.build(inst, side, msg.get("quantity"), "Market" if kind == "Market" else "Limit", "Day",
                            price or "1", held=held)  # (the same checks as an order sent now)
        leg = body["legs"][0]
        session = None
        if inst.type in ("Equity", "Equity Option"):
            session = msg.get("session") or (orders.TIF_SESSION[tif] if orders.TIF_SESSION[tif] != "regular" else None)
            if session is not None:
                allowed = orders.sessions(inst)
                if session not in orders.SESSIONS or (allowed and session not in allowed):
                    raise ValueError(f"session: {inst.display} isn't traded in the {session} session on tastytrade")
                if kind == "Market" and session != "regular":
                    raise ValueError("session: mkt goes in regular hours only")
        made = [self.condition(msg["if_symbol"], cmp, p, "route", met_ok=bool(after)) for cmp, p in conds] or [None]
        try:
            orders.load_hours()  # (a day order's end: the session date now)
        except (ApiError, OSError, KeyError):
            pass
        life = "gtc" if tif.startswith("GTC") else "day"
        now = time.time()
        ends = conditions.expiry(inst, now) if life == "day" else None
        if after and ends and after.timestamp() >= ends:
            raise ValueError("after: past this day order's end (time: gtc)")
        recs = [{"symbol": inst.symbol, "itype": inst.type, "underlying": getattr(inst, "underlying", None),
                 "side": side, "quantity": leg["quantity"], "closing": leg["action"].endswith("Close"), "type": kind,
                 "price": price, "life": life, "session": session,
                 "expires": ends, "after": after.timestamp() if after else None,
                 "cond": c and {k: c[k] for k in ("symbol", "instrument-type", "comparator", "threshold")}} for c in made]
        return {"ok": True, "conditional": self.conds.add(recs)}

    def place(self, body, what):
        """Send a single order and follow it until its outcome is known (tracked())."""
        if orders.tag_of(body):
            tags = [orders.tag_of(body)]
        else:
            body, tags = orders.tagged(body)
        data = self.tracked(lambda: orders.place(body),
                            lambda: (got := self.feed.tagged(tags)) and {"order": got[0]}, what)
        self.feed.placed(data["order"])
        return data

    @staticmethod
    def condition(symbol, cmp, price, action, met_ok=False):
        """A checked condition: refused when its trigger has no last price, or when it is already met (it would act at once: most likely ≥ / ≤ mixed up; met_ok: not when it is only watched from a send time on)."""
        try:
            cond = orders.condition(symbol, cmp, price, action)
        except LookupError as e:
            raise ValueError(f"condition: {e}") from None
        last = orders.last_price(cond["symbol"], cond["instrument-type"])
        if last is None:
            raise ValueError(f"condition: no last price for {orders.short_symbol(cond['symbol'])} to check it against")
        if orders.condition_met(cond, last) and not met_ok:
            raise ValueError(f"condition already met: {orders.short_symbol(cond['symbol'])} last {last:f} "
                             f"{orders.CMP[cond['comparator']]} {cond['threshold']} (it would act at once)")
        return cond

    def tracked(self, send, find, what):
        """Send an order or a cancel, once, and return its outcome (orders.follow), however long that takes. Once it is late, an error on the board until it is known or the user dismisses it; the orders are read every second meanwhile."""
        with self.lock:
            self.unsure_n += 1
            key = f"unsure{self.unsure_n}"
        sent = time.time()

        def late(e):
            looked = self.feed.ok_at > sent + LATE  # (an orders list read since doesn't show it)
            with self.lock:
                self.unsure[key] = (f"sent, outcome unknown: {what}" + (f" ({why(e)})" if e else "")
                                    + ("; not in the orders list so far" if looked else "") + ": check orders")
            self.account.soon("orders")
        try:
            return orders.follow(send, find, late, lambda: key in self.dismissed)
        finally:
            with self.lock:
                self.unsure.pop(key, None)
                self.dismissed.discard(key)

    def dismiss(self, key):
        """The x on a board line: the user gave up on an order whose outcome is unknown, or has read a conditional order's note."""
        if self.conds.dismiss(key):  # (a conditional order's note)
            return
        with self.lock:
            if key in self.unsure:
                self.dismissed.add(key)

    def start_auto(self, inst, msg, held, closing=None):
        """Auto mid: a background loop of mid-price limit orders until filled or cancelled. closing: open / close as a conditional order recorded it (None: by held)."""
        if msg.get("dry_run"):
            raise ValueError("auto mid has no dry run")
        if msg.get("rest") not in (None, ""):  # (removed: each new book is checked at once)
            raise ValueError("rest: auto mid has none (each new quote is checked at once)")
        with self.lock:
            aid, self.next_auto = f"auto-{self.next_auto}", self.next_auto + 1
        a = orders.AutoMid(aid, inst, msg.get("side"), msg.get("quantity"), msg.get("tif", "Day"),
                           held, self.feed.publish, books=self.books, state=self.feed.state, closing=closing,
                           send=lambda body: self.place(body, f"auto mid {msg.get('side')} "
                                                        f"{body['legs'][0]['quantity']} {orders.short_symbol(inst.symbol)}")["order"])
        with self.lock:
            self.auto[aid] = a
        threading.Thread(target=a.run, daemon=True).start()
        return {"ok": True, "auto": a.summary()}

    def merge_auto(self, items):
        """Show each auto-mid run as one row in place of the API orders it placed (rejected or not, answered or not: by the tags it sent them with). A run that stopped with an order still working at the broker keeps showing that order in its row (AutoMid._watch_stray), so nothing it placed is ever hidden while it can still fill."""
        with self.lock:
            autos = list(self.auto.values())
        tags = {t for a in autos for t in list(a.tags)}
        children = {c for a in autos for c in list(a.children)}
        return self.conds.merge([o for o in items if o.get("tag") not in tags and o["order_id"] not in children] + [
            a.summary() for a in autos])

    def cancel(self, oid):
        if isinstance(oid, str) and oid.startswith("if-"):  # a conditional order: nothing of it is at tastytrade
            self.conds.cancel(oid)
            return {"ok": True}
        if isinstance(oid, str) and oid.startswith("auto-"):
            a = self.auto.get(oid)
            if not a:
                raise ValueError(f"no order {oid}")
            a.cancel()
            return {"ok": True}
        with self.lock:
            run = next((a for a in self.auto.values() if a.working() and int(oid) in a.children), None)
        if run:  # an auto-mid order: stop the run, or it would just place the next one
            run.cancel()
            return {"ok": True, "auto": run.id}
        cid = next((o.get("complex_id") for o in self.feed.list() if o["order_id"] == int(oid)), None)
        if cid is None and not any(o["order_id"] == int(oid) for o in self.feed.list()):
            cid = orders.get(int(oid)).get("complex-order-id")  # (not in the list: ask)
        def ended():  # (what the account shows of the cancel)
            o = self.feed.state(int(oid))
            return o if o and (o["status"] in orders.DONE or "Cancel" in o["status"]) else None
        if cid:  # a bracket's side: the bracket, both sides (as tastytrade cancels them)
            data = self.tracked(lambda: orders.cancel_complex(cid), ended, f"cancel of bracket #{oid}")
            return {"ok": True, "complex": data}
        data = self.tracked(lambda: orders.cancel(int(oid)), ended, f"cancel of #{oid}")
        if data.get("id"):
            self.feed.placed(data)
        return {"ok": True, "order": data}

    def on_state(self, wid, new):
        """A widget reported state changes; keep its link group on one symbol."""
        with self.lock:
            w = self.widgets.get(wid)
            if not w:
                return
            g_old = w.state.get("group")
            w.state.update(new)
            g, sym = w.state.get("group"), w.state.get("symbol")
            joined = "group" in new and (w.joined or g != g_old)
            if "group" in new:
                w.joined = False
            saved = "symbol" in new and w.kept is not None and new["symbol"] == w.kept and not joined  # the symbol it was restored with, shown again: no pick (as_saved)
            if "symbol" in new:
                w.kept = None
            if saved:
                if g:
                    self.groups.setdefault(g, sym)  # (the group's symbol, for a window that joins: the first one restored)
            elif g and sym and ("symbol" in new or joined):  # (ungrouped widgets don't sync)
                peers = [o for i, o in self.widgets.items()
                         if i != wid and o.conn and o.state.get("group") == g and "symbol" in WIDGETS.get(o.kind, {})]
                if joined and peers and self.groups.get(g) not in (None, sym):
                    w.conn and w.conn.send({"op": "set", "symbol": self.groups[g]})  # adopt the group's
                elif self.groups.get(g) != sym:
                    self.groups[g] = sym
                    for o in peers:
                        o.conn.send({"op": "set", "symbol": sym})
        self.save()

    def reap(self):
        """Drop widgets whose process ended (window closed); restart ended services."""
        with self.lock:
            if self.refreshing:  # their processes are being restarted, not closed
                return
            gone = [i for i, w in self.widgets.items() if w.proc and w.proc.poll() is not None]
            for i in gone:
                del self.widgets[i]
            if not self.quitting:
                for name, module in SERVICES.items():
                    p = self.services.get(name)
                    if p is None or p.poll() is not None:
                        self.services[name] = self.spawn(module, [])
        if gone:
            self.save()

    # ---- control requests (ipc threads) ----
    SLOW = ("order", "cancel", "fetch")  # ops that wait for tastytrade: a window's run on a thread of their own

    def handle(self, conn, msg):
        if not msg or msg.get("ref") is None:
            return self._handle(conn, msg)

        def answer():  # a window's request
            reply = self._handle(conn, msg)
            if reply is None:
                return None
            raw = reply.pop("raw", None)
            reply = {**reply, "op": "reply", "ref": msg["ref"]}
            if raw is None:
                conn.send(reply)
            else:
                conn.send_data(reply, raw)
        if msg.get("op") in self.SLOW:  # (its other messages go on, as a cancel while an order is unanswered)
            threading.Thread(target=answer, daemon=True).start()
        else:
            answer()
        return None

    def fetch(self, method, path, body=None):
        """A window's request to tastytrade (api.request there): a GET from the answers kept here (api.reads) or, for what isn't kept, sent now; else only a dry run or a watchlist edit (orders go through op order)."""
        if method == "GET" and api.keep_for(path):
            raw, at = api.reads.raw(path)
            return {"ok": True, "at": at, "raw": raw}
        if method != "GET" and not (path.startswith("/watchlists") or path.endswith("/dry-run")):
            raise ValueError(f"not for a window: {method} {path}")
        at = time.time()
        return {"ok": True, "at": at, "data": request(method, path, access_token(), body=body)}

    def _handle(self, conn, msg):
        if msg is None:  # disconnected
            self.books.rest.drop(conn)
            self.candles.drop(conn)
            with self.lock:
                for w in self.widgets.values():
                    if w.conn is conn:
                        w.conn = None
            return None
        op = msg.get("op")
        try:
            if op == "hello":  # a panel connected
                with self.lock:
                    w = self.widgets.get(msg["id"])
                    if w:
                        w.conn, w.want = conn, set(msg.get("want", []))
                if w and w.want:
                    self.account.nudge()
                if w and "orders" in w.want:
                    conn.send({"op": "orders", "orders": self.feed.list(), "ok": self.account.orders_ok()})
                if w and "account" in w.want:
                    conn.send(self.account.message())
                if w and "watchlists" in w.want and self.account.lists:
                    conn.send({"op": "lists", **self.account.lists})
                if w and self.locked:
                    conn.send({"op": "lock", "locked": True})
                return None
            if op == "state":
                self.on_state(msg["id"], msg["state"])
                return None
            if op == "alive":  # a widget's heartbeat
                with self.lock:
                    if (w := self.widgets.get(msg["id"])):
                        w.alive = time.time()
                return None
            if op == "health":  # a widget's active problems (all of them, replacing the last)
                with self.lock:
                    if (w := self.widgets.get(msg["id"])):
                        w.problems = dict(msg.get("problems") or {})
                return None
            if op == "problems":
                return {"ok": True, "problems": self.problems()}
            if op == "refresh":
                return {"ok": True, "ids": self.refresh()}
            if op == "ping":
                return {"ok": True, "pid": os.getpid()}
            if op == "list":
                with self.lock:
                    return {"ok": True, "widgets": [{"id": i, "kind": w.kind, "ready": w.conn is not None,
                                                     **w.state} for i, w in self.widgets.items()]}
            if op in ("open", "close") and self.locked:
                return {"ok": False, "error": "layout is locked (lock locked=false to unlock)"}
            if op == "set" and "group" in msg and self.locked:
                return {"ok": False, "error": "layout is locked: groups can't change"}
            if op == "trade_symbol":  # scripts / the client: the ungrouped trade windows (widgets use link_symbol)
                return {"ok": True, "trade": self.trade_symbol(msg["symbol"], bool(msg.get("open")), msg.get("form"))}
            if op == "drop":  # a row dragged onto widget id
                return {"ok": True, "ids": self.drop(msg["symbol"], int(msg["id"]))}
            if op == "link_symbol":
                return {"ok": True, "ids": self.link_symbol(msg["id"], msg["symbol"], msg.get("sync", True),
                                                            bool(msg.get("trade")), msg.get("form"), msg.get("group"),
                                                            bool(msg.get("free")))}
            if op == "lock":
                self.set_locked(msg.get("locked", True))
                return {"ok": True, "locked": self.locked}
            if op == "open":
                args = {k: v for k, v in msg.items() if k not in ("op", "kind", "front")}
                return {"ok": True, "id": self.open(msg.get("kind", "chart"), front=True, **args)}
            if op == "set":
                return self.send(msg["id"], {"op": "set", **{k: v for k, v in msg.items() if k not in ("op", "id")}})
            if op == "close":
                return self.send(msg["id"], {"op": "close"})
            if op == "order":
                return self.order(msg)
            if op == "fetch":  # a window's request to tastytrade
                return self.fetch(msg["method"], msg["path"], msg.get("body"))
            if op == "cancel":
                return self.cancel(msg["order_id"])
            if op == "watchlists":  # a widget changed the account's watchlists: read and sent to all
                self.account.soon("watchlists")
                return None
            if op == "candles":  # the series a window shows: their bars, and then every change
                self.candles.want(conn, msg["series"], conn.send, msg.get("days"))
                return None
            if op == "quotes":  # a widget's symbols on screen: their quotes, every second
                self.want_quotes(conn, msg.get("want") or {})
                return None
            if op == "quote":  # a widget wants a symbol's bid / ask pushed (push_quotes)
                self.watch_quote(msg["id"], msg.get("symbol"))
                return None
            if op == "orders":
                self.feed.refresh()
                return {"ok": True, "orders": self.feed.list()}
            if op == "quit":
                self.ui.put((op, None))
                return {"ok": True}
            return {"ok": False, "error": f"unknown op {op!r}"}
        except ApiError as e:
            return {"ok": False, "error": e.reasons(), "status": e.status, "body": e.body, "message": e.message,
                    "login": isinstance(e, api.LoginRefused)}
        except OSError as e:
            return {"ok": False, "error": why(e) if isinstance(e, api.Offline) else f"network: {why(e)}",
                    "lost": True, "offline": isinstance(e, api.Offline)}
        except orders.Unknown as e:
            return {"ok": False, "error": str(e), "unknown": True}
        except (KeyError, TypeError, ValueError) as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}" if not isinstance(e, ValueError) else str(e)}

    # ---- health ----
    def problems(self, now=None):
        """Active problems as copy-ready lines, oldest first: what widgets report (stale data, feed errors), widgets not starting or not responding, the account's data or the quotes not coming, orders whose outcome isn't known. Each is only a problem once something is LATE s late, so it shows at once, and goes away when it clears."""
        now = time.time() if now is None else now
        found, quotes = {}, self.books.rest.late()
        with self.lock:
            for i, w in self.widgets.items():
                sym = w.state.get("symbol") or ""
                who = f"{w.kind} #{i}" + (f" {sym}" if sym else "")
                if w.conn is None and w.proc and w.proc.poll() is None and now - w.started > SILENT_S:
                    found[f"{i}:start"] = f"{who}: not started"
                elif w.conn is not None and now - (w.alive or w.started) > SILENT_S:
                    found[f"{i}:alive"] = f"{who}: not responding"
                for k, m in w.problems.items():
                    if k == "quote" and quotes:  # (the quotes' own line says it)
                        continue
                    found[f"{i}:{k}"] = f"{who}: {m}"
            if api.login_refused():
                found["login"] = f"tastytrade: {why(api.login_refused())}"
            found.update(self.account.problems())
            if quotes:
                found["quotes"] = f"quotes: {quotes}"
            found.update(self.unsure)
        found.update(self.conds.problems())
        for k, t in self.conds.note_at.items():  # (a note keeps the time it was written, also after a restart)
            if k in found and k not in self.seen:
                self.seen[k] = (found[k], t)
        # remember when each began (a changed message keeps its start)
        self.seen = {k: (m, self.seen[k][1] if k in self.seen else now) for k, m in found.items()}
        lines = sorted((t0, k, f"{time.strftime('%H:%M:%S', time.localtime(t0))} {m}")
                       for k, (m, t0) in self.seen.items())
        self.unsure_lines = {line: k for _, k, line in lines if k in self.unsure}  # (those that can be dismissed)
        return [line for *_, line in lines]

    # ---- layout ----
    def save(self):
        """The layout changed: the server writes it (web/server.py Hub.save)."""

    def shutdown(self, wait=3.0):
        """Save the layout, then close every widget and stop services. Auto-mid orders stop (their live order is cancelled)."""
        self.save()
        for a in list(self.auto.values()):
            a.cancel()
            a.close()  # (stop watching a stray order; it stays at the broker)
        with self.lock:
            self.quitting = True
            procs = [w.proc for w in self.widgets.values() if w.proc] + list(self.services.values())
            for w in self.widgets.values():
                if w.conn:
                    w.conn.send({"op": "close"})  # widgets flush their data and exit
        end = time.monotonic() + wait
        for p in procs:
            try:
                p.wait(max(0.1, end - time.monotonic()))
            except subprocess.TimeoutExpired:
                p.terminate()


def clean_stale_sessions():
    """Remove temp dirs of sessions / standalone widgets whose process is gone."""
    for d in RUN_DIR.glob("session-*"):
        try:
            os.kill(int(d.name.split("-", 1)[1]), 0)
        except ValueError:
            continue
        except ProcessLookupError:
            shutil.rmtree(d, ignore_errors=True)
        except PermissionError:
            pass  # alive, another user's
