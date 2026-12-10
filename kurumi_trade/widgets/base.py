"""Runtime shared by widget processes: launch args, the link to the main session, window setup.

A widget is launched by the main session as `python -m kurumi_trade.widgets.<kind> --id N
--state JSON`. It reports state changes (symbol, period, group, geometry) over the link, and
applies "set" / "close" messages from the session. Windows snap to the screen grid (GridSnap);
while the layout is locked ({"op": "lock"}, handled here) they can't be closed or resized and
their link group can't be changed. Run without --id it is standalone
(development only): its own temp dir, no link, its own dock icon.
"""
import argparse
import atexit
import json
import os
import queue
import shutil
import threading
from pathlib import Path

from .. import ipc
from ..paths import RUN_DIR, session_dir
from ..ui import (GridSnap, GroupButton, cells_size, come_forward, hide_dock_icon, key_window_number, lock_windows,
                  order_front, raise_windows, window_number)


RAISE_POLL_MS = 15  # raise messages are handled this soon (the session waits for each in turn)
FRONT = False  # --front: the user just opened this widget


def parse_args(standalone_args):
    """standalone_args(parser) adds positional args for standalone runs; returns (id, state)."""
    p = argparse.ArgumentParser()
    p.add_argument("--id", type=int)
    p.add_argument("--state", type=json.loads, default={})
    p.add_argument("--front", action="store_true")  # just opened by the user: come to the front
    standalone_args(p)
    a = p.parse_args()
    global FRONT
    FRONT = a.front
    return a.id, a


def data_dir():
    """The main session's shared temp dir; standalone: a private one, removed at exit."""
    d = session_dir()
    if d is None:
        d = RUN_DIR / f"session-{os.getpid()}"
        RUN_DIR.mkdir(mode=0o700, exist_ok=True)
        d.mkdir(exist_ok=True)
        atexit.register(shutil.rmtree, d, ignore_errors=True)
    return d


class Link:
    """Connection to the main session. Messages are queued for the Tk thread (poll()).
    want: updates the session should push, e.g. ["orders"] -> {"op": "orders", "orders": [...]}."""

    current = None  # this process's link (shared parts, e.g. the symbol box, report health on it)

    def __init__(self, wid, want=()):
        Link.current = self
        self.wid, self.conn, self.inbox = wid, None, queue.Queue()
        self.raises = queue.Queue()  # {"op": "raise"}: handled at once (setup_window), apart from the rest
        self.ref, self.waiting = 0, {}  # request ref -> callback(reply)
        self.locked = False  # layout lock (session): no close button, no resizing
        self.problems = {}   # active problems reported to the session (health())
        if wid is None:
            return
        self.conn = ipc.connect(Path(os.environ["TT_CONTROL_SOCK"]))
        self.conn.send({"op": "hello", "id": wid, "want": list(want)})
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for m in self.conn:
            (self.raises if m.get("op") == "raise" else self.inbox).put(m)
        self.inbox.put({"op": "close"})  # main session ended: close with it

    def send(self, msg):
        if self.conn:
            self.conn.send({**msg, "id": self.wid})

    def health(self, key, problem):
        """Report a problem (text) under key, or None once it's gone. Sent only on change; the
        session shows it in the controller once it has lasted a while (brief ones never show)."""
        if self.problems.get(key) == problem:
            return
        if problem is None:
            self.problems.pop(key, None)
        else:
            self.problems[key] = problem
        self.send({"op": "health", "problems": dict(self.problems)})

    def report(self, **state):
        self.send({"op": "state", "state": state})

    def request(self, msg, callback):
        """Send a request (e.g. {"op": "order", ...}); callback(reply) runs on the Tk thread
        from poll() when the session answers."""
        if not self.conn:
            callback({"ok": False, "error": "no session (standalone)"})
            return
        self.ref += 1
        self.waiting[self.ref] = callback
        self.send({**msg, "ref": self.ref})

    def poll(self):
        """Messages from the session; replies go to their request's callback instead."""
        while True:
            try:
                m = self.inbox.get_nowait()
            except queue.Empty:
                return
            if m.get("op") == "lock":
                self.locked = GroupButton.locked = bool(m.get("locked"))
                lock_windows(self.locked)
            elif m.get("op") == "reply":
                cb = self.waiting.pop(m.get("ref"), None)
                cb and cb(m)
            else:
                yield m


def setup_window(root, link, geometry=None, cells=None):
    """Hide the dock icon (session mode), restore geometry (none saved: cells = (cols, rows) grid
    cells, the widget's default size), report moves/resizes, and bring all the session's
    windows forward when this one is activated."""
    if link.conn:
        hide_dock_icon()
        root.bind("<Activate>", lambda e: e.widget is root and root.after_idle(
            lambda: (n := key_window_number()) and link.send({"op": "raise_all", "below": n})), add="+")
    if geometry:
        root.geometry(geometry)
    elif cells:
        root.geometry("{}x{}".format(*cells_size(root, *cells)))
    job = [None]

    def moved(e):
        if e.widget is root:
            if job[0]:
                root.after_cancel(job[0])
            job[0] = root.after(500, lambda: link.report(geometry=root.geometry()))
    root.bind("<Configure>", moved, add="+")
    GridSnap(root)

    def raises():  # another session window was activated: this one goes directly below the
        # window the session names (one window after another, so their order is kept); acked
        while True:
            try:
                m = link.raises.get_nowait()
            except queue.Empty:
                break
            raise_windows(m.get("below"))
            if m.get("ack"):
                link.send({"op": "raised"})
        root.after(RAISE_POLL_MS, raises)
    raises()

    def beat():  # heartbeat from the window loop: a hung window stops it ("not responding")
        link.send({"op": "alive"})
        root.after(5000, beat)
    beat()
    root.after(50, lambda: (root.lift(), root.focus_force()))
    if FRONT:  # opened by the user (adder, a click): over the controller and every other window
        # A window an inactive process shows opens behind the active app's (the controller), and
        # ordering it in front can come before macOS has shown it; activation (handed over by
        # the session) gives it focus but doesn't reorder it on macOS 14. So: in front once
        # shown, again when the activation arrives, and the session puts the controller below it.
        pending = [True]

        def on_activate(e):
            if e.widget is root and pending[0]:
                pending[0] = False
                root.after_idle(order_front)
        root.bind("<Activate>", on_activate, add="+")
        root.after(3000, lambda: pending.__setitem__(0, False))  # only the first activation

        def settle(n, left):
            # Something may still order other session windows over it (seen on macOS 14, cause
            # not pinned down): while it is the focused window, put it in front again; at the end,
            # every other session window goes directly below it (raise-together). Stops as soon
            # as the user focuses another window.
            if key_window_number() != n:
                return
            order_front()
            if left:
                root.after(left[0], settle, n, left[1:])
            else:
                link.send({"op": "raise_all", "below": n})

        def front(tries=40):  # once the window is on screen (building it can take a while)
            if root.winfo_ismapped() and root.winfo_viewable() and window_number():
                come_forward()
                n = window_number()
                link.send({"op": "activate", "below": n})  # the session hands activation over
                root.after(200, settle, n, [300, 500, 500])  # at 0.2, 0.5, 1 and 1.5 s
            elif tries:
                root.after(50, front, tries - 1)
        root.after(50, front)
    root.after(500, lambda: link.locked and lock_windows(True))  # a lock that came before the window showed
