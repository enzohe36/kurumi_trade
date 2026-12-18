"""What every panel runs on: its own thread and message loop (nothing of it blocks another panel), the link to the session, the parts of its view sent to the browsers.

A panel talks to the session through its Link: it says hello, reports state, gets "set" / "close" and the pushes it wants (Link). Its view is a set of named parts (put()): each is sent to every browser when it changes, and all of them to a browser that connects. What the user does there comes back as events ({"ev": name, ...} -> ev_<name>(m)), on the panel's thread, as everything else it does (call(), after(), work()), so a panel's state needs no lock.
"""
import heapq
import itertools
import json
import queue
import subprocess
import sys
import threading
import time
import traceback

from .. import api
from ..timing import LATE, PACE, age

GROUPS = (1, 2, 3)  # the link groups (their colors: the page's)
BEAT = 5.0          # s between a panel's heartbeats (the session: "not responding" without them)


class Proc:
    """What the session takes for a widget's process: running until its panel ends."""

    def __init__(self, panel):
        self.panel, self.pid, self.ended = panel, panel.id, threading.Event()

    def poll(self):
        return 0 if self.ended.is_set() else None

    def terminate(self):
        self.panel.post({"op": "close"})

    kill = terminate

    def wait(self, timeout=None):
        if not self.ended.wait(timeout):
            raise subprocess.TimeoutExpired("panel", timeout)
        return 0


class Conn:
    """The session's end of a panel's link: what it sends lands in the panel's loop. Bars come on the thread that read them (a long history would hold the panel up), as in a window."""

    def __init__(self, panel):
        self.panel = panel

    def send(self, msg):
        if msg.get("op") in ("bars", "feed"):
            self.panel.on_bars(msg)
        else:
            self.panel.post(msg)

    def send_data(self, msg, raw):
        self.send({**msg, "data": json.loads(raw or b"{}")})


class Link:
    """A panel's link to the session, in the same process: what it sends is handled as a control request (Session.handle), what the session sends comes to its loop."""

    def __init__(self, panel):
        self.panel, self.hub, self.wid = panel, panel.hub, panel.id
        self.conn = Conn(panel)
        self.refs, self.waiting = itertools.count(1), {}
        self.problems, self.quoted, self.series = {}, {}, None

    def send(self, msg):
        if not self.panel.closed:  # (a thread of a closed panel asks for nothing more)
            self.hub.handle(self.conn, {**msg, "id": self.wid})

    def health(self, key, problem):
        """Report a problem (text) under key, or None once it's gone; sent only on change."""
        if self.problems.get(key) == problem:
            return
        if problem is None:
            self.problems.pop(key, None)
        else:
            self.problems[key] = problem
        self.send({"op": "health", "problems": dict(self.problems)})

    def report(self, **state):
        self.send({"op": "state", "state": state})

    def want_quotes(self, by_kind):
        """The symbols this panel shows now, {orders.QUOTE_KIND value: [symbols]}: {"op": "quotes", "items"} comes every second with all of them."""
        if by_kind != self.quoted:
            self.quoted = by_kind
            self.send({"op": "quotes", "want": by_kind})

    def want_candles(self, series, days=None):
        """The bars this panel shows now, [(symbol, bar size)]: Panel.on_bars gets them, then every change. days: how far back it needs them (None: all the feed has)."""
        series = sorted(series)
        if (series, days) != self.series:
            self.series = (series, days)
            self.send({"op": "candles", "series": series, **({"days": days} if days else {})})

    def request(self, msg, callback):
        """Send a request (e.g. {"op": "order", ...}); callback(reply) runs on the panel's thread."""
        ref = next(self.refs)
        self.waiting[ref] = callback
        self.send({**msg, "ref": ref})


