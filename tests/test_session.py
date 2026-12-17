import json
import shutil
import tempfile
from pathlib import Path

from kurumi_trade import ipc, session


class FakeProc:
    pids = iter(range(101, 10_000))

    def __init__(self):
        self.code, self.pid = None, next(FakeProc.pids)

    def poll(self):
        return self.code


class FakeConn:
    def __init__(self):
        self.sent = []

    def send(self, m):
        self.sent.append(m)


def make(tmp_path, monkeypatch):
    monkeypatch.setattr(session, "LAYOUT_FILE", tmp_path / "layout.json")
    monkeypatch.setattr(session, "DATA_DIR", tmp_path)
    spawned = []
    s = session.Session(lambda module, args: spawned.append((module, args)) or FakeProc())
    return s, spawned


def connect(s, wid):
    c = FakeConn()
    s.handle(c, {"op": "hello", "id": wid})
    return c


def test_open_spawns_widget_process(tmp_path, monkeypatch):
    s, spawned = make(tmp_path, monkeypatch)
    wid = s.handle(None, {"op": "open", "kind": "chart", "symbol": "AAPL"})["id"]
    module, args = spawned[0]
    assert module == "kurumi_trade.widgets.chart"
    assert json.loads(args[args.index("--state") + 1])["symbol"] == "AAPL"
    assert s.handle(None, {"op": "open", "kind": "nope"})["ok"] is False
    assert s.handle(None, {"op": "set", "id": wid, "symbol": "X"})["ok"] is False  # not connected yet


def test_group_sync(tmp_path, monkeypatch):
    s, _ = make(tmp_path, monkeypatch)
    a, b, c = (s.open("chart", group=1), s.open("chart", group=1), s.open("chart"))
    ca, cb, cc = connect(s, a), connect(s, b), connect(s, c)
    s.on_state(a, {"symbol": "SPY", "group": 1})
    s.on_state(b, {"symbol": "SPY", "group": 1})
    s.on_state(c, {"symbol": "QQQ", "group": None})
    ca.sent.clear(), cb.sent.clear()
    s.on_state(a, {"symbol": "AAPL"})                      # user picks AAPL in a
    assert cb.sent == [{"op": "set", "symbol": "AAPL"}] and cc.sent == []
    s.on_state(b, {"symbol": "AAPL"})                      # b's echo doesn't bounce back
    assert ca.sent == []
    s.on_state(c, {"group": 1})                            # c joins: adopts the group's symbol
    assert cc.sent == [{"op": "set", "symbol": "AAPL"}] and ca.sent == []


def test_layout_saved_and_closed_widgets_dropped(tmp_path, monkeypatch):
    s, spawned = make(tmp_path, monkeypatch)
    a, b = s.open("chart", symbol="SPY"), s.open("chart", symbol="QQQ")
    connect(s, a)
    s.on_state(a, {"geometry": "800x500+10+20"})
    s.widgets[b].proc.code = 0                             # b's window was closed
    s.reap()
    saved = json.loads((tmp_path / "layout.json").read_text())["widgets"]
    assert [w["state"]["symbol"] for w in saved] == ["SPY"]
    assert saved[0]["state"]["geometry"] == "800x500+10+20"
    s2, spawned2 = make(tmp_path, monkeypatch)
    s2.restore()
    assert len(spawned2) == 1 and '"SPY"' in spawned2[0][1][-1]


def test_ipc_roundtrip():
    path = Path(tempfile.mkdtemp(prefix="tt")) / "s.sock"  # short path: Unix sockets max ~104 chars
    srv = ipc.serve(path, lambda conn, m: m and {"ok": True, "echo": m["x"]})
    try:
        assert ipc.call("anything", path=path, x=5) == {"ok": True, "echo": 5}
    finally:
        srv.close()
        shutil.rmtree(path.parent)


def test_raise_all_reaches_every_other_window(tmp_path, monkeypatch):
    s, _ = make(tmp_path, monkeypatch)
    monkeypatch.setattr(session.ui, "window_stack", lambda: None)  # order unknown: all at once
    a, b, c = s.open("chart"), s.open("chart"), s.open("chart")
    ca, cb, cc = connect(s, a), connect(s, b), connect(s, c)
    assert s.handle(ca, {"op": "raise_all", "id": a, "below": 77}) is None
    assert ca.sent == [] and cb.sent == cc.sent == [{"op": "raise", "below": 77}]
    assert s.ui_raise.get_nowait() == (77, None)       # the adder window too
    s.raise_all(None, 5)                               # adder activated: all widgets, not the adder
    assert ca.sent == [{"op": "raise", "below": 5}] and s.ui_raise.empty()


