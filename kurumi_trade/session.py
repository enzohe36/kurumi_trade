"""Main session: the single dock-icon process of kurumi_trade.

- Shows only the widget adder. Each widget runs in its own process (no dock icon); closing
  its window ends the process and frees its memory.
- Services (SERVICES) are processes that run for the whole session, restarted if they exit.
- Owns the session temp dir shared by all its processes (e.g. candle history read by several
  charts); the dir is removed when the session ends.
- Keeps widget link groups in sync: a symbol picked in one widget of a group is sent to the
  others.
- Saves the layout (open widgets, their state and window geometry) to data/layout.json and
  reopens it on the next start.
- Places and cancels orders (op "order" / "cancel").
- Gets all the data windows share, once, and sends it to those that want it: the account's
  orders, positions, balances and watchlists (account.Account: pushed by tastytrade's account
  streamer, checked over REST) and every quote (quotes.Snapshots: one request a second).
- Listens on paths.CONTROL_SOCK for control requests (client.py), one JSON object per line.

Run: python3 -m kurumi_trade
"""
import json
import os
import queue
import shutil
import signal
import subprocess
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont

from .account import Account
from .candles import Candles
from .quotes import Books
from . import api, ipc, orders, ui
from .api import ApiError, access_token, request, why
from .paths import ASSETS_DIR, CONTROL_SOCK, DATA_DIR, ROOT, RUN_DIR
from .timing import CHECK, LATE, PACE, age
from .widgets import WIDGETS
from .widgets.symbolbox import BOX_GAP, SYMBOL_CHARS, list_px
from .widgets.trade import DEFAULT_COLS, DEFAULT_ROWS

LAYOUT_FILE = DATA_DIR / "layout.json"
SERVICES = {}  # name -> module run for the whole session (e.g. an order monitor); none yet


class Widget:
    def __init__(self, kind, state):
        self.kind, self.state = kind, state
        self.proc = None    # Popen
        self.conn = None    # ipc.Connection once the process has said hello
        self.joined = True  # next report with a group counts as joining it
        self.want = set()   # pushed updates it asked for in hello: "orders", "account", "watchlists"
        self.started = time.time()
        self.alive = None   # time.time() of its last heartbeat (its window loop runs)
        self.problems = {}  # what it reports as not working: key -> message
        self.quote_gen = 0  # its quote requests so far: a newer one stops the older pusher (push_quotes)


ADDER_CELLS = (DEFAULT_COLS, DEFAULT_ROWS)  # a new controller's size in grid cells: a new trade window's
RAISE_WAIT = 0.3  # s raise_chain waits for a window to be in place before the next
RAISE_POLL_MS = 15  # the adder handles raise requests this soon
RAISE_SETTLE = 0.15  # s after a raise chain before the stack is checked again
RAISE_ROUNDS = 3  # raise chain rounds at most (a check after each)
WAKE_GAP = 30.0   # s the wall clock ran ahead of the monotonic one (mach_absolute_time, which stops
                  # while the Mac sleeps): the Mac just woke
NET_WAIT = CHECK  # s a wake waits for tastytrade to answer (Wi-Fi back) before refreshing anyway
SILENT_S = 15    # no heartbeat from a window for this long: "not responding" (windows opening together
                 # take a while; nothing to do with tastytrade's answers)


