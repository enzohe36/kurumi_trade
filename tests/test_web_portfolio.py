"""The portfolio panel (panels/portfolio.py): rows and P/L, marks, and its reminders section."""
from datetime import date, datetime, timezone
from decimal import Decimal

from kurumi_trade.panels.portfolio import price, rows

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
    from kurumi_trade.panels.orders import form_of
    limit = {"quantity": 2, "type": "Limit", "tif": "Day", "price": "727.50", "stop": None}
    assert form_of(limit) == {"quantity": 2, "type": "Limit", "tif": "Day", "price": "727.50", "stop": None,
                              "condition": None, "after": None}
    auto = {"quantity": 3, "type": "Auto Mid", "tif": "GTC Ext Overnight", "price": "11.99", "stop": None}
    assert form_of(auto) == {"quantity": 3, "type": "Auto Mid", "tif": "GTC Ext Overnight", "condition": None,
                             "after": None}  # no price: it follows the mid
    assert "side" not in form_of(limit) and "action" not in form_of(limit)


def test_marks_come_from_the_sessions_quotes():
    from kurumi_trade.panels import portfolio as P
    sym = "XSP   261208C00733000"
    pos = [{"instrument-type": "Equity Option", "symbol": sym}, {"instrument-type": "Equity", "symbol": "F"}]
    assert P.quoted(pos) == {"equity-option": [sym], "equity": ["F"]}
    assert P.marks_of({sym: {"mark": "0.215"}, "F": None}) == {sym: D("0.215")}  # (F: no quote)


def test_option_mark_to_its_tick_tiers():
    from kurumi_trade.orders import Instrument
    sym = "SPY   261218C00700000"
    opt = Instrument("Equity Option", sym, ticks=[(D("3"), D("0.01")), (None, D("0.05"))])
    pos = [{"symbol": sym, "instrument-type": "Equity Option", "quantity": 1, "average-open-price": "3.10",
            "multiplier": 100}]
    out, _ = rows(pos, {sym: D("3.475")}, {sym: opt})  # tastytrade's mark, between ticks
    assert out[0]["cells"][2:] == ["3.10", "3.50", "+40.00"]


# ---- the panel: positions, reminders ----
from kurumi_trade import market, reminders as R  # noqa: E402
from kurumi_trade.panels import portfolio as P  # noqa: E402
from webhelp import panel  # noqa: E402

def et(y, m, d, hh, mm):
    return datetime(y, m, d, hh, mm, tzinfo=market.NY).astimezone(timezone.utc).timestamp()


def account(p, positions):
    p.dispatch({"op": "account", "ok": True, "positions": positions, "balances": {"net-liquidating-value": "1000", "equity-buying-power": "500.5"}})


def test_summary_rows_and_colors(monkeypatch):
    monkeypatch.setattr(P.Portfolio, "find_reminders", lambda self: None)
    monkeypatch.setattr(P.Portfolio, "find_ticks", lambda self: None)
    p, hub = panel("portfolio")
    assert "table" not in p.parts  # nothing before the account is loaded
    account(p, [{"symbol": "F", "instrument-type": "Equity", "quantity": 4, "quantity-direction": "Long", "average-open-price": "11.96", "multiplier": 1},
                {"symbol": "SPY", "instrument-type": "Equity", "quantity": 2, "quantity-direction": "Long", "average-open-price": "730", "multiplier": 1}])
    assert hub.sent("quotes")[-1]["want"] == {"equity": ["F", "SPY"]}
    p.dispatch({"op": "quotes", "items": {"F": {"mark": "12.00"}, "SPY": {"mark": "727.79"}}})
    p.draw()
    assert p.parts["summary"] == {"parts": ["net 1000.00", "bp 500.50"], "dim": False}
    rows_ = p.parts["table"]["rows"]
    assert [r["c"][4] for r in rows_] == ["+0.16", "-4.42"]
    assert [r["fg"] for r in rows_] == [["fg", "fg", "fg", "fg", "up"], ["fg", "fg", "fg", "fg", "dn"]]  # only p/l is colored
    p.stale = True
    p.draw()
    assert p.parts["table"]["rows"][0]["fg"] == ["fg", "dim", "dim", "dim", "dim"] and p.parts["summary"]["dim"]
    p.dispatch({"op": "ev", "ev": "row", "k": "SPY"})
    m = hub.sent("link_symbol")[0]
    assert m["symbol"] == "SPY" and m["trade"] and m["free"]
    p.dispatch({"op": "ev", "ev": "row", "k": "NOPE"})
    assert len(hub.sent("link_symbol")) == 1


def test_no_positions(monkeypatch):
    monkeypatch.setattr(P.Portfolio, "find_reminders", lambda self: None)
    p, hub = panel("portfolio")
    account(p, [])
    p.draw()
    assert p.parts["table"]["rows"] == [] and p.parts["table"]["empty"] == "no positions"


def test_reminders_loading_then_none_then_lines(monkeypatch):
    monkeypatch.setattr(P.Portfolio, "find_reminders", lambda self: None)
    monkeypatch.setattr(P.Portfolio, "find_ticks", lambda self: None)
    now = et(2026, 12, 18, 12, 0)
    monkeypatch.setattr(P.time, "time", lambda: now)
    monkeypatch.setattr(R, "trade_date", lambda n: date(2026, 12, 18))
    sym = "SPY   261218C00600000"
    p, hub = panel("portfolio")
    account(p, [{"symbol": sym, "instrument-type": "Equity Option", "quantity": "1", "multiplier": "100"}])
    p.draw()
    assert p.parts["rems"] == {"lines": [], "empty": "loading", "dim": True}  # its date not read yet
    p.last_days = {sym: "2027-01-15"}
    p.draw()
    assert p.parts["rems"] == {"lines": [], "empty": "no reminders", "dim": False}
    p.last_days = {sym: "2026-12-18"}
    p.draw()
    line = p.parts["rems"]["lines"][0]
    assert line["text"] == "last trading day" and line["shown"] == ".SPY261218C600" and not p.parts["rems"]["dim"]
    p.dispatch({"op": "ev", "ev": "rem", "k": 0})
    assert hub.sent("link_symbol")[-1]["symbol"] == line["s"]
    p.dispatch({"op": "ev", "ev": "rem", "k": 5})  # no such line
    assert len(hub.sent("link_symbol")) == 1
    p.rem_err.set("HTTP 500")
    monkeypatch.setattr(P.Trouble, "text", lambda self: "HTTP 500")
    p.draw()
    assert p.parts["rems"]["dim"]  # the data is old: dim (the board says why)