def test_raise_all_keeps_the_windows_order(tmp_path, monkeypatch):
    import os
    import time
    s, _ = make(tmp_path, monkeypatch)
    a, b, c = s.open("chart"), s.open("chart"), s.open("chart")
    pa, pb, pc, me = s.widgets[a].proc.pid, s.widgets[b].proc.pid, s.widgets[c].proc.pid, os.getpid()
    conns = {}

    class AckConn(FakeConn):  # a widget: in place at once, then "raised"
        def send(self, m):
            super().send(m)
            if m.get("ack"):
                s.handle(self, {"op": "raised", "id": next(i for i, x in conns.items() if x is self)})
    for i in (a, b, c):
        conns[i] = AckConn()
        s.handle(conns[i], {"op": "hello", "id": i})
    # a clicked, the others already right below it: nothing moves
    stack = [(pa, 77), (pb, 2), (pc, 3), (me, 4), (999, 9)]
    monkeypatch.setattr(session.ui, "window_stack", lambda: stack)
    s.raise_all(a, 77)
    time.sleep(0.05)
    assert conns[b].sent == conns[c].sent == [] and s.ui_raise.empty()
    # another app's window between them: each below the one before it, in their order (c, b, adder)
    stack[:] = [(pa, 77), (999, 9), (pc, 3), (pb, 2), (me, 4)]
    s.raise_all(a, 77)
    for _ in range(100):
        if not s.ui_raise.empty():
            break
        time.sleep(0.01)
    assert conns[c].sent == [{"op": "raise", "below": 77, "ack": True}]
    assert conns[b].sent == [{"op": "raise", "below": 3, "ack": True}]
    below, done = s.ui_raise.get_nowait()
    assert below == 2 and conns[a].sent == []
    done.set()


def test_raise_all_rechecks_and_repeats(tmp_path, monkeypatch):
    import os
    import time
    s, _ = make(tmp_path, monkeypatch)
    monkeypatch.setattr(session, "RAISE_SETTLE", 0.01)
    monkeypatch.setattr(session, "RAISE_WAIT", 0.01)
    a, b = s.open("chart"), s.open("chart")
    pa, pb, me = s.widgets[a].proc.pid, s.widgets[b].proc.pid, os.getpid()
    ca, cb = connect(s, a), connect(s, b)        # never ack: each step times out
    # the clicked window not in front yet (a dock click read too early): the others still move
    stacks = [[(999, 9), (me, 4), (pa, 1), (pb, 2)],     # first read: adder behind another app
              [(me, 4), (999, 9), (pa, 1), (pb, 2)],     # after round 1: still not right
              [(me, 4), (pa, 1), (pb, 2), (999, 9)]]     # after round 2: in place
    monkeypatch.setattr(session.ui, "window_stack", lambda: stacks[0] if len(stacks) == 1 else stacks.pop(0))
    s.raise_all(None, 4)
    for _ in range(200):
        if len(cb.sent) == 2:
            break
        time.sleep(0.01)
    time.sleep(0.05)
    assert ca.sent == [{"op": "raise", "below": 4, "ack": True}] * 2
    assert cb.sent == [{"op": "raise", "below": 1, "ack": True}] * 2   # two rounds, then in place


def test_layout_lock(tmp_path, monkeypatch):
    s, spawned = make(tmp_path, monkeypatch)
    wid = s.open("chart")
    c = connect(s, wid)
    assert s.handle(None, {"op": "lock", "locked": True}) == {"ok": True, "locked": True}
    assert c.sent[-1] == {"op": "lock", "locked": True}
    assert not s.handle(None, {"op": "open", "kind": "chart"})["ok"]
    assert not s.handle(None, {"op": "close", "id": wid})["ok"] and len(spawned) == 1
    assert connect(s, wid).sent[-1] == {"op": "lock", "locked": True}  # a widget (re)connecting
    s2, _ = make(tmp_path, monkeypatch)
    s2.restore()
    assert s2.locked  # kept in the layout
    s.handle(None, {"op": "lock", "locked": False})
    assert s.handle(None, {"op": "close", "id": wid})["ok"]


def test_trade_symbol_reaches_ungrouped_trade_windows(tmp_path, monkeypatch):
    s, _ = make(tmp_path, monkeypatch)
    free, grouped, chart = s.open("trade"), s.open("trade", group=1), s.open("chart")
    conns = {i: connect(s, i) for i in (free, grouped, chart)}
    for c in conns.values():
        c.sent.clear()
    assert s.handle(None, {"op": "trade_symbol", "symbol": "/MESZ26:XCME"}) == {"ok": True, "trade": [free]}
    assert conns[free].sent == [{"op": "set", "symbol": "/MESZ26:XCME", "reset": True}]
    assert conns[grouped].sent == [] and conns[chart].sent == []