class Session:
    """Widget/service bookkeeping and request handling. spawn(module, args) -> Popen-like."""

    def __init__(self, spawn):
        self.spawn = spawn
        self.lock = threading.RLock()
        self.widgets = {}   # id -> Widget
        self.services = {}  # name -> Popen
        self.groups = {}    # group -> symbol last selected in it
        self.next_id = 1
        self.adder_geometry = None
        self.locked = False  # layout lock: no widget added, closed or resized
        self.quitting = False
        self.refreshing = False  # refresh(): widget processes are restarting (reap waits)
        self.dir = None          # the session temp dir (main sets it)
        self.ui = queue.Queue()  # requests for the Tk thread: "show", "quit"
        self.ui_raise = queue.Queue()  # (below, Event or None): the adder below a window, handled at once
        self.raised = {}    # widget id -> Event set by its "raised" (raise_chain)
        self.raise_gen = 0  # raise_all calls so far: a newer one stops an older chain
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

    # ---- widgets ----
    def open(self, kind, front=False, **state):
        """Start a widget. front: the user just asked for it (the adder, a click, the open op):
        its window comes in front of the controller and every other window. Restored ones
        don't (a restart shouldn't shuffle the windows)."""
        if kind not in WIDGETS:
            raise ValueError(f"unknown widget kind {kind!r}; one of {sorted(WIDGETS)}")
        st = {**WIDGETS[kind], **{k: v for k, v in state.items() if v is not None}}
        with self.lock:
            wid, self.next_id = self.next_id, self.next_id + 1
            w = self.widgets[wid] = Widget(kind, st)
            w.proc = self.spawn(f"kurumi_trade.widgets.{kind}",
                                ["--id", str(wid), "--state", json.dumps(st)] + (["--front"] if front else []))
        self.save()
        return wid

    def refresh(self, wait=5.0):
        """Start over from fresh data, keeping the layout: every widget process closes and the
        same widget (id, state, geometry) starts again, after the session's temp data (cached
        candles etc.) is deleted and the session's own caches (instruments, option chains) are
        cleared. Works while locked (the layout doesn't change). Auto-mid runs and the order
        feed keep going."""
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
            with self.lock:
                for i, w in old.items():
                    if self.widgets.get(i) is w:
                        st = {k: v for k, v in w.state.items() if k != "form"}
                        w.conn, w.alive, w.problems, w.joined = None, None, {}, True
                        w.started = time.time()
                        w.proc = self.spawn(f"kurumi_trade.widgets.{w.kind}",
                                            ["--id", str(i), "--state", json.dumps(st)])
            self.account.soon()
        finally:
            with self.lock:
                self.refreshing = False
        return sorted(old)

    def watch_sleep(self):
        """Refresh once the Mac wakes from sleep (wake()). Sleep shows as the wall clock running
        ahead of the monotonic one, which stops while the Mac sleeps; checked every PACE s, so a
        wake is seen within a second. (Ages go by the wall clock, so nothing read before the
        sleep passes for current meanwhile.)"""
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
        """After a sleep: wait until tastytrade answers (the network may not be back yet; up to
        NET_WAIT s), then refresh (every widget restarts on fresh data, the caches cleared; auto
        mid runs and the order feed go on)."""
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
        """Lock / unlock the layout: widgets lose their close button and resize handle, link
        groups can't change, the adder can't add, and the open / close ops are refused."""
        with self.lock:
            self.locked = bool(locked)
            for w in self.widgets.values():
                if w.conn:
                    w.conn.send({"op": "lock", "locked": self.locked})
        self.ui.put(("lock", self.locked))  # the adder, on the Tk thread
        self.save()

    def trade_symbol(self, symbol, open_new=False, form=None):
        """Every ungrouped trade window switches to symbol and resets its form to the defaults
        (even if it already shows symbol). open_new: with no ungrouped trade window, open one
        on symbol (not while the layout is locked). form: values the trade windows fill in after
        the reset (quantity, type, tif, price, stop). Returns the ids that show it."""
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
        sync (a watchlist / portfolio / option chain row click): its link group takes the
        symbol; group: that group instead (a watchlist's group squares). Charts, options and
        trade windows there switch (trade windows: form reset to the defaults). Ungrouped:
        nothing (ungrouped widgets neither take nor give symbols).
        trade (the exceptions): the trade windows of wid's group take it (form reset, then
        form: an orders row's order); ungrouped, or none in the group (a chart's trade button):
        every ungrouped trade window. free (a portfolio, watchlist, option chain or orders row):
        every ungrouped trade window, whatever wid's group (its own group's synced above). With
        none to take it, nothing opens. Returns the ids that show it."""
        if group is not None and group not in ui.GROUP_COLORS:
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

    def drop(self, symbol, pid):
        """A watchlist / portfolio row or an option chain call / put dropped on the window of
        process pid: if that widget takes symbols (chart, options, trade), it takes this one
        (trade: form reset to the defaults) and its link group follows, as on a row click
        (link_symbol). Any other window: nothing. Returns the ids that take it."""
        with self.lock:
            wid = next((i for i, w in self.widgets.items() if w.proc and w.proc.pid == pid and w.conn
                        and "symbol" in WIDGETS.get(w.kind, {})), None)
            if wid is None:
                return []
            w = self.widgets[wid]
            w.conn.send({"op": "set", "symbol": symbol, **({"reset": True} if w.kind == "trade" else {})})
        return [wid] + self.link_symbol(wid, symbol)

    def raise_all(self, origin, below):
        """A session window was activated (window number `below`, widget origin; None = the
        adder): bring the others forward, directly below it, without activating them, in the
        order they were in (front to back), so a click changes nothing but the clicked window's
        place. Already right below it (no other app's window between): nothing moves. Else one
        window after another, each below the one before (raise_chain)."""
        with self.lock:
            procs = {w.proc.pid: i for i, w in self.widgets.items() if i != origin and w.proc and w.conn}
            self.raise_gen += 1
            gen = self.raise_gen
        if origin is not None:
            procs[os.getpid()] = None  # the adder
        rest = self.raise_plan(below, procs)
        if rest is None:  # can't tell the order: all at once
            with self.lock:
                for i in procs.values():
                    if i is not None:
                        self.widgets[i].conn.send({"op": "raise", "below": below})
            if origin is not None:
                self.ui_raise.put((below, None))
            return
        if rest:
            threading.Thread(target=self.raise_chain, args=(gen, below, rest, procs), daemon=True).start()

    @staticmethod
    def raise_plan(below, procs):
        """The windows to move, front to back, one per process ([(pid, window number)]): [] when
        they are already in place, the activated window `below` in front of every other app's
        window and the others directly below it; None when the order can't be told. A window
        just activated may not be in front yet when the stack is read (a dock click): then
        everything moves, so nothing is left behind another app's window."""
        stack = ui.window_stack()
        if stack is None or all(n != below for _, n in stack):
            return None
        k = next(j for j, (_, n) in enumerate(stack) if n == below)
        ours = [x for x in stack if x[0] in procs and x[1] != below]
        if k == 0 and stack[1:1 + len(ours)] == ours:
            return []
        mine = {stack[k][0]}
        return [(p, n) for p, n in stack if p in procs and n != below and p not in mine and not mine.add(p)]

    def raise_chain(self, gen, below, rest, procs):
        """Each process's windows directly below the window before (front to back), one at a
        time: each waits for the one before to be done (its "raised"), up to RAISE_WAIT s. Then
        the stack is read again: a slow window (one that missed its RAISE_WAIT, so the next went
        below it while it was still behind another app's) or the activated window coming
        forward late is put right by another round, up to RAISE_ROUNDS in all."""
        for _ in range(RAISE_ROUNDS):
            prev = below
            for pid, n in rest:
                if self.raise_gen != gen:  # another window was activated since: its order wins
                    return
                ev, wid = threading.Event(), procs[pid]
                if wid is None:
                    self.ui_raise.put((prev, ev))
                else:
                    with self.lock:
                        w = self.widgets.get(wid)
                        if not (w and w.conn):
                            continue
                        self.raised[wid] = ev
                        w.conn.send({"op": "raise", "below": prev, "ack": True})
                ev.wait(RAISE_WAIT)
                prev = n
            time.sleep(RAISE_SETTLE)
            if self.raise_gen != gen:
                return
            with self.lock:  # widgets closed since drop out
                procs = {p: i for p, i in procs.items() if i is None or (i in self.widgets and self.widgets[i].conn)}
            rest = self.raise_plan(below, procs)
            if not rest:
                return

    def send(self, wid, msg):
        w = self.widgets.get(wid)
        if not w:
            return {"ok": False, "error": f"no widget {wid}"}
        if not w.conn:
            return {"ok": False, "error": f"widget {wid} is still starting"}
        w.conn.send(msg)
        return {"ok": True}

    def wants(self, what):
        """Whether a connected widget wants what ("orders", "account", "watchlists"); the orders
        also while an auto mid order works (its fills come with them) or an order's outcome is unknown."""
        with self.lock:
            if any(what in w.want and w.conn for w in self.widgets.values()):
                return True
            return what == "orders" and (bool(self.unsure) or any(a.working() for a in self.auto.values()))

    def push(self, what, msg):
        """Send msg to every widget that wants what (outside the lock: a widget that doesn't read
        must not hold the session up)."""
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
        """Op quote: push symbol's bid / ask to widget wid ({"op": "quote", ...}) until it asks
        for another (symbol None: none) or disconnects."""
        with self.lock:
            w = self.widgets.get(wid)
            if not w:
                return
            w.quote_gen += 1
            gen = w.quote_gen
        if symbol:
            threading.Thread(target=self.push_quotes, args=(wid, gen, symbol), daemon=True).start()

    def push_quotes(self, wid, gen, symbol):
        """Send {"op": "quote", "symbol", "bid", "ask", "bid_size", "ask_size"} after every read of
        it (self.books: once a second, with every other window's quotes; a quiet book is sent
        again too: it isn't an old one); {"error": ...} when there is none."""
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
        """Op quotes: the symbols a window shows now ({QUOTE_KIND value: [symbols]}, in place of
        its last ones). It gets {"op": "quotes", "items": {symbol: quote}} after every read
        (quotes.Snapshots.shown) until it disconnects, on a thread of its own, so a window that
        doesn't read holds up no other."""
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
        """Place a stock, futures or option order (dry_run=true: preview only). Fields: symbol (F, /MES,
        /MESZ6), side (buy|sell),
        quantity, type, tif, price, stop; a condition (optional): if_symbol (AAPL, /ES, VIX, an
        option), if_cmp (gte|lte), if_price, if_action (route: send when met, the default; cancel).
        type=Bracket: an OCO closing a position on two conditions of if_symbol, if_gte and
        if_lte (its last ≥ / ≤): the side the position gains on (orders.gain_side) a limit at
        price, the side it loses on a stop market at stop (orders.build_bracket, as tastytrade
        requires one of each); refused when the gain side can't be told (if_symbol isn't the
        position or its underlying). Returns the API reply (order or complex-order,
        buying-power-effect, fee-calculation, order-costs, warnings).
        after (optional, ET: "09:45", "12/11 09:45"): tastytrade sends the order only from then on
        (route-after; verified on a real order; a bracket's sides both take it, unverified live);
        not for auto mid; a time already past is refused. until (cancel-at) was removed: refused,
        not ignored, so no order is thought to cancel itself."""
        if msg.get("until"):
            raise ValueError("until: no longer supported (cancel the order yourself)")
        asked = time.time()
        after = orders.order_time(msg.get("after"))
        if after and msg.get("type") == orders.AUTO_MID:
            raise ValueError("auto mid: no send time (it places its own orders)")
        try:
            inst = orders.instrument(msg["symbol"])
        except LookupError as e:
            raise ValueError(str(e)) from None
        bracket = msg.get("type") == orders.BRACKET
        cond = stop_cond = None
        held, _ = orders.position(inst)
        if bracket:
            if not msg.get("if_symbol"):
                raise ValueError("bracket: an if symbol and both its ≥ and ≤ prices are needed")
            try:
                trig, _ = orders.trigger(msg["if_symbol"])
            except LookupError as e:
                raise ValueError(f"condition: {e}") from None
            gain = orders.gain_side(inst, held, trig)
            if gain is None:
                raise ValueError("bracket: can't tell which of ≥ / ≤ is the gain side: "
                                 + (f"no {inst.display} position" if not held else
                                    f"{orders.short_symbol(trig)} isn't {inst.display} or its underlying"))
            loss = "lte" if gain == "gte" else "gte"
            cond = self.condition(trig, gain, msg.get(f"if_{gain}"), "route")        # the limit's
            stop_cond = self.condition(trig, loss, msg.get(f"if_{loss}"), "route")   # the stop's
        elif msg.get("if_symbol"):
            if msg.get("type") == orders.AUTO_MID:
                raise ValueError("auto mid can't have a condition (it places its own orders)")
            cond = self.condition(msg["if_symbol"], msg.get("if_cmp"), msg.get("if_price"),
                                  msg.get("if_action", "route"))
        if msg.get("type") == orders.AUTO_MID:
            return self.start_auto(inst, msg, held)
        what = f"{msg.get('side')} {msg.get('quantity')} {orders.short_symbol(inst.symbol)}"

        def in_time():  # what was checked, and the price the user saw, must still hold
            if age(asked) > LATE:
                raise ValueError(f"not sent: the checks before it took over {LATE:g} s; try again")
        if bracket:
            body = orders.build_bracket(inst, msg.get("side"), msg.get("quantity"), msg.get("tif", "Day"),
                                        msg.get("price"), msg.get("stop"), held, cond, stop_cond, after)
            if msg.get("dry_run"):
                return {"ok": True, "dry_run": True, **orders.preview_complex(body)}
            in_time()
            body, tags = orders.tagged(body)
            data = self.tracked(lambda: orders.place_complex(body),
                                lambda: (got := self.feed.tagged(tags)) and {"complex-order": {"orders": got}},
                                f"bracket {what}")
            for o in data["complex-order"]["orders"]:
                self.feed.placed(o)
            return {"ok": True, **data}
        body = orders.build(inst, msg.get("side"), msg.get("quantity"), msg.get("type", "Limit"),
                            msg.get("tif", "Day"), msg.get("price"), msg.get("stop"), held, cond, after)
        if msg.get("dry_run"):
            return {"ok": True, "dry_run": True, **orders.preview(body)}
        in_time()
        return {"ok": True, **self.place(body, what)}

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
    def condition(symbol, cmp, price, action):
        """A checked condition: refused when its trigger has no last price, or when it is already
        met (tastytrade would act at once: most likely ≥ / ≤ mixed up)."""
        try:
            cond = orders.condition(symbol, cmp, price, action)
        except LookupError as e:
            raise ValueError(f"condition: {e}") from None
        last = orders.last_price(cond["symbol"], cond["instrument-type"])
        if last is None:
            raise ValueError(f"condition: no last price for {orders.short_symbol(cond['symbol'])} to check it against")
        if orders.condition_met(cond, last):
            raise ValueError(f"condition already met: {orders.short_symbol(cond['symbol'])} last {last:f} "
                             f"{orders.CMP[cond['comparator']]} {cond['threshold']} (it would act at once)")
        return cond

    def tracked(self, send, find, what):
        """Send an order or a cancel, once, and return its outcome (orders.follow), however long that
        takes. Once it is late, an error on the board until it is known or the user dismisses it;
        the orders are read every second meanwhile."""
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
        """The user gave up on an order whose outcome is unknown (the x on its board line)."""
        with self.lock:
            if key in self.unsure:
                self.dismissed.add(key)

    def start_auto(self, inst, msg, held):
        """Auto mid: a background loop of mid-price limit orders until filled or cancelled."""
        if msg.get("dry_run"):
            raise ValueError("auto mid has no dry run")
        if msg.get("rest") not in (None, ""):  # (removed: each new book is checked at once)
            raise ValueError("rest: auto mid has none (each new quote is checked at once)")
        with self.lock:
            aid, self.next_auto = f"auto-{self.next_auto}", self.next_auto + 1
        a = orders.AutoMid(aid, inst, msg.get("side"), msg.get("quantity"), msg.get("tif", "Day"),
                           held, self.feed.publish, books=self.books, state=self.feed.state,
                           send=lambda body: self.place(body, f"auto mid {msg.get('side')} "
                                                        f"{body['legs'][0]['quantity']} {orders.short_symbol(inst.symbol)}")["order"])
        with self.lock:
            self.auto[aid] = a
        threading.Thread(target=a.run, daemon=True).start()
        return {"ok": True, "auto": a.summary()}

    def merge_auto(self, items):
        """Show each auto-mid run as one row in place of the API orders it placed (rejected or
        not, answered or not: by the tags it sent them with). A run that stopped with an order still working at the broker
        keeps showing that order in its row (AutoMid._watch_stray), so nothing it placed is ever
        hidden while it can still fill."""
        with self.lock:
            autos = list(self.auto.values())
        tags = {t for a in autos for t in list(a.tags)}
        children = {c for a in autos for c in list(a.children)}
        return [o for o in items if o.get("tag") not in tags and o["order_id"] not in children] + [
            a.summary() for a in autos]

    def cancel(self, oid):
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
            if g and sym and ("symbol" in new or joined):  # (ungrouped widgets don't sync)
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
        """A window's request to tastytrade (api.request there): a GET from the answers kept here
        (api.reads) or, for what isn't kept, sent now; else only a dry run or a watchlist edit
        (orders go through op order)."""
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
            if op == "hello":  # a widget process connected
                with self.lock:
                    w = self.widgets.get(msg["id"])
                    if w:
                        w.conn, w.want = conn, set(msg.get("want", []))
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
            if op == "activate":  # a widget the user just opened is on screen: activate it
                w = self.widgets.get(msg.get("id"))
                if w and w.proc:
                    self.ui.put(("activate", (w.proc.pid, msg.get("below"))))  # on the Tk thread
                return None
            if op == "raised":  # a widget's windows are in place (raise_chain)
                ev = self.raised.pop(msg.get("id"), None)
                ev and ev.set()
                return None
            if op == "raise_all":  # a widget window was activated
                self.raise_all(msg["id"], msg["below"])
                return None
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
            if op == "drop":  # a row dragged from a widget onto the window of process pid
                return {"ok": True, "ids": self.drop(msg["symbol"], int(msg["pid"]))}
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
                self.candles.want(conn, msg["series"], conn.send)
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
            if op in ("show", "quit"):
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
        """Active problems as copy-ready lines, oldest first: what widgets report (stale data,
        feed errors), widgets not starting or not responding, the account's data or the quotes
        not coming, orders whose outcome isn't known. Each is only a problem once something is
        LATE s late, so it shows at once, and goes away when it clears."""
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
        # remember when each began (a changed message keeps its start)
        self.seen = {k: (m, self.seen[k][1] if k in self.seen else now) for k, m in found.items()}
        lines = sorted((t0, k, f"{time.strftime('%H:%M:%S', time.localtime(t0))} {m}")
                       for k, (m, t0) in self.seen.items())
        self.unsure_lines = {line: k for _, k, line in lines if k in self.unsure}  # (those that can be dismissed)
        return [line for *_, line in lines]

    # ---- layout ----
    def save(self):
        with self.lock:  # held while writing: saves come from ipc threads and the Tk thread
            if self.quitting:
                return
            data = {"adder": self.adder_geometry, "locked": self.locked,
                    "widgets": [{"kind": w.kind, "state": w.state} for w in self.widgets.values()]}
            DATA_DIR.mkdir(exist_ok=True)
            tmp = LAYOUT_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=1))
            tmp.replace(LAYOUT_FILE)

    def restore(self):
        try:
            data = json.loads(LAYOUT_FILE.read_text())
        except (OSError, ValueError):
            return
        self.adder_geometry = data.get("adder")
        self.locked = bool(data.get("locked", False))
        self.ui.put(("lock", self.locked))
        for w in data.get("widgets", []):
            if w.get("kind") in WIDGETS:
                self.open(w["kind"], **w.get("state", {}))

    def shutdown(self, wait=3.0):
        """Save the layout, then close every widget and stop services. Auto-mid orders stop
        (their live order is cancelled)."""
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


