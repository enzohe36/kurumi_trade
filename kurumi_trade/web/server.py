"""The web server: the main session without a window of its own, and the page that shows it.

- Hub: the session (session.Session: orders, the account, quotes, bars, link groups, the layout), its widgets run as panels in this process (panels/), one thread each, instead of processes with windows.
- One port serves the page (static/, plain files) and its WebSocket (/ws). A browser first sends the login token (api_keys/web_token.txt, made at the first start); a WebSocket from another site's page (its Origin isn't this server) is refused, so no page open in the user's browser can reach the session.
- Every browser shows the same panels: the layout is the session's (data/layout.json), and a change in one shows in the others.
- A browser gets a beat every BEAT s and names the last one it saw with everything it sends: what a page more than LATE s behind sends that would place or cancel an order is refused (Hub.browser_event: `late`), and the page dims by itself when the beats stop.
- The control socket (client.py): paths.CONTROL_SOCK.

Run: python3 -m kurumi_trade.web [--host 127.0.0.1] [--port 8787]
"""
import argparse
import hmac
import json
import mimetypes
import os
import queue
import secrets
import shutil
import signal
import sys
import threading
import time
import urllib.parse
from pathlib import Path

from websockets.datastructures import Headers
from websockets.exceptions import ConnectionClosed
from websockets.http11 import Response
from websockets.sync.server import serve

from .. import api, dxlink, ipc, market, panels
from ..paths import ASSETS_DIR, CONTROL_SOCK, DATA_DIR, KEY_DIR, RUN_DIR
from ..session import Session, clean_stale_sessions
from ..timing import LATE, PACE, TYPING

STATIC = Path(__file__).resolve().parent / "static"
LAYOUT_FILE = DATA_DIR / "layout.json"
OLD_LAYOUT = DATA_DIR / "web_layout.json"  # its earlier name (main() renames it once)
TOKEN_FILE = KEY_DIR / "web_token.txt"
ICONS = {"favicon.png": "favicon.png", "favicon.ico": "favicon.png", "icon.png": "icon.png"}  # path -> file in assets/: the tab icon (browsers also ask for /favicon.ico by themselves: the same PNG), the home screen icon
GRID = (49, 30)        # px: a grid cell of the page (30 columns on a 1470 px wide screen)
BEAT = 0.5             # s between beats to a browser
OUT_MAX = 5000         # messages waiting for a browser that doesn't read: then its connection is closed
RUN = f"{os.getpid()}-{int(time.time())}"  # this run of the server: a page that reconnects to another one loads itself again (the page's code may have changed with the server's)


def static_mark():
    """The page's files as they are now (name, time written, size of each): another mark, another page."""
    return tuple(sorted((str(f.relative_to(STATIC)), f.stat().st_mtime_ns, f.stat().st_size) for f in STATIC.rglob("*") if f.is_file()))
CONTROLLER = {"cells": [5, 14], "least": [5, 4]}


def token():
    """The login token, made once (owner-only file)."""
    if not TOKEN_FILE.exists():
        KEY_DIR.mkdir(exist_ok=True)
        fd = os.open(TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_urlsafe(24) + "\n")
    return TOKEN_FILE.read_text().strip()


class Browser:
    """A connected page. Messages to it wait in a queue with a thread of its own, so one that doesn't read holds nothing up; too many waiting and it is dropped (it reconnects and gets everything again)."""

    def __init__(self, ws):
        self.ws, self.out, self.open = ws, queue.Queue(), True
        threading.Thread(target=self.write, daemon=True).start()

    def send(self, msg):
        if self.open:
            if self.out.qsize() > OUT_MAX:
                self.close()
            else:
                self.out.put(msg if isinstance(msg, str) else json.dumps(msg, separators=(",", ":")))

    def write(self):
        try:
            while self.open:
                self.ws.send(self.out.get())
        except (ConnectionClosed, OSError):
            pass
        self.open = False

    def close(self):
        self.open = False
        self.out.put("{}")  # (wakes the writer)
        try:
            self.ws.close()
        except Exception:
            pass