def test_lock_keeps_groups(tmp_path, monkeypatch):
    s, _ = make(tmp_path, monkeypatch)
    wid = s.open("chart")
    connect(s, wid)
    s.handle(None, {"op": "lock", "locked": True})
    assert not s.handle(None, {"op": "set", "id": wid, "group": 2})["ok"]
    assert s.handle(None, {"op": "set", "id": wid, "symbol": "QQQ"})["ok"]


def test_trade_symbol_opens_a_trade_window_when_none(tmp_path, monkeypatch):
    s, spawned = make(tmp_path, monkeypatch)
    s.open("trade", group=1)  # grouped: not a target
    r = s.handle(None, {"op": "trade_symbol", "symbol": "F", "open": True})
    assert r["ok"] and len(spawned) == 2 and s.widgets[r["trade"][0]].state["symbol"] == "F"
    assert s.handle(None, {"op": "trade_symbol", "symbol": "SPY", "open": True})["trade"] == []  # still starting
    assert len(spawned) == 2                                                                   # no second one
    s2, spawned2 = make(tmp_path, monkeypatch)
    s2.handle(None, {"op": "lock", "locked": True})
    assert not s2.handle(None, {"op": "trade_symbol", "symbol": "F", "open": True})["ok"] and not spawned2
    assert s2.handle(None, {"op": "trade_symbol", "symbol": "F"}) == {"ok": True, "trade": []}  # chart button


def test_problems_board_lines(tmp_path, monkeypatch):
    s, _ = make(tmp_path, monkeypatch)
    a = s.open("chart", symbol="SPY")
    s.open("trade", symbol="F")
    connect(s, a)
    t0 = s.widgets[a].started
    s.handle(None, {"op": "alive", "id": a})
    s.handle(None, {"op": "health", "id": a, "problems": {"feed": "feed: reconnecting (OSError)"}})
    assert [line[9:] for line in s.problems(t0 + 1)] == ["chart #1 SPY: feed: reconnecting (OSError)"]
    lines = [line[9:] for line in s.problems(t0 + 16)]    # trade: no hello for 15 s
    assert "trade #2 F: not started" in lines
    assert "chart #1 SPY: not responding" in [line[9:] for line in s.problems(t0 + 60)]
    s.handle(None, {"op": "alive", "id": a})
    s.handle(None, {"op": "health", "id": a, "problems": {}})   # fixed: gone at once
    import time as _t
    assert not any("chart #1" in line for line in s.problems(_t.time()))


def test_order_feed_error_on_board(tmp_path, monkeypatch):
    s, _ = make(tmp_path, monkeypatch)
    wid = s.open("orders")
    s.handle(FakeConn(), {"op": "hello", "id": wid, "want": ["orders"]})
    s.feed.fetch = lambda: (_ for _ in ()).throw(OSError("network down"))
    import time as _t
    now = _t.time()
    s.handle(None, {"op": "alive", "id": wid})
    s.account.jobs["orders"].step()
    assert not any("orders:" in line for line in s.problems(now))  # (one failed read: not late yet)
    s.account.jobs["orders"].first -= 3
    assert any("orders: OSError: network down" in line for line in s.problems(now))


def test_trade_symbol_carries_the_form(tmp_path, monkeypatch):
    s, spawned = make(tmp_path, monkeypatch)
    form = {"quantity": "4"}
    r = s.handle(None, {"op": "trade_symbol", "symbol": "F", "open": True, "form": form})
    assert s.widgets[r["trade"][0]].state["form"] == form          # a new window starts filled in
    c = connect(s, r["trade"][0])
    c.sent.clear()
    s.handle(None, {"op": "trade_symbol", "symbol": "SPY", "open": True, "form": {"quantity": "2", "type": "Limit"}})
    assert c.sent == [{"op": "set", "symbol": "SPY", "reset": True, "form": {"quantity": "2", "type": "Limit"}}]