class GridBackdrop:
    """The snapping grid (ui.GRID_CELLS x GRID_CELLS over the usable screen, cells numbered
    (x,y) from (1,1)) drawn on the desktop: a borderless, see-through, click-through window
    behind every app window. Shown while the layout is unlocked."""
    TITLE = "kurumi grid"

    def __init__(self, root):
        self.root, self.win = root, None

    def show(self, on):
        if on and self.win is None:
            self.win = self.make()
        elif not on and self.win is not None:
            self.win.destroy()
            self.win = None

    def make(self):
        left, top, w, h = ui.screen_area(self.root)
        t = tk.Toplevel(self.root)
        t.title(self.TITLE)
        t.overrideredirect(True)  # no title bar
        t.geometry(f"{round(w)}x{round(h)}+{round(left)}+{round(top)}")
        t.wm_attributes("-transparent", True)
        t.configure(bg="systemTransparent")
        cv = tk.Canvas(t, bg="systemTransparent", highlightthickness=0, width=round(w), height=round(h))
        cv.pack(fill="both", expand=True)
        n = ui.GRID_CELLS
        for i in range(n + 1):  # the same lines GridSnap snaps to
            x = min(round(i * w / n), round(w) - 1)
            y = min(round(i * h / n), round(h) - 1)
            cv.create_line(x, 0, x, h, fill=ui.DIM)
            cv.create_line(0, y, w, y, fill=ui.DIM)
        # every cell numbered (x,y) from (1,1) at the top left
        font, cw, ch = ui.pick_font(10), w / n, h / n
        for i in range(n):
            for j in range(n):
                cv.create_text((i + 0.5) * cw, (j + 0.5) * ch, text=f"({i + 1},{j + 1})", fill=ui.DIM, font=font)
        t.after(50, lambda: ui.make_backdrop(self.TITLE))
        return t


