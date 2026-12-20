"""The watchlist panel (panels/watchlist.py)."""
from decimal import Decimal

from kurumi_trade import orders, reminders
from kurumi_trade.panels import watchlist as W


def test_row_values():
    spy = orders.Instrument("Equity", "SPY")
    cells, chg, halted = W.row({"symbol": "SPY"}, {"last": "724.93", "prev-close": "728.08"}, spy)
    assert cells == ["SPY", "724.93", "-0.43%"] and chg < 0 and not halted


def test_row_missing_quote_and_prev_close():
    assert W.row({"symbol": "X"}, None)[0] == ["X", "-", "-"]
    cells, chg, _ = W.row({"symbol": "X"}, {"last": "5"})
    assert cells == ["X", "5.00", "-"] and chg is None  # no previous close: no made-up change


def test_row_halted_and_future_ticks():
    mes = orders.Instrument("Future", "/MESZ6", Decimal("0.25"))
    cells, chg, halted = W.row({"symbol": "/MESZ6"}, {"last": "7270.25", "prev-close": "7305",
                                                      "is-trading-halted": True}, mes)
    assert cells == ["/MESZ6", "7270.25", "halted"] and halted


def test_edit_list_rereads_and_keeps_other_edits(monkeypatch):
    server = {"name": "main", "group-name": "main",
              "watchlist-entries": [{"symbol": "SPY", "instrument-type": "Equity"},
                                    {"symbol": "AAPL", "instrument-type": "Equity"}]}  # AAPL added elsewhere
    sent = []

    def fake(method, path, tok=None, form=None, body=None):
        assert path == "/watchlists/main"
        if method == "GET":
            return {"data": server}
        sent.append(body)
        return {"data": body}
    monkeypatch.setattr(W, "request", fake)
    monkeypatch.setattr(W, "access_token", lambda: "t")
    W.edit_list("main", lambda es: [e for e in es if e["symbol"] != "SPY"])
    assert sent == [{"name": "main", "group-name": "main",
                     "watchlist-entries": [{"symbol": "AAPL", "instrument-type": "Equity"}]}]


def test_list_name_is_escaped():
    assert W.wl_path("my list/1") == "/watchlists/my%20list%2F1"


def test_future_roots():
    assert orders.future_root("/NNQZ6") == "/NNQ" and orders.future_root("/6EZ26") == "/6E"
    assert orders.is_future_root("/ZN") and not orders.is_future_root("/ZNZ6")
    assert not orders.is_future_root("SPY") and not orders.is_future_root("./ESZ6 EW2Z6 261211C6040")


def test_prices_keep_their_own_tick_decimals():
    """Cents above $1, four decimals for a stock under $1."""
    amzn, penny = orders.Instrument("Equity", "AMZN"), orders.Instrument("Equity", "PENNY")
    assert W.row({"symbol": "AMZN"}, {"last": "223.50", "prev-close": "223.08"}, amzn)[0] == ["AMZN", "223.50", "+0.19%"]
    assert W.row({"symbol": "PENNY"}, {"last": "0.4210", "prev-close": "0.4155"}, penny)[0][1] == "0.4210"


def _wl(lists):
    w = W.Watchlist.__new__(W.Watchlist)
    w.list, w.lists, w.moved, w.removed = "main", lists, None, {}
    w.busy, w.msgs, w.dirty = set(), [], False

    class Ev:
        def set(self):
            pass
    w.wake = Ev()

    def run_edit(label, work):  # synchronous, as run_edit's thread
        try:
            work()
        except Exception as e:
            w.msgs.append(f"{label}: {e}")
    w.run_edit = run_edit
    return w


LISTS = [{"name": "main", "watchlist-entries": [{"symbol": "AAPL", "instrument-type": "Equity"},
                                                {"symbol": "SPY", "instrument-type": "Equity"}]}]