def test_rows_sync_only_their_group_orders_rows_go_to_ungrouped_trades(tmp_path, monkeypatch):
    s, spawned = make(tmp_path, monkeypatch)
    pf, pf1, orders_, chart1, trade1, chart_free, trade_free = (
        s.open("portfolio"), s.open("portfolio", group=1), s.open("orders"), s.open("chart", group=1),
        s.open("trade", group=1), s.open("chart"), s.open("trade"))
    conns = {i: connect(s, i) for i in (pf, pf1, orders_, chart1, trade1, chart_free, trade_free)}
    for c in conns.values():
        c.sent.clear()
    # an ungrouped portfolio row reaches nobody (ungrouped widgets don't give symbols)
    assert s.handle(None, {"op": "link_symbol", "id": pf, "symbol": "F"})["ids"] == []
    # a grouped one syncs its group only (trade window: default form), once each
    r = s.handle(None, {"op": "link_symbol", "id": pf1, "symbol": "F"})
    assert sorted(r["ids"]) == sorted([chart1, trade1]) and s.groups[1] == "F"
    assert conns[chart1].sent == [{"op": "set", "symbol": "F"}]
    assert conns[trade1].sent == [{"op": "set", "symbol": "F", "reset": True}]
    assert conns[chart_free].sent == conns[trade_free].sent == []
    for c in conns.values():
        c.sent.clear()
    # an orders row: the ungrouped trade windows, with that order
    form = {"quantity": 2, "type": "Limit", "tif": "Day", "price": "727.50", "stop": None}
    r = s.handle(None, {"op": "link_symbol", "id": orders_, "symbol": "SPY", "sync": False, "trade": True,
                        "form": form})
    assert r["ids"] == [trade_free]
    assert conns[trade_free].sent == [{"op": "set", "symbol": "SPY", "reset": True, "form": form}]
    assert conns[chart_free].sent == conns[trade1].sent == []
    assert len(spawned) == 7  # none opened


def test_a_grouped_orders_row_syncs_its_group_and_fills_the_ungrouped_trades(tmp_path, monkeypatch):
    s, _ = make(tmp_path, monkeypatch)
    orders_, chart1, trade1, trade_free = (s.open("orders", group=1), s.open("chart", group=1),
                                           s.open("trade", group=1), s.open("trade"))
    conns = {i: connect(s, i) for i in (orders_, chart1, trade1, trade_free)}
    for c in conns.values():
        c.sent.clear()
    form = {"quantity": 2, "type": "Limit", "tif": "Day", "price": "727.50", "stop": None}
    r = s.handle(None, {"op": "link_symbol", "id": orders_, "symbol": "SPY", "trade": True, "free": True,
                        "form": form})
    assert sorted(r["ids"]) == sorted([chart1, trade1, trade_free]) and s.groups[1] == "SPY"
    assert conns[chart1].sent == [{"op": "set", "symbol": "SPY"}]
    assert conns[trade1].sent == [{"op": "set", "symbol": "SPY", "reset": True}]  # the group's: default form
    assert conns[trade_free].sent == [{"op": "set", "symbol": "SPY", "reset": True, "form": form}]
    # a symbol picked elsewhere in the group never reaches the orders widget (its filter stays the user's)
    conns[orders_].sent.clear()
    s.handle(None, {"op": "link_symbol", "id": chart1, "symbol": "QQQ"})
    assert conns[orders_].sent == []


def test_chart_trade_button_group_then_ungrouped_then_nothing(tmp_path, monkeypatch):
    s, spawned = make(tmp_path, monkeypatch)
    ch1, ch2, trade1, free = s.open("chart", group=1), s.open("chart", group=2), s.open("trade", group=1), s.open("trade")
    conns = {i: connect(s, i) for i in (ch1, ch2, trade1, free)}
    s.on_state(ch2, {"geometry": "490x400+100+50"})
    trade = {"op": "link_symbol", "sync": False, "trade": True}
    # group 1 has a trade window: it (form reset); the ungrouped one isn't touched
    assert s.handle(None, {**trade, "id": ch1, "symbol": "F"})["ids"] == [trade1]
    assert not any(m.get("symbol") == "F" for m in conns[free].sent)
    # group 2 has none: every ungrouped trade window
    assert s.handle(None, {**trade, "id": ch2, "symbol": "F"})["ids"] == [free]
    assert conns[free].sent[-1] == {"op": "set", "symbol": "F", "reset": True}
    # no ungrouped one either: nothing opens, locked or not
    s.widgets.pop(free)
    n = len(spawned)
    assert s.handle(None, {**trade, "id": ch2, "symbol": "SPY"})["ids"] == [] and len(spawned) == n
    s.handle(None, {"op": "lock", "locked": True})
    assert s.handle(None, {**trade, "id": ch2, "symbol": "F"}) == {"ok": True, "ids": []}


