from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from kurumi_trade import orders
from kurumi_trade.widgets import options as O

SPXW = orders.Instrument("Equity Option", "SPXW  261218P06000000", streamer=".SPXW261218P6000",
                         ticks=[(Decimal("3"), Decimal("0.05")), (None, Decimal("0.10"))])


def test_option_tick_tiers():
    assert SPXW.tick_at(Decimal("2.95")) == Decimal("0.05")
    assert SPXW.tick_at(Decimal("3")) == Decimal("0.10")
    assert SPXW.to_tick(Decimal("2.97")) == Decimal("2.95")
    assert SPXW.to_tick(Decimal("12.34")) == Decimal("12.30")
    assert SPXW.decimals(Decimal("12")) == 2 and SPXW.display == ".SPXW261218P6000"


def test_option_sessions_follow_tastytrade(monkeypatch):
    """Sessions come from the underlying's rules: SPX options overnight; SOFI's none listed:
    regular; stocks: overnight only where permitted."""
    data = {"SPX": {"aggregated-trading-sessions": [
                {"identifier": "Overnight", "eligibility-rules": [{"instrument-types": ["Equity Option"]}]},
                {"identifier": "Regular", "eligibility-rules": [{"instrument-types": ["Equity Option"]}]}]},
            "SOFI": {"overnight-trading-permitted": False, "aggregated-trading-sessions": None},
            "AAPL": {"overnight-trading-permitted": True}}
    monkeypatch.setattr(orders, "request", lambda m, path, tok=None, **k: {"data": data[path.rsplit("/", 1)[1]]})
    monkeypatch.setattr(orders, "access_token", lambda: "t")
    orders._sessions.clear()
    spxw = orders.Instrument("Equity Option", SPXW.symbol)
    spxw.underlying = "SPX"
    sofi_opt = orders.Instrument("Equity Option", "SOFI  261218C00030000")
    sofi_opt.underlying = "SOFI"
    assert orders.sessions(spxw) == ["regular", "overnight"]
    assert orders.sessions(sofi_opt) == ["regular"]
    assert orders.sessions(orders.Instrument("Equity", "SOFI")) == ["regular", "extended"]
    assert orders.sessions(orders.Instrument("Equity", "AAPL")) == ["regular", "extended", "overnight"]
    assert orders.sessions(orders.Instrument("Future", "/MESZ6")) == ["regular"]
    assert orders.auto_session(spxw, "Limit") == "overnight" and orders.auto_session(spxw, "Market") == "regular"
    assert orders.auto_session(orders.Instrument("Equity", "SOFI"), orders.AUTO_MID) == "extended"
    body = orders.build(spxw, "buy", 1, "Limit", "Ext Overnight", "2.95")
    assert body["time-in-force"] == "Ext Overnight" and body["legs"][0]["action"] == "Buy to Open"
    orders.build(sofi_opt, "buy", 1, "Limit", "IOC", "2.95")  # regular: always
    with pytest.raises(ValueError, match="extended session"):
        orders.build(sofi_opt, "buy", 1, "Limit", "Ext", "2.95")


def test_streamer_symbol_to_occ(monkeypatch):
    asked = []

    def fake(method, path, tok=None, **k):
        asked.append(path)
        return {"data": {"underlying-symbol": "SPY"}}
    monkeypatch.setattr(orders, "request", fake)
    monkeypatch.setattr(orders, "access_token", lambda: "t")
    monkeypatch.setattr(orders, "chain", lambda u: {"underlying": u, "expirations": [{
        "date": "2026-12-18", "root": "SPY", "ticks": [(None, Decimal("0.01"))], "strikes": [
        {"strike": Decimal("600.5"), "call": "SPY   261218C00600500", "put": "SPY   261218P00600500",
         "call_streamer": ".SPY261218C600.5", "put_streamer": ".SPY261218P600.5"}]}]})
    i = orders.option_instrument(".SPY261218C600.5")
    assert asked == ["/instruments/equity-options/SPY%20%20%20261218C00600500"]
    assert (i.type, i.symbol, i.streamer) == ("Equity Option", "SPY   261218C00600500", ".SPY261218C600.5")
    assert (i.underlying, i.expiration, i.link) == ("SPY", "2026-12-18 SPY", ".SPY261218C600.5")
    fut = orders.Instrument("Future Option", "./ESZ6 EW2Z6 261211C6040", streamer="./EW2Z26C6040:XCME")
    assert fut.link == "./ESZ6 EW2Z6 261211C6040"  # the order symbol: its streamer can't be looked up
    assert orders.option_instrument("AAPL") is None


def exp(d, settlement="PM", stops=None):
    return {"date": d, "root": "X", "underlying": "X", "settlement": settlement, "stops": stops}


def test_open_expirations():
    now = datetime(2026, 12, 7, 20, 0, tzinfo=timezone.utc)   # 15:00 ET
    later = datetime(2026, 12, 7, 21, 30, tzinfo=timezone.utc)  # 16:30 ET
    exps = [exp("2026-12-04"), exp("2026-12-07"), exp("2026-12-07", "AM"), exp("2026-12-08"),
            exp("2026-12-07", stops=datetime(2026, 12, 7, 21, 0, tzinfo=timezone.utc))]
    assert [(e["date"], e["settlement"], e["stops"] is not None) for e in O.open_expirations(exps, now)] == \
        [("2026-12-07", "PM", False), ("2026-12-08", "PM", False), ("2026-12-07", "PM", True)]
    assert [e["date"] for e in O.open_expirations(exps, later)] == ["2026-12-08"]


