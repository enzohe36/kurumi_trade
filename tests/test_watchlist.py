from decimal import Decimal

from kurumi_trade import orders
from kurumi_trade.widgets import watchlist as W


def test_row_values():
    spy = orders.Instrument("Equity", "SPY")
    cells, chg, halted = W.row({"symbol": "SPY"}, {"last": "724.93", "prev-close": "728.08"}, spy)
    assert cells == ["SPY", "724.93", "-3.15", "-0.43%"] and chg < 0 and not halted


def test_row_missing_quote_and_prev_close():
    assert W.row({"symbol": "X"}, None)[0] == ["X", "-", "-", "-"]
    cells, chg, _ = W.row({"symbol": "X"}, {"last": "5"})
    assert cells == ["X", "5.00", "-", "-"] and chg is None  # no previous close: no made-up change


def test_row_halted_and_future_ticks():
    mes = orders.Instrument("Future", "/MESZ6", Decimal("0.25"))
    cells, chg, halted = W.row({"symbol": "/MESZ6"}, {"last": "7270.25", "prev-close": "7305",
                                                      "is-trading-halted": True}, mes)
    assert cells == ["/MESZ6", "7,270.25", "-34.75", "halted"] and halted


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


def test_a_sub_dollar_change_keeps_the_prices_own_decimals():
    """The change is written to the tick at the price, not at its own size: a 0.42 move on a
    $223 stock is cents, not the 0.0001 ticks a stock under $1 trades in."""
    amzn = orders.Instrument("Equity", "AMZN")
    cells, _, _ = W.row({"symbol": "AMZN"}, {"last": "223.50", "prev-close": "223.08"}, amzn)
    assert cells == ["AMZN", "223.50", "+0.42", "+0.19%"]
    cells, _, _ = W.row({"symbol": "AMZN"}, {"last": "223.08", "prev-close": "223.50"}, amzn)
    assert cells[2] == "-0.42"
    # a stock that really does trade in 0.0001 ticks keeps four decimals, price and change alike
    penny = orders.Instrument("Equity", "PENNY")
    cells, _, _ = W.row({"symbol": "PENNY"}, {"last": "0.4210", "prev-close": "0.4155"}, penny)
    assert cells[1:3] == ["0.4210", "+0.0055"]
    # futures and options have one tick whatever the price, so nothing changes for them
    mes = orders.Instrument("Equity Option", "SPY   261218C00600000", ticks=[(3, Decimal("0.05")), (None, Decimal("0.10"))])
    assert W.row({"symbol": "O"}, {"last": "1.69", "prev-close": "1.21"}, mes)[0][2] == "+0.48"