def test_ungrouped_widgets_dont_sync(tmp_path, monkeypatch):
    s, _ = make(tmp_path, monkeypatch)
    a, b, g1, g1b = s.open("chart"), s.open("trade"), s.open("chart", group=1), s.open("trade", group=1)
    conns = {i: connect(s, i) for i in (a, b, g1, g1b)}
    for i in (a, b, g1, g1b):
        s.on_state(i, {"group": s.widgets[i].state.get("group"), "symbol": "SPY"})
    for c in conns.values():
        c.sent.clear()
    s.on_state(a, {"symbol": "QQQ"})  # typed in the ungrouped chart's box: nobody else
    assert conns[b].sent == conns[g1].sent == conns[g1b].sent == []
    s.on_state(g1, {"symbol": "IWM"})  # in group 1: its trade window
    assert conns[g1b].sent == [{"op": "set", "symbol": "IWM"}] and conns[b].sent == []


class ExitingProc(FakeProc):
    """A widget process that exits when its connection gets {"op": "close"}."""

    def terminate(self):
        self.code = -15

    def wait(self, timeout=None):
        return self.code


def test_refresh_restarts_widgets_in_place(tmp_path, monkeypatch):
    monkeypatch.setattr(session, "LAYOUT_FILE", tmp_path / "layout.json")
    monkeypatch.setattr(session, "DATA_DIR", tmp_path)
    procs = []
    s = session.Session(lambda module, args: procs.append((module, args, ExitingProc())) or procs[-1][2])
    monkeypatch.setattr(session.orders, "clear_caches", lambda: cleared.append(1))
    monkeypatch.setattr(s.feed, "refresh", lambda: None)
    cleared = []
    s.dir = tmp_path / "session-1"
    (s.dir / "candles").mkdir(parents=True)
    (s.dir / "candles" / "SPY_1m.csv").write_text("x")
    a = s.open("chart", symbol="AAPL", group=1, geometry="490x278+0+0")
    b = s.open("trade", form={"quantity": "3"})
    s.handle(None, {"op": "lock", "locked": True})  # refresh works while locked

    class Closing(FakeConn):
        def __init__(self, proc):
            super().__init__()
            self.proc = proc

        def send(self, m):
            super().send(m)
            if m.get("op") == "close":
                self.proc.code = 0
    ca = Closing(s.widgets[a].proc)
    s.handle(ca, {"op": "hello", "id": a})
    s.widgets[b].proc.code = None  # b never connected: terminated after the wait
    r = s.handle(None, {"op": "refresh"})
    assert r["ok"] and r["ids"] == [a, b]
    assert {"op": "close"} in ca.sent
    assert list(s.dir.iterdir()) == [] and cleared == [1]        # temp data and caches gone
    assert sorted(s.widgets) == [a, b] and len(procs) == 4         # same ids, new processes
    module, args, _ = procs[2]
    st = json.loads(args[args.index("--state") + 1])
    assert args[args.index("--id") + 1] == str(a) and st["symbol"] == "AAPL" and st["geometry"] == "490x278+0+0"
    assert "form" not in json.loads(procs[3][1][procs[3][1].index("--state") + 1])  # one-off form not replayed
    assert s.widgets[a].conn is None and s.locked
    s.reap()
    assert sorted(s.widgets) == [a, b]                              # the new processes run


def test_watchlist_group_square_sends_symbol_to_that_group(tmp_path, monkeypatch):
    s, spawned = make(tmp_path, monkeypatch)
    wl = s.open("watchlist")
    a, t, other = s.open("chart", group=2), s.open("trade", group=2), s.open("chart", group=1)
    free = s.open("chart")
    cw, ca, ct, co, cf = (connect(s, i) for i in (wl, a, t, other, free))
    r = s.handle(cw, {"op": "link_symbol", "id": wl, "symbol": "QQQ", "group": 2})
    assert r["ok"] and sorted(r["ids"]) == [a, t]
    assert ca.sent[-1] == {"op": "set", "symbol": "QQQ"} and ct.sent[-1] == {"op": "set", "symbol": "QQQ", "reset": True}
    assert co.sent == [] and cf.sent == [] and s.groups[2] == "QQQ"
    assert "symbol" not in s.widgets[wl].state  # a watchlist shows no symbol of its own
    r = s.handle(cw, {"op": "link_symbol", "id": wl, "symbol": "IWM"})  # a row, ungrouped watchlist
    assert r["ids"] == [] and len(spawned) == 5  # ungrouped: nobody; none opened
    s.on_state(wl, {"group": 1})                                       # grouped: a row -> its group
    r = s.handle(cw, {"op": "link_symbol", "id": wl, "symbol": "DIA"})
    assert r["ids"] == [other] and s.groups[1] == "DIA"
    assert s.handle(cw, {"op": "link_symbol", "id": wl, "symbol": "X", "group": 7})["ok"] is False