class Panel:
    WANT = ()        # pushes the session sends it: "orders", "account", "watchlists"
    CELLS = (5, 14)  # a new panel's size in grid cells
    LEAST = (5, 4)   # its least size

    def __init__(self, hub, wid, state, front=False):
        self.hub, self.id, self.state, self.front = hub, wid, dict(state), front
        self.kind = type(self).__module__.rsplit(".", 1)[-1]
        self.inbox, self.timers, self.seq = queue.Queue(), [], itertools.count()
        self.parts, self.sent, self.plock = {}, {}, threading.Lock()
        self.closed = False
        self.boxes = {}  # name -> symbols.Box
        self.group = state.get("group") if state.get("group") in GROUPS else None
        self.proc, self.link = Proc(self), Link(self)

    # ---- its loop ----
    def start(self):
        threading.Thread(target=self.run, daemon=True, name=f"{self.kind}-{self.id}").start()

    def run(self):
        try:
            self.link.send({"op": "hello", "want": list(self.WANT)})
            self.put("group", self.group)
            self.guard(self.setup)
            self.link.report(group=self.group)
            self.beat()
            while not self.closed:
                now = time.monotonic()
                while self.timers and self.timers[0][0] <= now:
                    _, _, live, fn = heapq.heappop(self.timers)
                    if live[0]:
                        self.guard(fn)
                wait = max(0.0, self.timers[0][0] - time.monotonic()) if self.timers else None
                try:
                    m = self.inbox.get(timeout=wait)
                except queue.Empty:
                    continue
                self.guard(self.dispatch, m)
        finally:
            self.closed = True
            self.guard(self.cleanup)
            self.hub.handle(self.link.conn, None)  # (disconnected: its quotes and bars are dropped)
            self.proc.ended.set()
            self.hub.panel_ended(self)

    def guard(self, fn, *a):
        """Run fn; an error in it goes to the board and the log, and the panel goes on."""
        try:
            fn(*a)
        except Exception as e:
            traceback.print_exc(file=sys.stderr)
            if not self.closed:
                self.link.health("bug", f"error: {type(e).__name__}: {e}")

    def dispatch(self, m):
        if callable(m):
            m()
            return
        op = m.get("op")
        if op == "close":
            self.closed = True
        elif op == "reply":
            cb = self.link.waiting.pop(m.get("ref"), None)
            cb and cb(m)
        elif op == "ev":
            fn = getattr(self, "ev_" + str(m.get("ev")), None)
            fn and fn(m)
        elif op == "lock":
            pass  # (the page takes the lock from the hub)
        else:
            if op == "set" and "group" in m:
                self.set_group(m["group"])
            self.on_session(m)

    def beat(self):
        self.link.send({"op": "alive"})
        self.after(BEAT, self.beat)

    def post(self, m):
        """From any thread: a message, or a function, for the panel's thread."""
        self.inbox.put(m)

    call = post

    def after(self, s, fn):
        """fn on the panel's thread in s seconds; returns a handle for cancel()."""
        live = [True]
        heapq.heappush(self.timers, (time.monotonic() + s, next(self.seq), live, fn))
        return live

    @staticmethod
    def cancel(handle):
        if handle:
            handle[0] = False

    def work(self, fn, done=None):
        """fn() on a thread of its own; done(result, error) back on the panel's thread."""
        def run():
            try:
                r, e = fn(), None
            except Exception as x:
                r, e = None, x
            if done and not self.closed:
                self.post(lambda: done(r, e))
        threading.Thread(target=run, daemon=True).start()

    def until_answered(self, work, wanted=lambda: True, key=None, what=""):
        """work()'s result, from a worker thread: while tastytrade doesn't answer it is tried again every PACE s for as long as wanted(); None once it isn't. Other errors (a "no") are raised. key, what: the board's line meanwhile, once it is LATE s late."""
        t0 = time.time()
        try:
            while wanted() and not self.closed:
                try:
                    return work()
                except (OSError, api.ApiError) as e:
                    if not api.unanswered(e):
                        raise
                    if key and age(t0) > LATE:
                        self.call(lambda e=e: self.link.health(key, f"{what}: {api.why(e)}"))
                time.sleep(PACE)
        finally:
            if key:
                self.call(lambda: self.link.health(key, None))

    # ---- its view ----
    def put(self, name, value):
        """Set a part of the view; sent to the browsers when it changed."""
        raw = json.dumps(value, separators=(",", ":"))
        with self.plock:
            if self.sent.get(name) == raw:
                return
            self.sent[name], self.parts[name] = raw, value
        self.hub.cast({"op": "part", "id": self.id, "name": name, "value": value})

    def emit(self, name, to=None, **m):
        """Something that happened, to the browsers open now (not kept for later ones); to: only that one (an event's m["from"]: what only the page that asked is missing)."""
        msg = {"op": "emit", "id": self.id, "name": name, **m}
        if to is None:
            self.hub.cast(msg)
        else:
            to.send(msg)

    def flash(self, text, at="list"):
        """A failed action the user just took: red, dropped under the control used (at: a box's id, or "list": over the top of the list), until the next click or key."""
        self.emit("note", at=at, text=str(text))

    def snapshot(self):
        with self.plock:
            return {"id": self.id, "kind": self.kind, "state": self.shown_state(), "parts": dict(self.parts)}

    def shown_state(self):
        st = self.hub.widgets.get(self.id)
        st = st.state if st else self.state
        return {k: st.get(k) for k in ("cell", "z")}

    def title(self, text):
        self.put("title", text)

    # ---- link group ----
    def set_group(self, group):
        self.group = group if group in GROUPS else None
        self.put("group", self.group)
        self.link.report(group=self.group)

    def ev_group(self, m):
        if not self.hub.locked:
            self.set_group(m.get("group"))

    # ---- symbol boxes (symbols.Box) ----
    def ev_search(self, m):
        b, q = self.boxes.get(m.get("box")), str(m.get("q") or "").strip()
        if b and q:
            b.search(q, m.get("seq"))

    def ev_pick(self, m):
        b = self.boxes.get(m.get("box"))
        b and b.picked_by_user(m.get("text"))

    def pick(self, symbol, **more):
        """A row clicked (or dropped on nothing of its own): its symbol to the link group, and what `more` says (trade=True, free=True, form=...: Session.link_symbol)."""
        self.link.request({"op": "link_symbol", "symbol": symbol, **more},
                          lambda r: r.get("ok") or self.flash(r.get("error", "failed")))

    # ---- for the kinds ----
    def setup(self):
        """Once, on its thread, after hello: the first parts."""

    def cleanup(self):
        """Once it has closed."""

    def on_session(self, m):
        """A message from the session: "set", and the pushes of WANT."""

    def on_bars(self, m):
        """Bars asked for with link.want_candles (on the thread that read them)."""
