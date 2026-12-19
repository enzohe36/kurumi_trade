"""The web server (web/server.py): the hub's panels, layout, lock, the page's socket (login, origin), and what a page that is behind may do."""
import json
import time

import pytest
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

from kurumi_trade.web import server
from webhelp import order, running


def wait(cond, s=2.0):
    end = time.time() + s
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


class Page:
    """A page's socket, logged in: .msgs as they come; get(op) waits for one."""

    def __init__(self, url, token=None, origin=None):
        ws_url = url.replace("http", "ws") + "ws"
        self.ws = connect(ws_url, origin=origin or url.rstrip("/"))
        self.ws.send(json.dumps({"op": "login", "token": server.token() if token is None else token}))
        self.msgs = []

    def get(self, op, s=2.0, **match):
        end = time.time() + s
        while time.time() < end:
            for m in self.msgs:
                if m.get("op") == op and all(m.get(k) == v for k, v in match.items()):
                    self.msgs.remove(m)
                    return m
            try:
                self.msgs.append(json.loads(self.ws.recv(timeout=0.2)))
            except TimeoutError:
                pass
            except ConnectionClosed:
                break
        raise AssertionError(f"no {op} {match} in {[m.get('op') for m in self.msgs]}")

    def send(self, **m):
        self.ws.send(json.dumps(m))


def test_a_page_gets_the_panels_and_what_changes(tmp_path, monkeypatch):
    with running(tmp_path, monkeypatch) as (hub, url):
        wid = hub.open("orders")
        assert wait(lambda: "table" in hub.panels[wid].parts)
        page = Page(url)
        init = page.get("init")
        assert init["grid"] == [49, 30] and "orders" in init["kinds"] and init["locked"] is False
        p = next(p for p in init["panels"] if p["id"] == wid)
        assert p["kind"] == "orders" and p["parts"]["table"]["empty"] == "no orders" and p["parts"]["title"] == "orders"
        assert p["state"]["cell"][2:] == [5, 14] and init["controller"]["cell"] == [0, 0, 5, 14]
        assert p["state"]["cell"][:2] == [5, 0]  # placed beside the controller, overlapping nothing
        hub.push_orders([order(7)])
        part = page.get("part", id=wid, name="table")
        assert part["value"]["rows"][0]["k"] == 7
        assert not hub.late(init["beat"])  # (what it just got is new: a click before the first beat isn't late)
        assert page.get("beat")["n"] > 0
        page.send(op="open", kind="orders")
        new = page.get("panel")
        assert new["kind"] == "orders" and new["state"]["cell"][:2] == [10, 0]
        page.send(op="close", id=new["id"])
        assert page.get("gone")["id"] == new["id"]
        assert wait(lambda: new["id"] not in hub.widgets)  # (reaped: out of the layout)


def test_geometry_front_and_the_layout_file(tmp_path, monkeypatch):
    with running(tmp_path, monkeypatch) as (hub, url):
        wid, other = hub.open("orders"), hub.open("orders")
        a, b = Page(url), Page(url)
        a.get("init"), b.get("init")
        a.send(op="geom", id=wid, cell=[7, 3, 6, 10])
        assert b.get("geom", id=wid)["cell"] == [7, 3, 6, 10]  # every page shows the same layout
        a.send(op="geom", id=wid, cell=[7, 3, 6])              # junk: ignored
        a.send(op="geom", id=0, cell=[1, 1, 5, 15])
        assert b.get("geom", id=0)["cell"] == [1, 1, 5, 15]
        a.send(op="front", id=wid)
        assert b.get("front", id=wid)["z"] == hub.widgets[wid].state["z"]
        assert hub.widgets[wid].state["z"] > hub.widgets[other].state["z"]
        a.send(op="close", id=other)
        assert b.get("gone")["id"] == other and wait(lambda: other not in hub.widgets)
        saved = json.loads((tmp_path / "web_layout.json").read_text())
        assert saved["controller"]["cell"] == [1, 1, 5, 15] and saved["widgets"][0]["state"]["cell"] == [7, 3, 6, 10]
    with running(tmp_path, monkeypatch) as (hub, url):  # the next start: the same panels, where they were
        w = next(iter(hub.widgets.values()))
        assert w.kind == "orders" and w.state["cell"] == [7, 3, 6, 10] and hub.controller["cell"] == [1, 1, 5, 15]