def test_user_opened_widgets_come_to_the_front_restored_ones_dont(tmp_path, monkeypatch):
    s, spawned = make(tmp_path, monkeypatch)
    s.handle(None, {"op": "open", "kind": "chart", "symbol": "AAPL", "front": False})  # client: front anyway
    s.open("orders")                                                                      # restore path
    assert "--front" in spawned[0][1] and "--front" not in spawned[1][1]


def test_an_order_without_an_answer_is_an_error_until_its_outcome_is_known(tmp_path, monkeypatch):
    import threading
    import time
    import pytest
    from kurumi_trade import orders
    from kurumi_trade.api import ApiError
    s, _ = make(tmp_path, monkeypatch)
    monkeypatch.setattr(session, "LATE", 0.1)
    monkeypatch.setattr(orders, "LATE", 0.1)
    monkeypatch.setattr(orders, "PACE", 0.05)

    def fail(e):
        def send():
            raise e
        return send

    def until(cond):
        end = time.time() + 3
        while not cond() and time.time() < end:
            time.sleep(0.01)
        assert cond()

    def start(send, find):
        out = []

        def go():
            try:
                out.append(s.tracked(send, find, "buy 1 F"))
            except Exception as e:
                out.append(e)
        threading.Thread(target=go, daemon=True).start()
        return out
    with pytest.raises(ApiError):  # a rejection is an answer
        s.tracked(fail(ApiError(422, "rejected")), lambda: pytest.fail("looked for"), "buy 1 F")
    assert s.unsure == {}
    held = []
    out = start(fail(OSError("timed out")), lambda: held[0] if held else None)  # no answer
    until(lambda: s.problems())
    assert "sent, outcome unknown: buy 1 F" in s.problems()[0] and s.wants("orders") and not out
    assert s.account.jobs["orders"].asked  # looked for in the orders list
    held.append({"id": 5})  # it shows up there: known
    until(lambda: out)
    assert out == [{"id": 5}] and s.problems() == []
    out = start(fail(ApiError(502, "Bad Gateway")), lambda: None)
    until(lambda: s.problems())
    s.feed.ok_at = time.time() + 10  # the orders list has been read since
    until(lambda: "not in the orders list so far" in s.problems()[0])
    line = s.problems()[0]
    assert not out  # goes on looking, however long it takes
    s.dismiss(s.unsure_lines[line])
    until(lambda: out)
    assert isinstance(out[0], orders.Unknown) and s.problems() == [] and s.dismissed == set()


def test_an_order_whose_checks_took_too_long_isnt_sent(tmp_path, monkeypatch, lookups):
    import time
    from kurumi_trade import orders
    s, _ = make(tmp_path, monkeypatch)
    placed = []
    monkeypatch.setattr(orders, "place", lambda body: placed.append(body) or {"order": {"id": 1, "status": "Routed", "legs": []}})
    monkeypatch.setattr(orders, "position", lambda inst: (__import__("decimal").Decimal(0), None))
    msg = {"op": "order", "symbol": "F", "side": "buy", "quantity": 1, "type": "Limit", "price": "1.00", "tif": "Day"}
    r = s.handle(None, dict(msg))
    assert r["ok"] and len(placed) == 1 and orders.tag_of(placed[0])
    s.handle(None, dict(msg))
    assert orders.tag_of(placed[1]) != orders.tag_of(placed[0])  # each order its own
    monkeypatch.setattr(session, "LATE", 0.05)
    real = orders.instrument
    monkeypatch.setattr(orders, "instrument", lambda sym: time.sleep(0.1) or real(sym))
    r = s.handle(None, dict(msg))
    assert not r["ok"] and "not sent" in r["error"] and len(placed) == 2


def test_a_windows_request_goes_through_the_session(tmp_path, monkeypatch):
    import json
    import time
    from kurumi_trade import api
    s, _ = make(tmp_path, monkeypatch)
    calls = []

    def http(method, path, token=None, form=None, body=None, timeout=None):
        calls.append((method, path))
        if path.endswith("/XX"):
            raise api.ApiError(404, "no such", '{"error": {"message": "no such symbol"}}')
        return b'{"data": {"a": 1}}'
    monkeypatch.setattr(api, "_http", http)
    monkeypatch.setattr(api, "access_token", lambda: "t")
    monkeypatch.setattr(session, "access_token", lambda: "t")

    class Conn(FakeConn):
        def send_data(self, m, raw): self.sent.append({**m, "data": json.loads(raw)})

    def ask(**k):
        c = Conn()
        assert s.handle(c, {"op": "fetch", "ref": 3, **k}) is None
        end = time.time() + 2
        while not c.sent and time.time() < end:
            time.sleep(0.005)
        return c.sent[0]
    for _ in range(2):  # two windows: one request
        r = ask(method="GET", path="/instruments/equities/F")
        assert (r["op"], r["ref"], r["ok"], r["data"]) == ("reply", 3, True, {"data": {"a": 1}})
    assert calls == [("GET", "/instruments/equities/F")]
    r = ask(method="GET", path="/instruments/equities/XX")
    assert not r["ok"] and r["status"] == 404 and r["error"] == "no such symbol"
    assert ask(method="POST", path="/accounts/x/orders/dry-run", body={})["ok"]
    n = len(calls)
    assert not ask(method="POST", path="/accounts/x/orders", body={})["ok"] and len(calls) == n  # no orders this way