class AdderWindow:
    """The session's only window: the add-widget box ("widget", ▾; as wide as a symbol box)
    at the left, lock and refresh (restart every widget on fresh data) at the right, and the
    problems board under them. Resizable, snapping to the grid like the widgets; the content
    never changes its size: the widget kinds drop down over the board (as few rows as fit, the
    trackpad scrolls them), and the board scrolls when there are more problems than fit.
    New: ADDER_CELLS grid cells (wider if the top row needs it)."""

    def __init__(self, root, session):
        self.root, self.s = root, session
        root.title("kurumi trade")
        root.configure(bg=ui.BG)
        icon = ASSETS_DIR / "icon.png"
        if icon.exists():
            root.iconphoto(True, tk.PhotoImage(file=str(icon)))
        if session.adder_geometry:
            root.geometry(session.adder_geometry)
        font = ui.pick_font(12)
        # search box for widget kinds, with a dropdown arrow; matches drop down over the board
        self.var = tk.StringVar()
        top = tk.Frame(root, bg=ui.BG)
        top.pack(fill="x", padx=ui.MARGIN, pady=(ui.MARGIN, 0))
        tk.Frame(root, bg=ui.GRID, height=1).pack(fill="x", padx=ui.MARGIN, pady=(4, 0))  # rule, as every widget
        self.entry = e = ui.entry(top, font, SYMBOL_CHARS, self.var)
        root.update_idletasks()
        bw, bh = e.box.winfo_reqwidth(), e.box.winfo_reqheight()  # a symbol box's size
        cw = tkfont.Font(font=font).measure("0")
        arrow = ui.DropArrow(e.box, font, self.toggle)  # as ui.Dropdown's
        arrow.pack(side="right", padx=(cw, cw // 2), before=e)
        e.box.configure(width=bw, height=bh)
        e.box.pack_propagate(False)  # the arrow inside: still as wide as a symbol box
        e.set_hint("widget")
        e.pack(side="left", ipady=3)
        self.arrow = arrow
        # at the right, as every top row's buttons (ui.ButtonRow): lock (inverted while locked) refresh
        self.row = ui.ButtonRow(top, font, [[("lock", lambda: self.s.set_locked(not self.s.locked), None),
                                             ("refresh", self.refresh, None)]])
        self.row.pack(side="right")
        self.lockb, self.refreshb = self.row.buttons["lock"], self.row.buttons["refresh"]
        # the add box: what a new (ADDER_CELLS) controller's top row leaves next to lock / refresh,
        # (symbolbox.list_px: every list box's width)
        bw = list_px(root, font)
        e.box.configure(width=bw)
        lead = bw  # the add box; the buttons' outline BOX_GAP from it (2 chars, cramped 1)
        top.bind("<Configure>", lambda ev: self.row.fit(ev.width - lead, box=True), add="+")
        self.top = top
        self.list = None  # the widget kinds (ui.drop_list), while open; over the board
        self.font = font
        # problems board: active problems only, as plain text lines (select + Cmd-C); fills the
        # window under the top row and scrolls (trackpad) when they don't fit
        self.board = tk.Frame(root, bg=ui.BG)
        self.board.pack(fill="both", expand=True, padx=ui.MARGIN, pady=(4, ui.MARGIN))
        self.text = tk.Text(self.board, font=font, bg=ui.BG, fg=ui.DN, wrap="word", width=1, height=1,
                            spacing1=2,  # a little air between problems
                            relief="flat", bd=0, highlightthickness=0, padx=0, pady=0, insertwidth=0,
                            selectbackground=ui.SEL_BG, selectforeground=ui.HI,
                            inactiveselectbackground=ui.SEL_BG, state="disabled")
        self.text.pack(fill="both", expand=True)
        # a wrapped line continues under the text after its time stamp ("HH:MM:SS ")
        self.text.tag_configure("line", lmargin2=9 * tkfont.Font(font=font).measure("0"))
        self.text.tag_configure("x", foreground=ui.FG)
        self.text.tag_configure("empty", foreground=ui.DIM)  # "no errors", as "no positions"
        self.lines = None
        self.show_problems(session.problems())
        self.board_tick = 0
        self.matches = []
        e.bind("<FocusIn>", lambda ev: self.focused(), add="+")  # (add: the "widget" hint listens too)
        e.bind("<KeyRelease>", lambda ev: ev.keysym in ("Return", "Up", "Down", "Escape") or self.filter())
        e.bind("<Return>", lambda ev: self.list and self.pick(0 if self.list.sel is None else self.list.sel))
        e.bind("<Down>", lambda ev: self.list and self.list.move(1))
        e.bind("<Up>", lambda ev: self.list and self.list.move(-1))
        e.bind("<Escape>", lambda ev: self.done())
        e.bind("<FocusOut>", lambda ev: root.after(200, lambda: root.focus_get() is e or self.hide()), add="+")
        # least size: the top row in full (box, lock, refresh) over one line of the board. A new
        # controller (or one saved smaller, as the old auto-sized one) is ADDER_CELLS
        root.update_idletasks()
        least = (max(lead + BOX_GAP[1] * cw + self.row.least + 2 * ui.MARGIN, ui.min_width(root, ADDER_CELLS[0])),  # never narrower than new
                 ui.min_height(root))  # MIN_ROWS grid cells: the top row over a few lines of the board
        root.minsize(*least)
        size = (session.adder_geometry or "").split("+")[0]
        try:
            w, h = (int(v) for v in size.split("x"))
        except ValueError:
            w = h = 0
        if w < least[0] or h < least[1]:
            w, h = ui.cells_size(root, *ADDER_CELLS)
            w = max(least[0], w)
            pos = (session.adder_geometry or "+").split("+", 1)
            root.geometry(f"{w}x{h}" + ("+" + pos[1] if len(pos) > 1 and pos[1] else ""))
        self.matches = []
        ui.GridSnap(root)  # position and size snap to the screen grid
        self.grid = GridBackdrop(root)  # shown while unlocked
        self.show_lock(session.locked)
        root.bind("<Configure>", self.moved, add="+")  # (add: GridSnap listens too)
        root.protocol("WM_DELETE_WINDOW", self.quit)
        root.createcommand("tk::mac::Quit", self.quit)  # Cmd-Q / dock menu Quit
        root.createcommand("tk::mac::ReopenApplication", self.show)  # dock icon clicked
        # activating the adder (click, Cmd-Tab, dock) brings every widget window forward too
        root.bind("<Activate>", lambda e: e.widget is root and root.after_idle(self.activated), add="+")
        root.after(200, self.poll)
        self.raises()

    def raises(self):
        """The adder below a window another session window's activation names (raise_all),
        handled at once: the chain waits for it."""
        while not self.s.ui_raise.empty():
            below, done = self.s.ui_raise.get()
            ui.raise_windows(below)
            done and done.set()
        self.root.after(RAISE_POLL_MS, self.raises)

    def moved(self, e):
        if e.widget is self.root:
            g = self.root.geometry()
            if g != self.s.adder_geometry:
                self.s.adder_geometry = g

    def refresh(self):
        """Restart every widget on fresh data (Session.refresh), off the Tk thread."""
        if self.refreshb.disabled:
            return
        self.refreshb._set(disabled=True)

        def work():
            try:
                self.s.refresh()
            finally:
                self.s.ui.put(("refreshed", None))
        threading.Thread(target=work, daemon=True).start()

    def show_lock(self, locked):
        """Locked: the lock button inverted, the search box disabled (nothing can be added), the
        desktop grid hidden."""
        self.lockb._set(selected=locked)
        self.grid.show(not locked)
        if locked:
            self.done()
        ui.set_enabled(self.entry, not locked)
        self.arrow.configure(fg=ui.DIM if locked else ui.FG)  # as a disabled ui.Dropdown

    def filter(self):
        """The widget kinds matching the box, dropped down over the board (ui.drop_list, as
        every dropdown): a new list when the matches change; anything else (focus in, a key that
        doesn't change the text) leaves the open list and its scroll position alone."""
        q = self.var.get().strip().lower()
        matches = ([k for k in WIDGETS if k.startswith(q)] +
                   [k for k in WIDGETS if q in k and not k.startswith(q)])
        if matches == self.matches and self.list:
            return
        self.matches = matches
        self.hide()
        if matches:
            self.list = ui.drop_list(self.entry.box, self.font, matches, self.pick,
                                     width=self.root.winfo_width() - 2 * ui.MARGIN, on_outside=self.done)
            self.arrow.set_open(True)

    def focused(self):
        if not self.s.locked:
            self.filter()

    def hide(self):
        if self.list:
            self.list.destroy()
            self.list = None
        self.arrow.set_open(False)

    def toggle(self):
        """The arrow: open the widget list, or close it if it is open (nothing while locked:
        no widget can be added)."""
        if self.s.locked:
            return
        if self.list:
            self.done()
        else:
            self.entry.click()
            self.filter()

    def done(self):
        self.var.set("")
        self.root.focus_set()
        self.hide()

    def pick(self, k):
        if self.s.locked:
            return "break"
        kind = self.matches[k]
        self.done()
        self.s.open(kind, front=True)
        return "break"

    def activated(self):
        """The session app was activated: the widgets below its key window (a dock click can
        come before any window is key: the controller's)."""
        n = ui.key_window_number() or ui.window_number()
        if n:
            self.s.raise_all(None, n)

    def show(self):
        """Dock icon clicked: the controller and every widget forward. Its activation raises
        them too, but a click while the session is already active activates nothing."""
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()
        self.root.after(100, self.activated)

    def poll(self):
        while not self.s.ui.empty():
            op, arg = self.s.ui.get()
            if op == "quit":
                return self.quit()
            if op == "show":
                self.show()
            if op == "activate":  # a widget the user just opened: activate it, the controller below it
                pid, below = arg
                ui.activate_pid(pid)
                if below:
                    ui.raise_windows(below)
            if op == "lock":
                self.show_lock(arg)
            if op == "refreshed":
                self.refreshb._set(disabled=False)
        self.s.reap()
        self.board_tick += 1
        if self.board_tick % 5 == 0:  # once a second
            self.show_problems(self.s.problems())
        self.root.after(200, self.poll)

    def show_problems(self, lines):
        """The board shows exactly the active problems ("no errors", dim, when there are none);
        the window keeps its size: more than fit scroll. The view stays where the user scrolled it."""
        if lines == self.lines:
            return
        self.lines = lines
        t = self.text
        top = t.yview()[0]
        t.configure(state="normal")
        t.delete("1.0", "end")
        for i, line in enumerate(lines):
            t.insert("end", ("\n" if i else "") + line, "line")
            key = self.s.unsure_lines.get(line)
            if key:  # an order's unknown outcome: x dismisses it (the app stops looking for it)
                t.insert("end", "  x", ("line", "x", key))
                t.tag_bind(key, "<ButtonRelease-1>", lambda e, k=key: self.s.dismiss(k))
        if not lines:
            t.insert("1.0", "no errors", "empty")
        t.configure(state="disabled")
        t.yview_moveto(top)

    def quit(self):
        self.s.shutdown()
        self.root.destroy()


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


def main():
    try:  # one main session: a second launch brings the running one forward
        if ipc.call("show", timeout=1).get("ok"):
            print("kurumi trade is already running")
            return
    except OSError:
        pass
    RUN_DIR.mkdir(mode=0o700, exist_ok=True)
    if RUN_DIR.stat().st_uid != os.getuid():
        sys.exit(f"{RUN_DIR} belongs to another user")
    clean_stale_sessions()
    CONTROL_SOCK.unlink(missing_ok=True)
    sdir = RUN_DIR / f"session-{os.getpid()}"
    sdir.mkdir()
    env = {**os.environ, "TT_SESSION_DIR": str(sdir), "TT_CONTROL_SOCK": str(CONTROL_SOCK)}
    session = Session(lambda module, args: subprocess.Popen([sys.executable, "-m", module, *args],
                                                            cwd=ROOT, env=env))
    session.dir = sdir
    server = ipc.serve(CONTROL_SOCK, session.handle)
    session.account.start()
    threading.Thread(target=session.watch_sleep, daemon=True).start()
    try:
        root = tk.Tk()
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, lambda *_: session.ui.put(("quit", None)))
        session.restore()
        AdderWindow(root, session)
        root.mainloop()
    finally:
        server.close()
        CONTROL_SOCK.unlink(missing_ok=True)
        shutil.rmtree(sdir, ignore_errors=True)