def test_locked_nothing_opens_closes_or_resizes(tmp_path, monkeypatch):
    with running(tmp_path, monkeypatch) as (hub, url):
        wid = hub.open("orders")
        hub.set_cell(wid, [5, 0, 5, 15])
        page = Page(url)
        page.get("init")
        page.send(op="lock", locked=True)
        assert page.get("lock")["locked"] is True
        page.send(op="open", kind="orders")
        assert page.get("refused")["what"] == "open"
        page.send(op="close", id=wid)
        page.send(op="geom", id=wid, cell=[8, 2, 9, 9])  # a move with a resize: only the move
        assert page.get("geom", id=wid)["cell"] == [8, 2, 5, 15]
        page.send(op="ev", id=wid, ev="group", group=2, seen=0)
        time.sleep(0.2)
        assert wid in hub.panels and hub.panels[wid].group is None  # groups can't change either
        page.send(op="lock", locked=False)
        page.get("lock")
        page.send(op="ev", id=wid, ev="group", group=2, seen=0)
        assert page.get("part", id=wid, name="group")["value"] == 2
        assert hub.widgets[wid].state["group"] == 2


def test_a_wrong_token_or_another_sites_page_gets_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(server.time, "sleep", lambda s: None)
    with running(tmp_path, monkeypatch) as (hub, url):
        bad = Page(url, token="nope")
        assert bad.get("denied")
        with pytest.raises(AssertionError):
            bad.get("init", s=0.3)
        with pytest.raises(Exception):  # the handshake itself is refused: 403
            Page(url, origin="http://evil.example")
        with pytest.raises(Exception):
            connect(url.replace("http", "ws") + "ws")  # no Origin at all
        assert not hub.browsers


def test_static_files_only(tmp_path, monkeypatch):
    import http.client
    with running(tmp_path, monkeypatch) as (hub, url):
        def get(path):
            c = http.client.HTTPConnection(url.split("//")[1].rstrip("/"), timeout=5)
            c.request("GET", path)
            r = c.getresponse()
            return r.status, r.read()
        assert get("/")[0] == 200 and b"kurumi trade" in get("/")[1]
        assert get("/ui.js")[0] == 200 and b"export" in get("/ui.js")[1]
        assert get("/icon.png")[0] == 200 and get("/icon.png")[1][:8] == b"\x89PNG\r\n\x1a\n" and b'href="icon.png"' in get("/")[1]
        assert get("/favicon.png")[1][:8] == b"\x89PNG\r\n\x1a\n" and get("/favicon.ico")[1] == get("/favicon.png")[1] and b'href="favicon.png"' in get("/")[1]  # the app's icon, the tab's
        for path in ("/../server.py", "/%2e%2e/server.py", "/nope.js", "/panels/", "//etc/passwd"):
            assert get(path)[0] == 404, path


def test_what_a_page_that_is_behind_sends_is_marked_late(tmp_path, monkeypatch):
    with running(tmp_path, monkeypatch) as (hub, url):
        wid = hub.open("orders")
        assert wait(lambda: wid in hub.panels and "table" in hub.panels[wid].parts)
        hub.push_orders([order(1)])
        cancels = []
        monkeypatch.setattr(hub, "cancel", lambda oid: cancels.append(oid) or {"ok": True, "order": {}})
        page = Page(url)
        page.get("init")
        n = page.get("beat")["n"]
        page.send(op="ev", id=wid, ev="x", k=1, seen=n - 100)   # a beat long gone
        assert "behind" in page.get("emit", id=wid, name="note")["text"] and not cancels
        hub.beats[n] = time.time() - server.LATE - 0.5        # that beat is old by now
        page.send(op="ev", id=wid, ev="x", k=1, seen=n)
        assert "behind" in page.get("emit", id=wid, name="note")["text"] and not cancels
        page.send(op="ev", id=wid, ev="x", k=1, seen=page.get("beat")["n"])
        assert wait(lambda: cancels == [1])


def test_a_drop_gives_the_panel_the_symbol(tmp_path, monkeypatch):
    with running(tmp_path, monkeypatch) as (hub, url):
        a = hub.open("orders")
        assert wait(lambda: a in hub.panels)
        sets = []
        monkeypatch.setattr(hub, "drop", lambda symbol, pid: sets.append((symbol, pid)) or [])
        page = Page(url)
        page.get("init")
        page.send(op="drop", symbol="AAPL", to=a)
        assert wait(lambda: sets == [("AAPL", a)])