def test_rows_also_update_every_ungrouped_trade_window(tmp_path, monkeypatch):
    s, spawned = make(tmp_path, monkeypatch)
    pf1, wl, chart1, trade1, free1, free2 = (s.open("portfolio", group=1), s.open("watchlist"), s.open("chart", group=1),
                                             s.open("trade", group=1), s.open("trade"), s.open("trade"))
    conns = {i: connect(s, i) for i in (pf1, wl, chart1, trade1, free1, free2)}
    for c in conns.values():
        c.sent.clear()
    row = {"op": "link_symbol", "trade": True, "free": True}
    # a grouped portfolio row: its group syncs, and every ungrouped trade window takes it too
    r = s.handle(None, {**row, "id": pf1, "symbol": "F"})
    assert sorted(r["ids"]) == sorted([chart1, trade1, free1, free2])
    for i in (trade1, free1, free2):
        assert conns[i].sent == [{"op": "set", "symbol": "F", "reset": True}]
    # an ungrouped watchlist row: the ungrouped trade windows only
    for c in conns.values():
        c.sent.clear()
    r = s.handle(None, {**row, "id": wl, "symbol": "SPY"})
    assert sorted(r["ids"]) == sorted([free1, free2]) and conns[trade1].sent == conns[chart1].sent == []
    # none ungrouped: nothing opens (only the group's), even though group 1 has one
    s.widgets.pop(free1), s.widgets.pop(free2)
    for c in conns.values():
        c.sent.clear()
    r = s.handle(None, {**row, "id": pf1, "symbol": "QQQ"})
    assert sorted(r["ids"]) == sorted([chart1, trade1]) and len(spawned) == 6


def test_drop_gives_the_target_and_its_group_the_symbol(tmp_path, monkeypatch):
    s, _ = make(tmp_path, monkeypatch)
    ch, tr, op, free_tr, wl = (s.open("chart", group=1), s.open("trade", group=1), s.open("options", group=1),
                               s.open("trade"), s.open("watchlist"))
    conns = {i: connect(s, i) for i in (ch, tr, op, free_tr, wl)}
    for i, w in s.widgets.items():
        w.proc.pid = 1000 + i
    r = s.handle(None, {"op": "drop", "symbol": "AAPL", "pid": 1000 + ch})          # onto the grouped chart
    assert r["ok"] and sorted(r["ids"]) == sorted([ch, tr, op])
    assert conns[ch].sent[-1] == {"op": "set", "symbol": "AAPL"}
    assert conns[tr].sent[-1] == {"op": "set", "symbol": "AAPL", "reset": True}     # trade: form reset
    assert conns[op].sent[-1] == {"op": "set", "symbol": "AAPL"}
    assert conns[free_tr].sent == []                                                  # only the group
    r = s.handle(None, {"op": "drop", "symbol": "F", "pid": 1000 + free_tr})        # an ungrouped trade
    assert r["ids"] == [free_tr] and conns[free_tr].sent[-1] == {"op": "set", "symbol": "F", "reset": True}
    assert s.handle(None, {"op": "drop", "symbol": "F", "pid": 1000 + wl})["ids"] == []   # takes no symbols
    assert s.handle(None, {"op": "drop", "symbol": "F", "pid": 1})["ids"] == []           # not a session window


