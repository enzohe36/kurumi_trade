"""An offline web server for tests: a Hub that never reaches tastytrade (no account stream, no layout or token of the user's), served on a free port; and a headless browser page logged in to it (needs playwright; tests skip without it)."""
import socket
import threading
from contextlib import contextmanager

from websockets.sync.server import serve

from kurumi_trade.web import server


def order(oid=1, **kw):
    return {"order_id": oid, "symbol": "F", "side": "buy", "quantity": "1", "filled": "0", "type": "Limit", "tif": "Day",
            "price": "11.90", "stop": None, "status": "Live", "fill_price": None, "cancellable": True,
            "itype": "Equity", **kw}


@contextmanager
def running(tmp_path, monkeypatch):
    """(hub, url): a served Hub; its beat loop runs, its account doesn't. Its quotes come from hub.quotes ({symbol: market-data fields}), read every second as the real ones."""
    monkeypatch.setattr(server, "LAYOUT_FILE", tmp_path / "web_layout.json")
    monkeypatch.setattr(server, "DATA_DIR", tmp_path)
    monkeypatch.setattr(server, "TOKEN_FILE", tmp_path / "web_token.txt")
    monkeypatch.setattr(server, "KEY_DIR", tmp_path)
    hub = server.Hub()
    hub.quotes = {}
    real_cell_for = hub.cell_for

    def beside(cells, wid=None):
        """New panels side by side (the server opens each at the top left, over the others: a test couldn't click what is under it). hub.real_cell_for: the server's own."""
        taken = [w.state["cell"] for i, w in hub.widgets.items() if i != wid and w.state.get("cell")] + [hub.controller["cell"]]
        cw, ch = cells
        for y in range(60):
            for x in range(31 - cw):
                if all(x + cw <= tx or tx + tw <= x or y + ch <= ty or ty + th <= y for tx, ty, tw, th in taken):
                    return [x, y, cw, ch]
        return [0, 0, cw, ch]

    hub.cell_for, hub.real_cell_for = beside, real_cell_for
    hub.books.rest.fetch = lambda pairs: [{"symbol": s, **hub.quotes[s]} for _, s in pairs if s in hub.quotes]
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = serve(hub.socket, "127.0.0.1", port, process_request=hub.process_request)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    hub.restore()
    threading.Thread(target=hub.run, daemon=True).start()
    try:
        yield hub, f"http://127.0.0.1:{port}/"
    finally:
        with hub.lock:  # (a save under way ends first: it holds the lock, and would read the real path once the test's are undone)
            hub.quitting = True  # nothing is saved any more
        hub.stop.set()
        for p in list(hub.panels.values()):
            p.post({"op": "close"})
        srv.shutdown()


@contextmanager
def browser_page(url, size=(1470, 800)):
    """A headless page on url, logged in. Nothing of it is on the user's screen."""
    import pytest
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as p:
        try:
            b = p.chromium.launch(headless=True)
        except Exception as e:
            pytest.skip(f"no headless browser: {e}")
        page = b.new_page(viewport={"width": size[0], "height": size[1]})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: m.type == "error" and errors.append(m.text))
        page.add_init_script(f"localStorage.setItem('kt_token', {server.token()!r})")
        page.goto(url)
        page.wait_for_selector(".panel")
        page.errors = errors
        try:
            yield page
        finally:
            b.close()


class FakeHub:
    """What a panel needs of the hub, recording: handled (the panel's messages to the session), cast (what went to the browsers)."""

    def __init__(self):
        self.handled, self.casts, self.locked, self.widgets = [], [], False, {}

    def handle(self, conn, msg):
        self.handled.append(msg)

    def cast(self, msg):
        self.casts.append(msg)

    def panel_ended(self, p):
        pass

    def sent(self, op):
        return [m for m in self.handled if m and m.get("op") == op]

    def emitted(self, name):
        return [m for m in self.casts if m.get("op") == "emit" and m.get("name") == name]


def panel(kind, state=None, wid=1):
    """(panel, hub): a panel of kind set up on this thread, not running: drive it with p.dispatch(msg), run what it scheduled with p.dispatch(fn) or settle(p)."""
    from kurumi_trade import panels
    hub = FakeHub()
    p = panels.load(kind)(hub, wid, state or {})
    p.put("group", p.group)
    p.setup()
    return p, hub


def settle(p, rounds=5):
    """Run what the panel's threads handed back to it (call / work results)."""
    import queue
    import time
    for _ in range(rounds):
        time.sleep(0.02)
        while True:
            try:
                p.dispatch(p.inbox.get_nowait())
            except queue.Empty:
                break