def test_delete_hides_row_at_once_and_failure_brings_it_back(monkeypatch):
    w = _wl(LISTS)
    seen = []

    def fail(name, change):
        seen.append([e["symbol"] for e in w.current()])  # while it's being written: already gone
        raise RuntimeError("HTTP 500")
    monkeypatch.setattr(W, "edit_list", fail)
    w.delete("AAPL")
    assert seen == [["SPY"]]
    assert [e["symbol"] for e in w.current()] == ["AAPL", "SPY"] and w.msgs == ["delete AAPL: HTTP 500"]


def test_delete_stays_hidden_until_a_later_fetch(monkeypatch):
    w = _wl(LISTS)
    monkeypatch.setattr(W, "edit_list", lambda name, change: None)
    w.delete("AAPL")
    assert [e["symbol"] for e in w.current()] == ["SPY"]  # the old lists still have it: hidden
    assert w.removed[("main", "AAPL")] is not None


def test_a_futures_search_lists_the_root_then_its_contracts_by_expiration(monkeypatch):
    from kurumi_trade import market
    from kurumi_trade.panels import symbols as symbolbox
    listed = [{"symbol": s, "expiration-date": d, "is-closing-only": c} for s, d, c in (
        ("/ESH0", "2030-03-15", True), ("/ESZ6", "2026-12-18", False), ("/ESH7", "2027-03-19", False))]
    monkeypatch.setattr(market, "futures_contracts", lambda codes, access: {"ES": listed})
    search = [{"symbol": "/ES", "description": "E-Mini S&P 500", "instrument-type": "Future"},
              {"symbol": "/ESH0", "instrument-type": "Future"}, {"symbol": "/ESH1", "instrument-type": "Future"},
              {"symbol": "ESS", "instrument-type": "Equity"}]
    got = symbolbox.futures_listed("/es", search, access="t")
    assert [i["symbol"] for i in got] == ["/ES", "/ESZ6", "/ESH7", "/ESH0", "ESS"]  # (tastytrade's /ESH1: not listed)
    assert [i["description"] for i in got[:4]] == ["E-Mini S&P 500", "/ES 12/18", "/ES 03/19", "/ES 03/15"]  # a contract in words (orders.future_label)
    assert [i["symbol"] for i in symbolbox.futures_listed("/ESH", search, access="t")] == ["/ES", "/ESH7", "/ESH0", "ESS"]
    assert symbolbox.futures_listed("ES", search, access="t") is search  # (no slash: tastytrade's order)
    # every futures contract in words, another product's too (/VXM27 is the June /VX, listed by tastytrade under /VXM): one request for their listings; one not listed stays as it is
    asked = []
    lists = {"VX": [{"symbol": "/VXM27", "last-trade-date": "2027-06-16", "is-closing-only": True}], "VXM": [{"symbol": "/VXMF27", "last-trade-date": "2027-01-20"}]}
    monkeypatch.setattr(market, "futures_contracts", lambda codes, access: asked.append(codes) or {c: lists.get(c, []) for c in codes})
    rows = [{"symbol": "/VXM", "description": "Mini Volatility Index", "instrument-type": "Future"}, {"symbol": "/VXMF27", "description": "Mini Volatility Index January 2027", "instrument-type": "Future"},
            {"symbol": "/VXM27", "description": "Volatility Index June 2027", "instrument-type": "Future"}, {"symbol": "/VXMZ29", "description": "far", "instrument-type": "Future"}, {"symbol": "VXX", "description": "an ETN", "instrument-type": "Equity"}]
    by_symbol = []

    def request(method, path, access=None, **k):  # (the one the listings leave out: asked for by symbol)
        by_symbol.append(path)
        return {"data": {"items": [{"symbol": "/VXMZ29", "last-trade-date": "2029-12-19"}] if "VXMZ29" in path else []}}
    monkeypatch.setattr(symbolbox, "request", request)
    got = symbolbox.in_words(rows, "t")
    assert [(i["symbol"], i["description"]) for i in got] == [("/VXM", "Mini Volatility Index"), ("/VXMF27", "/VXM 01/20"), ("/VXM27", "/VX 06/16"), ("/VXMZ29", "/VXM 12/19"), ("VXX", "an ETN")]
    assert asked == [["VX", "VXM"]] and by_symbol == ["/instruments/futures?symbol[]=%2FVXMZ29"]
    monkeypatch.setattr(symbolbox, "request", lambda *a, **k: {"data": {"items": []}})  # tastytrade doesn't answer for it: as it was
    assert symbolbox.in_words(rows, "t")[3]["description"] == "far"