def test_a_watched_quote_is_pushed_after_every_read(tmp_path, monkeypatch):
    import time
    from kurumi_trade import orders
    from kurumi_trade import quotes as quotes_mod
    s, _ = make(tmp_path, monkeypatch)
    wid = s.open("trade", symbol="SPY")
    c = connect(s, wid)
    inst = orders.Instrument("Equity", "SPY")
    monkeypatch.setattr(orders, "instrument", lambda sym: inst)
    down = [False]

    def data(pairs):
        if down[0]:
            raise OSError("timed out")
        return [{"symbol": "SPY", "bid": "1.00", "ask": "1.10"}]  # (no sizes)
    monkeypatch.setattr(orders, "market_data", data)
    monkeypatch.setattr(quotes_mod, "REST_EVERY", 0.05)
    monkeypatch.setattr(quotes_mod, "LATE", 0.3)

    def until(cond):
        end = time.time() + 5
        while not cond() and time.time() < end:
            time.sleep(0.005)
        assert cond()
    s.handle(c, {"op": "quote", "id": wid, "symbol": "SPY"})
    until(lambda: sum(m.get("bid") == "1.00" for m in c.sent) >= 2)  # repeated while quiet: a quiet book isn't an old one
    assert next(m for m in c.sent if m.get("bid"))["bid_size"] is None
    down[0] = True
    until(lambda: any(m["op"] == "quote" and "timed out" in (m.get("error") or "") for m in c.sent))
    s.handle(c, {"op": "quote", "id": wid, "symbol": None})  # stop
    until(lambda: not s.books.rest.wanted()[0])  # the pusher ended


def test_a_watchlist_edit_is_read_once_and_sent_to_every_window_showing_lists(tmp_path, monkeypatch):
    s, _ = make(tmp_path, monkeypatch)
    ids = [s.open("watchlist"), s.open("watchlist"), s.open("minicharts"), s.open("chart")]
    conns = [connect(s, i) for i in ids]
    for c, i in zip(conns[:3], ids):
        s.handle(c, {"op": "hello", "id": i, "want": ["watchlists"]})
    for c in conns:
        c.sent.clear()
    from kurumi_trade import account
    reads = []
    monkeypatch.setattr(account, "access_token", lambda: "t")
    monkeypatch.setattr(account, "request", lambda m, path, tok: reads.append(path) or {"data": {"items": [{"name": "a"}]}})
    job = s.account.jobs["watchlists"]
    job.last = __import__("time").time()  # (the minute's read isn't due)
    assert job.step() > 0 and reads == []
    assert s.handle(conns[0], {"op": "watchlists", "id": ids[0]}) is None
    job.step()
    assert reads == ["/watchlists"]
    for c in conns[:3]:  # the editor too
        assert [m["items"] for m in c.sent if m["op"] == "lists"] == [[{"name": "a"}]]
    assert conns[3].sent == []


def test_the_account_goes_to_the_windows_that_want_it(tmp_path, monkeypatch):
    s, _ = make(tmp_path, monkeypatch)
    p, w = s.open("portfolio"), s.open("watchlist")
    cp, cw = connect(s, p), connect(s, w)
    assert not s.wants("account")
    s.handle(cp, {"op": "hello", "id": p, "want": ["account"]})
    assert s.wants("account") and cp.sent[-1] == {"op": "account", "positions": None, "balances": None, "ok": True}
    s.account.positions.answer([], 0.0)
    s.account.event("CurrentPosition", {"instrument-type": "Equity", "symbol": "F", "quantity": 1})
    assert cp.sent[-1]["positions"][0]["symbol"] == "F"
    assert not any(m["op"] == "account" for m in cw.sent)


def test_a_wake_from_sleep_refreshes_once_tastytrade_answers(tmp_path, monkeypatch):
    import kurumi_trade.session as sess
    s, _ = make(tmp_path, monkeypatch)
    clock = {"wall": 1000.0, "mono": 50.0}
    monkeypatch.setattr(sess.time, "time", lambda: clock["wall"])
    monkeypatch.setattr(sess.time, "monotonic", lambda: clock["mono"])
    from kurumi_trade import orders
    monkeypatch.setattr(orders, "account", lambda: "X")
    events, BAL = [], "/accounts/X/balances"

    def tick(_):  # one PACE: both clocks run; the third tick, the Mac slept an hour
        events.append("tick")
        clock["wall"] += 1
        clock["mono"] += 1
        if events.count("tick") == 3:
            clock["wall"] += 3600
        if events.count("tick") > 5:
            raise StopIteration
    monkeypatch.setattr(sess.time, "sleep", tick)
    answers = iter([OSError("network down"), {"data": {}}])

    def probe(method, path, token=None, **kw):
        events.append(path)
        a = next(answers)
        if isinstance(a, Exception):
            raise a
        return a
    monkeypatch.setattr(sess, "request", probe)
    monkeypatch.setattr(sess, "access_token", lambda: "t")
    monkeypatch.setattr(s, "refresh", lambda: events.append("refresh"))
    try:
        s.watch_sleep()
    except StopIteration:
        pass
    # no refresh on plain ticks; after the jump: probe (down), retry wait, probe (up), refresh, once
    assert events == ["tick", "tick", "tick", BAL, "tick", BAL, "refresh", "tick", "tick"]