class Hub(Session):
    def __init__(self):
        super().__init__(self.spawn_panel, DATA_DIR / "conditions.json")
        self.panels = {}       # id -> its running panel
        self.prefetch = False  # main() turns it on (fetch_ahead; tests are offline)
        self.browsers = set()
        self.block = threading.Lock()
        self.beats = {}        # beat number -> when it was sent
        self.beat_n = 0
        self.controller = {"cell": None, "z": 0}
        self.z = 0
        self.board = None      # the problems last sent
        self.stop = threading.Event()

    # ---- panels in place of processes ----
    def spawn_panel(self, kind, args):
        wid, state = int(args[args.index("--id") + 1]), json.loads(args[args.index("--state") + 1])
        w = self.widgets[wid]
        if not w.state.get("cell"):
            w.state["cell"] = self.cell_for(panels.load(kind).CELLS, wid)
        if "--front" in args or not w.state.get("z"):
            self.z += 1
            w.state["z"] = self.z
        if self.prefetch and kind in ("chart", "minicharts"):
            self.fetch_ahead()
        p = self.panels[wid] = panels.load(kind)(self, wid, state, "--front" in args)
        self.cast({"op": "panel", **p.snapshot()})
        p.start()
        return p.proc

    @staticmethod
    def fetch_ahead():
        """What every chart and mini chart needs before its first bar, asked for as its panel starts instead of after its symbol is looked up: the holiday lists and the feed's token (api.Reads keeps them, and gives one answer to all who ask meanwhile). A failure is the panel's to report when it asks itself."""
        def quiet(work):
            try:
                work()
            except Exception:
                pass
        for work in (lambda: market.load_holidays(api.access_token()), lambda: api.request("GET", dxlink.TOKEN, api.access_token())):
            threading.Thread(target=quiet, args=(work,), daemon=True).start()

    def cell_for(self, cells, wid=None):
        """Where a new panel goes: the top left, in front of everything, the controller too (the user moves it from there)."""
        return [0, 0, *cells]

    def panel_ended(self, p):
        if self.panels.get(p.id) is p:
            del self.panels[p.id]
        self.cast({"op": "gone", "id": p.id})

    def drop_on(self, symbol, wid):
        """A row dragged onto panel wid (Session.drop)."""
        return self.drop(symbol, wid)

    # ---- browsers ----
    def cast(self, msg):
        raw = json.dumps(msg, separators=(",", ":"))
        with self.block:
            for b in list(self.browsers):
                b.send(raw)

    def init(self):
        with self.lock:
            ps = [p.snapshot() for p in self.panels.values()]
        self.beats.setdefault(self.beat_n, time.time())  # (what it gets now is as new as a beat)
        return {"op": "init", "run": RUN, "beat": self.beat_n, "grid": list(GRID), "late": LATE, "typing": TYPING, "kinds": panels.kinds(), "locked": self.locked,
                "controller": {**CONTROLLER, **self.controller}, "panels": ps, "board": self.board_lines()}

    def board_lines(self):
        """The active problems for the page: when each began (the page shows it in its own time zone), its text, and the key to dismiss it by (an order's unknown outcome)."""
        self.problems()
        with self.lock:
            return [{"t": t0, "text": m, **({"key": k} if k in self.unsure or k in self.conds.notes else {})}
                    for k, (m, t0) in sorted(self.seen.items(), key=lambda kv: (kv[1][1], kv[0]))]

    def late(self, seen):
        """Whether the page that saw beat `seen` last is more than LATE s behind."""
        at = self.beats.get(seen)
        return at is None or time.time() - at > LATE

    def browser_event(self, b, m):
        op = m.get("op")
        if op == "ev":
            p = self.panels.get(m.get("id"))
            if p:
                p.post({**m, "late": self.late(m.get("seen")), "from": b})
        elif op == "geom":
            self.set_cell(m.get("id"), m.get("cell"))
        elif op == "front":
            self.to_front(m.get("id"))
        elif op == "open":
            if self.locked:
                return b.send({"op": "refused", "what": "open", "error": "layout is locked"})
            if m.get("kind") in panels.kinds():
                self.open(m["kind"], front=True)
        elif op == "close":
            if not self.locked and m.get("id") in self.panels:
                self.panels[m["id"]].post({"op": "close"})
        elif op == "lock":
            self.set_locked(bool(m.get("locked")))
        elif op == "refresh":
            threading.Thread(target=self.refresh_all, daemon=True).start()
        elif op == "dismiss":
            self.dismiss(m.get("key"))
        elif op == "drop":
            try:
                self.drop_on(str(m.get("symbol")), m.get("to"))
            except (KeyError, ValueError):
                pass

    def refresh_all(self):
        self.cast({"op": "refreshing", "on": True})
        try:
            self.refresh()
        except ValueError:
            pass
        finally:
            self.cast({"op": "refreshing", "on": False})

    def set_locked(self, locked):
        super().set_locked(locked)
        self.cast({"op": "lock", "locked": self.locked})

    @staticmethod
    def valid_cell(cell):
        return (isinstance(cell, list) and len(cell) == 4 and all(isinstance(v, int) for v in cell)
                and cell[0] >= 0 and cell[1] >= 0 and cell[2] > 0 and cell[3] > 0)

    def set_cell(self, wid, cell):
        """A panel moved or resized in a browser (wid 0: the controller). Locked: moves only."""
        if not self.valid_cell(cell):
            return
        with self.lock:
            st = self.controller if wid == 0 else getattr(self.widgets.get(wid), "state", None)
            if st is None:
                return
            if self.locked and st.get("cell") and st["cell"][2:] != cell[2:]:
                cell = cell[:2] + st["cell"][2:]
            st["cell"] = cell
        self.cast({"op": "geom", "id": wid, "cell": cell})
        self.save()

    def to_front(self, wid):
        with self.lock:
            st = self.controller if wid == 0 else getattr(self.widgets.get(wid), "state", None)
            if st is None or st.get("z") == self.z:
                return
            self.z += 1
            st["z"] = self.z
        self.cast({"op": "front", "id": wid, "z": self.z})
        self.save()

    # ---- layout ----
    def save(self):
        with self.lock:
            if self.quitting:
                return
            data = {"controller": self.controller, "locked": self.locked,
                    "widgets": [{"kind": w.kind, "state": w.state} for w in self.widgets.values()]}
            DATA_DIR.mkdir(exist_ok=True)
            tmp = LAYOUT_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=1))
            tmp.replace(LAYOUT_FILE)

    def restore(self):
        try:
            data = json.loads(LAYOUT_FILE.read_text())
        except (OSError, ValueError):
            data = {}
        c = data.get("controller") or {}
        self.controller = {"cell": c["cell"] if self.valid_cell(c.get("cell")) else [0, 0, *CONTROLLER["cells"]],
                           "z": int(c.get("z") or 0)}
        self.locked = bool(data.get("locked", False))
        ws = [w for w in data.get("widgets", []) if w.get("kind") in panels.kinds()]
        self.z = max([self.controller["z"]] + [int(w.get("state", {}).get("z") or 0) for w in ws])
        for w in ws:
            self.open(w["kind"], restored=True, **w.get("state", {}))

    # ---- its loop ----
    def check_static(self):
        """The page's files changed under the running server (copied over it, no restart): every open page loads itself again, so the page is never an older one than the server serves. Looked at every second; told once two looks in a row are the same (a copy still going on isn't half a page)."""
        try:
            mark = static_mark()
        except OSError:  # (a file going away mid-copy: the next look)
            return
        seen = getattr(self, "static_seen", None)
        if seen is None:
            self.static_seen = self.static_new = mark
        elif mark != seen:
            if mark == self.static_new:
                self.static_seen = mark
                self.cast({"op": "reload"})
            self.static_new = mark

    def run(self):
        """Until quit: closed panels dropped, the board and a beat to the browsers."""
        n = 0
        while not self.stop.wait(BEAT):
            while not self.ui.empty():
                op, _ = self.ui.get()
                if op == "quit":
                    return
            self.reap()
            n += 1
            self.beat_n += 1
            self.beats[self.beat_n] = time.time()
            self.beats.pop(self.beat_n - 40, None)
            self.cast({"op": "beat", "n": self.beat_n})
            if n % round(PACE / BEAT) == 0:
                self.check_static()
                lines = self.board_lines()
                if lines != self.board:
                    self.board = lines
                    self.cast({"op": "board", "lines": lines})

    # ---- the page and its socket ----
    def process_request(self, conn, req):
        path = urllib.parse.urlsplit(req.path).path
        if path == "/ws":
            origin, host = req.headers.get("Origin"), req.headers.get("Host")
            if not origin or urllib.parse.urlsplit(origin).netloc != host:
                return conn.respond(403, "forbidden\n")
            return None
        rel = "index.html" if path == "/" else path.lstrip("/")
        icon = ICONS.get(rel)  # the app's icons (assets/): the only files served from outside static/
        f = ASSETS_DIR / icon if icon else (STATIC / rel).resolve()
        if not icon and STATIC not in f.parents or not f.is_file():
            return conn.respond(404, "not found\n")
        body = f.read_bytes()
        kind = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
        return Response(200, "OK", Headers([("Content-Type", f"{kind}; charset=utf-8" if kind.startswith("text/") or kind.endswith("javascript") else kind),
                                            ("Content-Length", str(len(body))), ("Cache-Control", "max-age=86400" if icon else "no-cache"),  # (the icons: not on every reload)
                                            ("X-Content-Type-Options", "nosniff"), ("Connection", "close")]), body)

    def socket(self, ws):
        try:
            first = json.loads(ws.recv(timeout=10))
            if first.get("op") != "login" or not hmac.compare_digest(str(first.get("token", "")), token()):
                time.sleep(1)
                ws.send(json.dumps({"op": "denied"}))
                return
        except (TimeoutError, ValueError, AttributeError, ConnectionClosed, OSError):
            return
        b = Browser(ws)
        with self.block:  # (nothing cast between its init and its joining)
            b.send(self.init())
            self.browsers.add(b)
        try:
            for raw in ws:
                try:
                    m = json.loads(raw)
                    isinstance(m, dict) and self.browser_event(b, m)
                except ValueError:
                    continue
        except (ConnectionClosed, OSError):
            pass
        finally:
            with self.block:
                self.browsers.discard(b)
            b.close()


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python3 -m kurumi_trade.web")
    ap.add_argument("--host", default="127.0.0.1", help="the address to listen on (a VPN interface's; default: this machine only)")
    ap.add_argument("--port", type=int, default=8787)
    a = ap.parse_args(argv)
    try:  # one server: a second launch finds the first
        if ipc.call("ping", timeout=1).get("ok"):
            sys.exit("kurumi trade's web server is already running")
    except OSError:
        pass
    RUN_DIR.mkdir(mode=0o700, exist_ok=True)
    if RUN_DIR.stat().st_uid != os.getuid():
        sys.exit(f"{RUN_DIR} belongs to another user")
    clean_stale_sessions()
    CONTROL_SOCK.unlink(missing_ok=True)
    if OLD_LAYOUT.exists():
        OLD_LAYOUT.replace(LAYOUT_FILE)
    sdir = RUN_DIR / f"session-{os.getpid()}"
    sdir.mkdir()
    token()
    hub = Hub()
    hub.dir = sdir
    hub.prefetch = True
    control = ipc.serve(CONTROL_SOCK, hub.handle)
    hub.account.start()
    hub.conds.start()
    threading.Thread(target=hub.watch_sleep, daemon=True).start()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: hub.stop.set())
    server = serve(hub.socket, a.host, a.port, process_request=hub.process_request, max_size=1 << 20)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"kurumi trade: http://{a.host}:{a.port}/  (login token: {TOKEN_FILE})", flush=True)
    try:
        hub.restore()
        hub.run()
    finally:
        hub.shutdown()
        server.shutdown()
        control.close()
        CONTROL_SOCK.unlink(missing_ok=True)
        shutil.rmtree(sdir, ignore_errors=True)


if __name__ == "__main__":
    main()