def test_labels_and_cells():
    e = {**exp("2026-12-11", "AM"), "root": "EW2", "underlying": "/ESZ6"}
    assert O.exp_label(e, date(2026, 12, 7), True) == "EW2 12/11 Fri 4d"
    assert O.exp_label({**exp("2026-12-08", "PM"), "root": "SPY"}, date(2026, 12, 8)) == "SPY 12/08 Tue 0d"
    c = O.side_cells({"bid": "0", "ask": "3.1", "volatility": "0.1867", "delta": "-0.5", "open-interest": 0,
                      "volume": None}, SPXW)
    assert c == {"bid": "-", "ask": "3.10", "P(T)": "-", "oi": "0", "vol": "-"}  # no spot: no P(T)


def test_side_cells_without_quote():
    assert O.side_cells(None, SPXW)["bid"] == "-"



def test_touch_probability():
    p = O.touch_prob(Decimal("100"), Decimal("110"), Decimal("0.2"), 30 / 365.25)
    assert abs(p - 0.0965) < 0.002                                   # 2·N(-ln(1.1)/(0.2·√t))
    assert O.touch_prob(Decimal("100"), Decimal("90.909"), Decimal("0.2"), 30 / 365.25) == pytest.approx(p, abs=1e-4)
    assert O.touch_prob(Decimal("100"), Decimal("100"), Decimal("0.2"), 0.1) == 1.0   # at the spot
    assert O.touch_prob(Decimal("100"), Decimal("110"), None, 0.1) is None
    assert O.touch_prob(Decimal("100"), Decimal("110"), Decimal("0.2"), 0) is None    # expired
    assert [O.pt_text(x) for x in (None, 0.001, 0.37, 1.0)] == ["-", "<1%", "37%", "100%"]


def test_pt_from_each_options_own_iv():
    inst = O.orders.Instrument("Equity Option", "", ticks=[(None, Decimal("0.01"))])
    t = 30 / 365.25
    c = O.side_cells({"bid": "1", "ask": "1.02", "volatility": "0.2"}, inst, Decimal("100"), Decimal("110"), t)
    p = O.side_cells({"bid": "9", "ask": "9.2", "volatility": "0.25"}, inst, Decimal("100"), Decimal("110"), t)
    assert c["P(T)"] == O.pt_text(O.touch_prob(Decimal("100"), Decimal("110"), Decimal("0.2"), t))
    assert c["P(T)"] != p["P(T)"]                                          # its own IV each
    assert O.side_cells({"bid": "1", "ask": "1.02"}, inst, Decimal("100"), Decimal("110"), t)["P(T)"] == "-"


def test_expires_at():
    e = {"stops": None, "date": "2026-12-18", "settlement": "PM"}
    assert O.expires_at(e).astimezone(O.ET).strftime("%H:%M") == "16:00"
    assert O.expires_at({**e, "settlement": "AM"}).astimezone(O.ET).strftime("%H:%M") == "09:30"
    stop = datetime(2026, 12, 18, 21, 0, tzinfo=timezone.utc)
    assert O.expires_at({**e, "stops": stop}) == stop


def test_implied_spot_at_closest_call_put():
    D = Decimal
    strikes = [{"strike": D(k), "call": f"C{k}", "put": f"P{k}"} for k in (7200, 7210, 7250)]
    q = {"C7200": {"bid": "21.0", "ask": "21.4"}, "P7200": {"bid": "9.0", "ask": "9.2"},     # 7212.1
         "C7210": {"bid": "15.0", "ask": "15.4"}, "P7210": {"bid": "13.0", "ask": "13.2"},   # 7212.1, closest
         "C7250": {"bid": "16.6", "ask": "16.8"}, "P7250": {"bid": "54.9", "ask": "55.1"}}
    assert O.implied_spot(strikes, q) == D("7212.1")
    q["C7210"] = {"bid": "0", "ask": "15.4"}  # one-sided: left out
    assert O.implied_spot(strikes, q) == D("7212.1")  # (7200's)
    assert O.implied_spot(strikes, {}) is None


def test_spot_index_overnight_uses_implied_or_dims():
    D = Decimal

    class Cal:
        def __init__(self, open_):
            self.open_ = open_

        def session_at(self, t):
            return (0, 1) if self.open_ else None

    strikes = [{"strike": D(7250), "call": "C", "put": "P"}]
    e = {"underlying": "SPX", "underlying_type": "Index", "strikes": strikes}
    w = O.Options.__new__(O.Options)
    w.quotes = {"SPX": {"mark": "7253.2"}, "C": {"bid": "16.6", "ask": "16.8"}, "P": {"bid": "54.9", "ask": "55.1"}}
    w.index_cal = Cal(True)
    assert w.spot(e) == (D("7253.2"), "own")  # calculated now: its own value
    w.index_cal = Cal(False)
    assert w.spot(e) == (D("7211.7"), "implied")
    del w.quotes["P"]
    assert w.spot(e) == (D("7253.2"), "old")
    e2 = dict(e, underlying="SPY", underlying_type="Equity")
    assert w.spot(e2) == (None, "own")  # (no SPY quote) stocks: always their own