def test_the_board_lines_carry_their_time_and_a_dismiss_key(tmp_path, monkeypatch):
    with running(tmp_path, monkeypatch) as (hub, url):
        hub.unsure["unsure1"] = "sent, outcome unknown: buy 1 F: check orders"
        lines = hub.board_lines()
        mine = next(line for line in lines if line.get("key") == "unsure1")
        assert mine["text"].startswith("sent, outcome unknown") and abs(mine["t"] - time.time()) < 5
        page = Page(url)
        assert any(line.get("key") == "unsure1" for line in page.get("init")["board"])
        page.send(op="dismiss", key="unsure1")
        assert wait(lambda: "unsure1" in hub.dismissed)


def test_a_new_panel_opens_at_the_top_left_in_front(tmp_path, monkeypatch):
    with running(tmp_path, monkeypatch) as (hub, url):
        hub.cell_for = hub.real_cell_for
        a = hub.open("orders", front=True)
        b = hub.open("portfolio", front=True)
        assert hub.widgets[a].state["cell"] == [0, 0, 5, 14] and hub.widgets[b].state["cell"] == [0, 0, 6, 14]  # over the controller, and each other
        assert hub.widgets[b].state["z"] > hub.widgets[a].state["z"] > hub.controller["z"]


def test_the_server_overrides_only_what_it_means_to():
    """Hub is the session: a method of its own with a session method's name replaces it for the session's code too (its `place`, where a panel goes, once stood in for the session's `place`, which sends an order: no order from the page went out)."""
    from kurumi_trade.session import Session
    same = sorted(n for n in vars(server.Hub) if not n.startswith("__") and hasattr(Session, n))
    assert same == ["save", "set_locked"]


def test_an_order_through_the_server_is_sent(tmp_path, monkeypatch, lookups):
    from decimal import Decimal
    from kurumi_trade import orders
    placed = []
    monkeypatch.setattr(orders, "place", lambda body: placed.append(body) or {"order": {"id": 1, "status": "Routed", "legs": []}})
    monkeypatch.setattr(orders, "position", lambda inst: (Decimal(0), None))
    with running(tmp_path, monkeypatch) as (hub, url):
        r = hub.handle(None, {"op": "order", "symbol": "F", "side": "buy", "quantity": 1, "type": "Limit", "price": "1.00", "tif": "Day"})
        assert r["ok"] and r["order"]["id"] == 1 and len(placed) == 1


def test_a_conditional_order_through_the_server_is_held_kept_and_shown(tmp_path, monkeypatch, lookups):
    import json
    from decimal import Decimal
    from kurumi_trade import orders
    placed = []
    monkeypatch.setattr(orders, "place", lambda body: placed.append(body))
    monkeypatch.setattr(orders, "position", lambda inst: (Decimal(0), None))
    monkeypatch.setattr(orders, "last_price", lambda sym, kind: Decimal("310"))
    monkeypatch.setattr(orders, "load_hours", lambda: None)
    with running(tmp_path, monkeypatch) as (hub, url):
        msg = {"op": "order", "symbol": "F", "side": "buy", "quantity": 1, "type": "Market", "tif": "GTC",
               "if_symbol": "AAPL", "if_cmp": "lte", "if_price": "300"}
        r = hub.handle(None, msg)
        assert not r["ok"] and "aren't watched" in r["error"]  # (a server whose main didn't start the watch takes none)
        hub.conds.started = True
        hub.feed.store.answer([], time.time())
        r = hub.handle(None, msg)
        assert r["ok"] and r["conditional"][0]["order_id"] == "if-1" and not placed
        kept = json.loads((tmp_path / "conditions.json").read_text())  # in the server's data folder: there after a restart
        assert [(x["id"], x["status"], x["life"]) for x in kept["items"]] == [("if-1", "waiting", "gtc")]
        assert [o["order_id"] for o in hub.feed.list()] == ["if-1"]
        hub.conds.note("if-9 sell 1 F mkt if F ≤ 10: rejected: no")  # its notes are board lines with an x
        line, = [x for x in hub.board_lines() if "if-9" in x["text"]]
        hub.browser_event(None, {"op": "dismiss", "key": line["key"]})
        assert not [x for x in hub.board_lines() if "if-9" in x["text"]]
        assert hub.handle(None, {"op": "cancel", "order_id": "if-1"}) == {"ok": True} and hub.feed.list()[0]["status"] == "Cancelled"