def test_futures_and_options_show_their_last_trading_date(monkeypatch):
    import pytest
    from datetime import datetime as real_dt

    class Now(real_dt):
        @classmethod
        def now(cls, tz=None):
            return real_dt(2026, 12, 11, 12, 0, tzinfo=tz)
    monkeypatch.setattr(W, "datetime", Now)
    monkeypatch.setattr(W, "futures_contracts", lambda codes, tok: {"ES": [
        {"symbol": "/ESZ6", "last-trade-date": "2026-12-18"}, {"symbol": "/ESZ8", "last-trade-date": "2028-12-15"}]})
    monkeypatch.setattr(W, "access_token", lambda: "t")
    monkeypatch.setattr(reminders, "access_token", lambda: "t")
    calls = []

    def request(method, path, tok):
        calls.append(path)
        if "SPX%20" in path:  # AM-settled: stops the day before its 12/18 expiration (20:15 UTC on 12/17 is ET 15:15)
            return {"data": {"expiration-date": "2026-12-18", "stops-trading-at": "2026-12-17T21:15:00.000+00:00"}}
        raise OSError("down")
    monkeypatch.setattr(reminders, "request", request)
    monkeypatch.setattr(reminders, "_last_day", {})
    w = W.Watchlist.__new__(W.Watchlist)
    w.fronts = {"/ES": orders.Instrument("Future", "/ESZ6", Decimal("0.25"))}
    w.earnings = {}
    ents = [{"symbol": "/ES", "instrument-type": "Future"}, {"symbol": "/ESZ8", "instrument-type": "Future"},
            {"symbol": "SPX   261218C06000000", "instrument-type": "Equity Option"},
            {"symbol": "SPY   261218C00700000", "instrument-type": "Equity Option"}]
    with pytest.raises(OSError):  # (the failed one is raised: the dates dim, the board says why)
        w.fetch_last_trade(ents)
    assert w.date_text("/ES", "Future") == "12/18"                  # a root: its front contract's
    assert w.date_text("/ESZ8", "Future") == "12/15"                # always MM/DD, a far one too
    assert w.date_text("SPX   261218C06000000", "Equity Option") == "12/17"
    assert w.date_text("SPY   261218C00700000", "Equity Option") == ""  # failed: blank, tried again
    n = len(calls)
    with pytest.raises(OSError):
        w.fetch_last_trade(ents)
    assert len(calls) == n + 1  # SPX kept (never changes); only SPY asked again


def test_quick_deletes_are_written_one_at_a_time_and_none_comes_back(monkeypatch):
    import queue
    import threading
    import time as _t
    store = {"name": "w", "watchlist-entries": [{"symbol": s, "instrument-type": "Equity"} for s in "ABCD"]}

    def request(method, path, tok, body=None):
        if method == "GET":
            got = {"data": {**store, "watchlist-entries": list(store["watchlist-entries"])}}
            _t.sleep(0.02)  # a slow answer: edits running at once would both read this list
            return got
        _t.sleep(0.02)
        store["watchlist-entries"] = body["watchlist-entries"]
        return {"data": store}

    class FakeLink:
        def send(self, m):
            pass
    monkeypatch.setattr(W, "request", request)
    monkeypatch.setattr(W, "access_token", lambda: "t")
    w = W.Watchlist.__new__(W.Watchlist)
    w.link, w.closed = FakeLink(), False
    w.list, w.removed, w.busy, w.msgs = "w", {}, set(), []
    w.edits, w.wake, w.dirty = queue.Queue(), threading.Event(), False
    threading.Thread(target=w.edit_loop, daemon=True).start()
    for s in "ABC":  # three x clicks in a row
        w.delete(s)
    for _ in range(200):
        if not w.busy:
            break
        _t.sleep(0.01)
    assert [e["symbol"] for e in store["watchlist-entries"]] == ["D"]
    assert not w.msgs
