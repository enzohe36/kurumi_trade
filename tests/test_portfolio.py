from decimal import Decimal

from kurumi_trade.widgets.portfolio import price, rows

D = Decimal


def test_long_short_and_future_pl():
    pos = [{"symbol": "F", "instrument-type": "Equity", "quantity": 4, "quantity-direction": "Long",
            "average-open-price": "11.96", "multiplier": 1},
           {"symbol": "SPY", "instrument-type": "Equity", "quantity": 2, "quantity-direction": "Short",
            "average-open-price": "730.00", "multiplier": 1},
           {"symbol": "/MESZ6", "instrument-type": "Future", "quantity": 1, "quantity-direction": "Long",
            "average-open-price": "7290.25", "multiplier": 5}]
    out, total = rows(pos, {"F": D("11.985"), "SPY": D("727.79"), "/MESZ6": D("7298.75")})
    by = {r["symbol"]: r for r in out}
    assert [r["symbol"] for r in out] == ["/MESZ6", "F", "SPY"]
    assert by["F"]["pl"] == D("0.1") and by["F"]["cells"][1:] == ["4", "11.96", "11.985", "+0.10"]
    assert by["SPY"]["pl"] == D("4.42") and by["SPY"]["cells"][1] == "-2"   # short gains as price falls
    assert by["SPY"]["cells"][4] == "+4.42"
    assert by["/MESZ6"]["pl"] == D("42.5")                                  # 8.5 points x 5
    assert total == D("47.02")


def test_missing_mark_shows_dash_and_no_total():
    out, total = rows([{"symbol": "F", "instrument-type": "Equity", "quantity": 4,
                        "average-open-price": "11.96"}], {})
    assert out[0]["cells"][3:] == ["-", "-"] and total is None


def test_price_decimals():
    assert price(D("11.9")) == "11.90" and price(D("0.0035")) == "0.0035" and price(D("1234.5")) == "1234.50"


def test_mark_to_nearest_tick_and_pl_from_it():
    from kurumi_trade.orders import Instrument
    pos = [{"symbol": "F", "instrument-type": "Equity", "quantity": 4, "average-open-price": "11.96"},
           {"symbol": "/MESZ6", "instrument-type": "Future", "quantity": 1, "average-open-price": "7290.25",
            "multiplier": 5}]
    insts = {"F": Instrument("Equity", "F"), "/MESZ6": Instrument("Future", "/MESZ6", D("0.25"))}
    out, _ = rows(pos, {"F": D("11.985"), "/MESZ6": D("7298.875")}, insts)
    by = {r["symbol"]: r for r in out}
    assert by["F"]["cells"][3] == "11.99" and by["F"]["pl"] == D("0.12")        # (11.99 - 11.96) x 4
    assert by["/MESZ6"]["cells"][3] == "7299.00" and by["/MESZ6"]["pl"] == D("43.75")


def test_average_to_tick_decimals():
    from kurumi_trade.orders import Instrument
    stock, mes = Instrument("Equity", "F"), Instrument("Future", "/MESZ6", D("0.25"))
    assert stock.average(D("11.9567")) == "11.96" and stock.average("0.12346") == "0.1235"
    assert mes.average(D("7290.125")) == "7290.13"  # between ticks: an average, not snapped
    out, _ = rows([{"symbol": "F", "instrument-type": "Equity", "quantity": 4, "average-open-price": "11.9567"}],
                  {"F": D("11.985")}, {"F": stock})
    assert out[0]["cells"][2] == "11.96"


def test_orders_row_form():
    from kurumi_trade.widgets.orders import form_of
    limit = {"quantity": 2, "type": "Limit", "tif": "Day", "price": "727.50", "stop": None}
    assert form_of(limit) == {"quantity": 2, "type": "Limit", "tif": "Day", "price": "727.50", "stop": None,
                              "condition": None, "after": None}
    auto = {"quantity": 3, "type": "Auto Mid", "tif": "GTC Ext Overnight", "price": "11.99", "stop": None}
    assert form_of(auto) == {"quantity": 3, "type": "Auto Mid", "tif": "GTC Ext Overnight", "condition": None,
                             "after": None}  # no price: it follows the mid
    assert "side" not in form_of(limit) and "action" not in form_of(limit)


def test_marks_request_encodes_option_symbols(monkeypatch):
    from kurumi_trade.widgets import portfolio as P
    asked = []

    def fake(method, path, tok=None, **k):
        asked.append(path)
        return {"data": {"items": [{"symbol": "XSP   261208C00733000", "mark": "0.215"}]}}
    monkeypatch.setattr(P, "request", fake)
    monkeypatch.setattr(P, "access_token", lambda: "t")
    marks = P.fetch_marks([{"instrument-type": "Equity Option", "symbol": "XSP   261208C00733000"}])
    assert " " not in asked[0] and "XSP%20%20%20261208C00733000" in asked[0]
    assert str(marks["XSP   261208C00733000"]) == "0.215"


def test_option_mark_to_its_tick_tiers():
    from kurumi_trade.orders import Instrument
    sym = "SPY   261218C00700000"
    opt = Instrument("Equity Option", sym, ticks=[(D("3"), D("0.01")), (None, D("0.05"))])
    pos = [{"symbol": sym, "instrument-type": "Equity Option", "quantity": 1, "average-open-price": "3.10",
            "multiplier": 100}]
    out, _ = rows(pos, {sym: D("3.475")}, {sym: opt})  # tastytrade's mark, between ticks
    assert out[0]["cells"][2:] == ["3.10", "3.50", "+40.00"]
