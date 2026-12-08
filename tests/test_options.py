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
    assert O.exp_label(e, date(2026, 12, 7), True) == "Dec 11 4d EW2 AM /ESZ6"
    c = O.side_cells({"bid": "0", "ask": "3.1", "volatility": "0.1867", "delta": "-0.5", "open-interest": 0,
                      "volume": None}, SPXW)
    assert c == {"bid": "-", "ask": "3.10", "iv": "18.7", "Δ": "-0.50", "oi": "0", "vol": "-"}
    assert O.side_cells(None, SPXW)["bid"] == "-"

