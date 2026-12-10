from decimal import Decimal

from kurumi_trade import orders
from kurumi_trade.widgets import watchlist as W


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


def test_future_roots_and_front_relookup(monkeypatch):
    assert orders.future_root("/NNQZ6") == "/NNQ" and orders.future_root("/6EZ26") == "/6E"
    assert orders.is_future_root("/ZN") and not orders.is_future_root("/ZNZ6")
    assert not orders.is_future_root("SPY") and not orders.is_future_root("./ESZ6 EW2Z6 261211C6040")
    looked = []
    monkeypatch.setattr(orders, "_fronts", {})
    monkeypatch.setattr(orders, "instrument", lambda s: looked.append(s) or orders.Instrument("Future", "/NNQZ6"))
    t = [1000.0]
    monkeypatch.setattr(orders.time, "monotonic", lambda: t[0])
    assert orders.front("/nnq").symbol == "/NNQZ6" and orders.front("/NNQ") and looked == ["/NNQ"]
    t[0] += orders.FRONT_TTL  # a roll can show: looked up again
    orders.front("/NNQ")
    assert looked == ["/NNQ", "/NNQ"]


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
