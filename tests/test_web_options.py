"""The options panel (panels/options.py): the chain's pure rules (expirations, labels, cells, P(T), the implied price), what it sends the page and asks the session for, and the page drawing it."""
import time
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from kurumi_trade import orders
from kurumi_trade.panels import options as O
from webhelp import browser_page, panel, running, settle

SPXW = orders.Instrument("Equity Option", "SPXW  261218P06000000", streamer=".SPXW261218P6000",
                         ticks=[(Decimal("3"), Decimal("0.05")), (None, Decimal("0.10"))])


def test_option_tick_tiers():
    assert SPXW.tick_at(Decimal("2.95")) == Decimal("0.05")
    assert SPXW.tick_at(Decimal("3")) == Decimal("0.10")
    assert SPXW.to_tick(Decimal("2.97")) == Decimal("2.95")
    assert SPXW.to_tick(Decimal("12.34")) == Decimal("12.30")
    assert SPXW.decimals(Decimal("12")) == 2 and SPXW.display == ".SPXW261218P6000"


def test_option_sessions_follow_tastytrade(monkeypatch):
    """Sessions come from the underlying's rules: SPX options overnight; SOFI's none listed: regular; stocks: overnight only where permitted."""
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
    body = orders.build(spxw, "buy", 1, "Limit", "Ext Overnight", "2.95")
    assert body["time-in-force"] == "Ext Overnight" and body["legs"][0]["action"] == "Buy to Open"
    orders.build(sofi_opt, "buy", 1, "Limit", "IOC", "2.95")  # regular: always
    with pytest.raises(ValueError, match="extended session"):
        orders.build(sofi_opt, "buy", 1, "Limit", "Ext", "2.95")


def test_the_session_now_follows_tastytrades_times(monkeypatch):
    """session_at: stocks by tastytrade's equity market times (extended from 07:00 (tastytrade's pre-market; the API says 08:15), regular 09:30-16:00, extended to 20:00) and overnight 20:00-04:00 before a session where permitted; options by the underlying's session times (regular first); futures always regular; none: None."""
    from kurumi_trade.market import NY

    def at(day, h, m):
        return datetime(2026, 12, day, h, m, tzinfo=NY).timestamp()

    def z(day, h, m):
        return datetime.fromtimestamp(at(day, h, m), timezone.utc).isoformat()

    def ses(day):
        return {"start-at": z(day, 8, 15), "open-at": z(day, 9, 30), "close-at": z(day, 16, 0), "close-at-ext": z(day, 20, 0)}
    monkeypatch.setattr(orders, "_hours", [{**ses(11), "previous-session": ses(10), "next-session": ses(14)}])
    aapl, sofi = orders.Instrument("Equity", "AAPL"), orders.Instrument("Equity", "SOFI")
    ovn = ["regular", "extended", "overnight"]
    assert orders.session_at(aapl, ovn, at(11, 2, 0)) == "overnight"      # Thu 20:00 -> Fri 07:00
    assert orders.session_at(sofi, None, at(11, 2, 0)) is None            # (not permitted overnight)
    assert orders.session_at(aapl, ovn, at(11, 6, 59)) == "overnight"    # up to pre-market
    assert orders.session_at(sofi, None, at(11, 6, 59)) is None
    assert orders.session_at(aapl, ovn, at(11, 7, 0)) == "extended"       # pre-market from 07:00
    assert orders.session_at(sofi, None, at(11, 7, 49)) == "extended"
    assert orders.session_at(aapl, ovn, at(11, 9, 30)) == "regular"
    assert orders.session_at(aapl, ovn, at(11, 16, 0)) == "extended"
    assert orders.session_at(aapl, ovn, at(11, 21, 0)) is None            # Friday night: no overnight
    assert orders.session_at(aapl, ovn, at(13, 21, 0)) == "overnight"     # Sunday night, before Monday
    rules = [{"instrument-types": ["Equity Option"]}]
    monkeypatch.setattr(orders, "_sessions", {
        "XSP": {"aggregated-trading-sessions": [
            {"identifier": "Overnight", "opens-at": z(10, 16, 15), "closes-at": z(11, 16, 15), "eligibility-rules": rules},
            {"identifier": "Regular", "opens-at": z(11, 9, 30), "closes-at": z(11, 16, 15), "eligibility-rules": rules}]},
        "SOFI": {"aggregated-trading-sessions": None}})
    xsp = orders.Instrument("Equity Option", "XSP   261214C00700000")
    xsp.underlying = "XSP"
    sofi_opt = orders.Instrument("Equity Option", "SOFI  261218C00030000")
    sofi_opt.underlying = "SOFI"
    assert orders.session_at(xsp, ["regular", "overnight"], at(11, 3, 0)) == "overnight"
    assert orders.session_at(xsp, ["regular", "overnight"], at(11, 10, 0)) == "regular"  # (regular first)
    assert orders.session_at(xsp, ["regular", "overnight"], at(11, 16, 20)) is None
    assert orders.session_at(sofi_opt, ["regular"], at(11, 10, 0)) == "regular"  # none listed: the stock regular session
    assert orders.session_at(sofi_opt, ["regular"], at(11, 8, 30)) is None
    assert orders.session_at(orders.Instrument("Future", "/MESZ6"), None, at(12, 3, 0)) == "regular"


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



# ---- the panel ----
FAR = "2099-01-16"


def occ(root, cp, k):
    return f"{root:<6}990116{cp}{int(k * 1000):08d}"


def spy_chain(strikes=range(500, 580), utype="Equity", und="SPY", dates=(FAR, "2099-02-20")):
    """A stock's chain: two expirations, a strike per dollar."""
    def exp(d):
        return {"date": d, "root": und, "underlying": und, "underlying_type": utype, "settlement": "PM", "stops": None,
                "ticks": [(None, Decimal("0.01"))],
                "strikes": [{"strike": Decimal(k), "call": occ(und, "C", k), "put": occ(und, "P", k),
                             "call_streamer": f".{und}990116C{k}", "put_streamer": f".{und}990116P{k}"} for k in strikes]}
    return {"underlying": und, "kind": "Equity Option", "hidden": 0, "expirations": [exp(d) for d in dates]}


@pytest.fixture
def opened(monkeypatch):
    """open(chain or None, state) -> (panel, hub): an options panel whose chain loads come from chains[symbol] (none: no options); closed again before the fakes go."""
    chains, made = {}, []
    monkeypatch.setattr(O.Options, "keep_chain", lambda self: None)

    def chain(sym):
        if chains.get(sym) is None:
            raise LookupError(f"no options for {sym}")
        return chains[sym]
    monkeypatch.setattr(orders, "chain", chain)

    def open_(ch=None, state=None, **more):
        chains.update(more)
        if ch is not None:
            chains[ch["underlying"]] = ch
        p, hub = panel("options", state or {"symbol": ch["underlying"] if ch else "SPY"})
        made.append(p)
        loaded(p)
        return p, hub
    open_.chains = chains
    yield open_
    for p in made:
        p.closed = True


def loaded(p):
    """Until the panel's chain load has come back."""
    seq = p.loads
    for _ in range(50):
        settle(p, 1)
        if p.box.picked is None and p.loads == seq:
            break
    p.show()


def see(p, first, count, page="a"):
    p.dispatch({"op": "ev", "ev": "see", "c": page, "gen": p.gen, "first": first, "count": count})


def reported(hub):
    return [m["state"] for m in hub.sent("state")]


def test_a_contract_from_the_group_stays_that_contract(opened, monkeypatch):
    def no_instrument(s):
        raise LookupError(s)
    monkeypatch.setattr(orders, "instrument", no_instrument)
    ch = {"underlying": "/MCL", "kind": "Future Option", "hidden": 0,
          "expirations": [{"date": FAR, "root": "MCO", "stops": None, "strikes": [], "underlying": "/MCLF7",
                           "underlying_type": "Future", "settlement": "PM", "ticks": [(None, Decimal("0.01"))]}]}
    p, hub = opened(state={"symbol": "/MCLF7"}, **{"/MCLF7": ch})
    assert p.symbol == "/MCL" and p.parts["box:box"]["symbol"] == "/MCL" and p.parts["title"] == "/MCL"  # the chain of the product
    assert reported(hub)[-1]["symbol"] == "/MCLF7"  # not /MCL: that would switch the group to the front contract


def test_a_symbol_without_options_empties_the_chain(opened):
    p, hub = opened(spy_chain())
    see(p, 0, 5)
    assert hub.sent("quotes")[-1]["want"]["equity"] == ["SPY"] and len(p.parts["chain"]["strikes"]) == 80
    p.quotes, p.selected = {"SPY": {}}, ".SPY990116C600"
    p.dispatch({"op": "set", "symbol": "/MBT"})  # from the group
    loaded(p)
    assert (p.chain, p.symbol, p.selected, p.quotes) == (None, "/MBT", None, {})
    assert reported(hub)[-1] == {"symbol": "/MBT"}
    assert p.parts["chain"]["strikes"] == [] and p.parts["chain"]["empty"] == "no options"
    assert p.parts["quotes"]["rows"] == {} and p.parts["exps"] == {"choices": [], "value": None}
    assert hub.sent("quotes")[-1]["want"] == {}  # the old chain's quotes no longer asked for
    assert p.parts["box:box"]["symbol"] == "/MBT" and p.parts["title"] == "/MBT"


def test_the_strikes_go_once_and_only_those_on_screen_are_quoted(opened):
    p, hub = opened(spy_chain())
    ch = p.parts["chain"]
    assert [s[0] for s in ch["strikes"][:3]] == ["579", "578", "577"] and ch["strikes"][-1][0] == "500"  # the largest first
    assert ch["strikes"][0][1:] == [".SPY990116C579", ".SPY990116P579"]  # each side's link symbol
    assert p.parts["exps"]["value"] == f"{FAR} SPY" and p.parts["exps"]["choices"][0][1].startswith("SPY 01/16 Fri ")
    want = hub.sent("quotes")[-1]["want"]  # price unknown yet, nothing on a screen: the middle strikes
    assert want["equity"] == ["SPY"] and len(want["equity-option"]) == 40 and occ("SPY", "C", 540) in want["equity-option"]
    see(p, 30, 3)  # a page shows 549, 548, 547
    want = hub.sent("quotes")[-1]["want"]
    assert want == {"equity": ["SPY"], "equity-option": [occ("SPY", cp, k) for k in (549, 548, 547) for cp in "CP"]}
    see(p, 10, 2, page="b")  # another page, elsewhere: both are quoted
    assert hub.sent("quotes")[-1]["want"]["equity-option"] == [occ("SPY", cp, k) for k in (569, 568, 549, 548, 547) for cp in "CP"]
    n = len(hub.sent("quotes"))
    see(p, 10, 2, page="b")  # said again (every few seconds): nothing new is asked
    assert len(hub.sent("quotes")) == n
    p.seen["a"] = (30, 3, time.time() - O.SEEN_KEEP - 1)  # a page not heard from: its strikes go
    p.show()
    assert hub.sent("quotes")[-1]["want"]["equity-option"] == [occ("SPY", cp, k) for k in (569, 568) for cp in "CP"]
    p.dispatch({"op": "ev", "ev": "see", "c": "c", "gen": p.gen - 1, "first": 0, "count": 50})  # of a list before this one
    assert "c" not in p.seen


def test_cells_spot_line_and_shading(opened):
    p, hub = opened(spy_chain())
    see(p, 30, 3)
    q = {"bid": "1.5", "ask": "1.6", "volume": 12, "open-interest": 0, "volatility": "0.2"}
    p.dispatch({"op": "quotes", "items": {"SPY": {"mark": "548", "last": "547.9"}, occ("SPY", "C", 549): q,
                                          occ("SPY", "P", 549): {**q, "bid": "0"}, occ("SPY", "C", 548): None}})
    p.show()
    v = p.parts["quotes"]
    assert (v["spot"], v["atm"], v["eq"], v["itm"], v["dim"], v["stale"]) == ("548.00", 31, True, True, False, False)
    pt = O.pt_text(O.touch_prob(Decimal(548), Decimal(549), Decimal("0.2"), (O.expires_at(p.expiration()) - datetime.now(timezone.utc)).total_seconds() / O.YEAR_S))
    assert v["rows"]["549"] == ["12", "0", pt, "1.50", "1.60", "-", "1.60", pt, "0", "12"]  # calls: vol oi P(T) bid ask; puts mirrored
    assert v["rows"]["548"] == ["-"] * 10 and list(v["rows"]) == ["549", "548", "547"]
    p.quotes["SPY"] = {"mark": "548.5"}
    p.show()
    v = p.parts["quotes"]
    assert (v["spot"], v["atm"], v["eq"]) == ("548.50", 31, False)  # the line between 549 and 548
    p.got[occ("SPY", "C", 549)] = time.time() - 10  # a quote from before it was scrolled away: dim until its next
    p.show()
    assert p.parts["quotes"]["rows"]["549"][-1] == 1 and len(p.parts["quotes"]["rows"]["549"]) == 11
    p.ok_at = time.time() - 10  # no quotes for LATE s: everything dim
    p.tick()
    assert p.parts["quotes"]["stale"] and p.parts["quotes"]["dim"]


def test_an_index_not_calculated_takes_the_implied_price_from_the_strikes_next_to_it(opened, monkeypatch):
    class Cal:
        def session_at(self, t):
            return None
    monkeypatch.setattr(O.market, "Calendar", lambda *a: Cal())
    monkeypatch.setattr(O.market, "load_holidays", lambda tok: {})
    monkeypatch.setattr(O.market, "index_type", lambda s: "stock")
    monkeypatch.setattr(O, "access_token", lambda: "t")
    p, hub = opened(spy_chain(range(7200, 7260, 10), "Index", "SPX"))
    assert hub.sent("quotes")[-1]["want"]["index"] == ["SPX"]
    p.dispatch({"op": "quotes", "items": {"SPX": {"mark": "7253.2"}}})
    p.show()
    v = p.parts["quotes"]
    assert (v["spot"], v["atm"], v["itm"], v["dim"]) == ("7253.20", 0, False, True)  # its old value: dim, no shading from it
    want = hub.sent("quotes")[-1]["want"]["equity-option"]  # the strikes next to the price, on no screen
    assert want == [occ("SPX", cp, k) for k in (7250,) for cp in "CP"]
    p.dispatch({"op": "quotes", "items": {occ("SPX", "C", 7250): {"bid": "16.6", "ask": "16.8"},
                                          occ("SPX", "P", 7250): {"bid": "54.9", "ask": "55.1"}}})
    p.show()
    v = p.parts["quotes"]
    assert (v["spot"], v["atm"], v["itm"], v["dim"]) == ("~7211.70", 4, True, False)
    assert list(v["rows"]) == ["7220", "7210"]  # the strikes next to the price now
    assert hub.sent("quotes")[-1]["want"]["equity-option"] == [occ("SPX", cp, k) for k in (7220, 7210) for cp in "CP"]


def test_a_click_sends_the_option_to_the_group_and_the_free_trade_panels(opened):
    p, hub = opened(spy_chain())
    p.dispatch({"op": "ev", "ev": "opt", "s": ".SPY990116C549"})
    assert p.selected == ".SPY990116C549"
    assert reported(hub)[-1] == {"symbol": ".SPY990116C549", "expiration": f"{FAR} SPY"}  # the group takes it
    m = hub.sent("link_symbol")[-1]
    assert (m["symbol"], m["sync"], m["trade"], m["free"]) == (".SPY990116C549", False, True, True)
    n = len(hub.sent("link_symbol"))
    p.dispatch({"op": "ev", "ev": "opt", "s": ".SPY990116C999"})  # not of this chain (a page behind): nothing
    assert len(hub.sent("link_symbol")) == n


def test_an_option_from_the_group_opens_its_chain_selected(opened, monkeypatch):
    opt = orders.Instrument("Equity Option", occ("SPY", "P", 520), streamer=".SPY990116P520")
    opt.underlying, opt.expiration = "SPY", "2099-02-20 SPY"
    monkeypatch.setattr(orders, "instrument", lambda s: opt)
    p, hub = opened(spy_chain())
    gen = p.gen
    p.dispatch({"op": "set", "symbol": ".SPY990116P520"})
    loaded(p)
    assert (p.exp, p.selected) == ("2099-02-20 SPY", ".SPY990116P520") and p.gen > gen  # a new list: the page centers it
    assert reported(hub)[-1] == {"symbol": ".SPY990116P520", "expiration": "2099-02-20 SPY"}
    assert p.parts["exps"]["value"] == "2099-02-20 SPY" and p.parts["box:box"]["symbol"] == "SPY"


def test_an_expiration_picked(opened):
    p, hub = opened(spy_chain())
    see(p, 0, 5)
    gen = p.gen
    p.dispatch({"op": "ev", "ev": "exp", "key": "2099-02-20 SPY"})
    assert p.exp == "2099-02-20 SPY" and reported(hub)[-1] == {"expiration": "2099-02-20 SPY"}
    assert p.parts["chain"]["gen"] == p.gen == gen + 1 and p.seen == {}  # the pages say again what they show
    p.dispatch({"op": "ev", "ev": "exp", "key": "2000-01-01 SPY"})  # none such
    assert p.exp == "2099-02-20 SPY"


def test_a_chain_read_again_keeps_the_rows_on_screen(opened):
    p, hub = opened(spy_chain())
    see(p, 30, 3)  # 549, 548, 547
    gen = p.gen
    p.renew_chain(spy_chain(range(500, 584)))  # four strikes listed above
    p.show()
    assert p.gen == gen and p.seen["a"][:2] == (34, 3) and len(p.parts["chain"]["strikes"]) == 84
    assert hub.sent("quotes")[-1]["want"]["equity-option"] == [occ("SPY", cp, k) for k in (549, 548, 547) for cp in "CP"]


def test_a_failed_load_says_so_under_the_box(opened, monkeypatch):
    p, hub = opened(spy_chain())

    def bad(sym):
        raise ValueError("bad symbol")
    monkeypatch.setattr(orders, "chain", bad)
    p.dispatch({"op": "ev", "ev": "pick", "box": "box", "text": "zz"})
    loaded(p)
    assert hub.emitted("boxfail")[-1]["text"] == "ZZ: bad symbol" and p.symbol == "SPY"  # the chain shown stays


def test_columns_and_sizes():
    c = O.columns()
    assert c["names"] == ["vol", "oi", "P(T)", "bid", "ask", "strike", "bid", "ask", "P(T)", "oi", "vol"]
    assert sum(c["start"]) + 10 == 74 and c["maxes"] == [6, 6, 4, 10, 10, 10, 10, 10, 4, 6, 6]  # a new panel: 74 chars
    assert O.Options.CELLS == (11, 14) and O.Options.LEAST == (11, 7)
    assert (11 * 49 - 8 - 8) // 7 == 74  # 11 cells hold them in full


# ---- the page ----
pytest.importorskip("playwright.sync_api")


def wait(cond, s=4.0):
    end = time.time() + s
    while time.time() < end:
        v = cond()
        if v:
            return v
        time.sleep(0.03)
    return cond()


def drawn(page, wid):
    """The chain as the page draws it: [header texts, [each row's texts (a price line: [])], the spot button's text]."""
    return page.evaluate(f"""(p => [[...p.querySelectorAll('.orow.head span')].map(s => s.textContent),
        [...p.querySelectorAll('.obody > .orow')].map(r => [...r.querySelectorAll('span')].map(s => s.textContent)),
        p.querySelector('.spot')?.textContent])(document.querySelector('.panel[data-id="{wid}"]'))""")


def test_the_page_draws_the_chain_and_says_which_strikes_it_shows(tmp_path, monkeypatch):
    ch = spy_chain()
    monkeypatch.setattr(orders, "chain", lambda sym: ch)
    with running(tmp_path, monkeypatch) as (hub, url):
        asked = []
        fetch = hub.books.rest.fetch
        hub.books.rest.fetch = lambda pairs: asked.append([s for _, s in pairs]) or fetch(pairs)
        hub.quotes = {"SPY": {"mark": "540.4", "last": "540.4"}}
        for k in range(500, 580):
            hub.quotes[occ("SPY", "C", k)] = {"bid": "1.5", "ask": "1.6", "volume": k, "open-interest": 7, "volatility": "0.2"}
            hub.quotes[occ("SPY", "P", k)] = {"bid": "2.5", "ask": "2.6", "volume": 3, "open-interest": 0, "volatility": "0.2"}
        wid = hub.open("options", front=True)
        p = hub.panels[wid]
        try:
            with browser_page(url) as page:
                sel = f'.panel[data-id="{wid}"]'
                page.wait_for_selector(f"{sel} .orow.head")
                assert wait(lambda: (d := drawn(page, wid))[2] == "540.40" and any(r and r[0] != "-" for r in d[1]))
                assert page.evaluate(f"(r => [r.width, r.height])(document.querySelector('{sel}').getBoundingClientRect())") == [539, 420]  # 11 x 14 cells
                assert page.evaluate(f"document.querySelector('{sel} .w-contract').getBoundingClientRect().width") == 170
                assert page.evaluate(f"document.querySelector('{sel} .w-contract .val').textContent").startswith("SPY 01/16 Fri ")
                head, rows, spot = drawn(page, wid)
                assert head == ["vol", "oi", "P(T)", "bid", "ask", "strike", "bid", "ask", "P(T)", "oi", "vol"]
                strikes = [int(r[5]) for r in rows if r]
                assert strikes == sorted(strikes, reverse=True) and len(strikes) >= 17  # the largest at the top
                line = rows.index([])  # the price line: between 541 and 540, in the middle of the list (it opens centered on it)
                assert (int(rows[line - 1][5]), int(rows[line + 1][5])) == (541, 540) and abs(line - len(rows) / 2) <= 1.5
                pt = wait(lambda: (r := drawn(page, wid)[1][line - 1])[2] != "-" and r[2])
                assert drawn(page, wid)[1][line - 1] == ["541", "7", pt, "1.50", "1.60", "541", "2.50", "2.60", pt, "0", "3"]  # both sides' values
                # only the strikes on screen (and the underlying) are quoted
                on = lambda: sorted(["SPY"] + [occ("SPY", cp, int(r[5])) for r in drawn(page, wid)[1] if r for cp in "CP"])
                assert wait(lambda: sorted(s for ss in p.link.quoted.values() for s in ss) == on())
                asked.clear()
                assert wait(lambda: len(asked) >= 2) and all(sorted(a) == on() for a in asked[-2:])
                # the columns line up: each call cell ends where the header's does, the strike is centered between the sides
                xs = page.evaluate(f"""[...document.querySelectorAll('{sel} .orow.head span')].map(s => s.getBoundingClientRect()).map(r => [r.left, r.right])""")
                left = page.evaluate(f"document.querySelector('{sel} .main').getBoundingClientRect().left")
                assert [round(a - left, 1) for a, b in xs] == [4, 53, 102, 137, 186, 231.5, 298, 347, 396, 431, 480]
                assert round(xs[-1][1] - left) == 4 + 74 * 7  # 74 chars in full
                # in the money: calls under the line, puts over it
                itm = page.evaluate(f"""[...document.querySelectorAll('{sel} .obody > .orow:not(.price)')].map(r => [r.dataset.k, r.querySelector('.call').classList.contains('itm'), r.querySelector('.put').classList.contains('itm')])""")
                assert all((c, pu) == (int(k) < 540.4, int(k) > 540.4) for k, c, pu in itm)
                # scrolled: other strikes, and those are quoted instead
                top = strikes[0]
                page.locator(f"{sel} .main").hover(position={"x": 100, "y": 100})
                page.mouse.wheel(0, 18 * 10)
                assert wait(lambda: [int(r[5]) for r in drawn(page, wid)[1] if r][0] in (top - 10, top - 9))  # (whole rows: the drawn row follows the fingers up to a row behind)
                assert drawn(page, wid)[2] == "540.40"  # the price button stays, at the top edge
                assert page.evaluate(f"(e => e.getBoundingClientRect().top - e.parentElement.getBoundingClientRect().top)(document.querySelector('{sel} .spot'))") == 1
                assert wait(lambda: sorted(s for ss in p.link.quoted.values() for s in ss) == on())
                assert occ("SPY", "C", top) not in p.link.quoted["equity-option"]
                page.locator(f"{sel} .spot").click()  # centered on the price again
                assert wait(lambda: [int(r[5]) for r in drawn(page, wid)[1] if r][0] == top)
                # a call clicked: the option goes to the link group and the trade panels
                page.locator(f'{sel} .side.call[data-s=".SPY990116C541"]').click()
                assert wait(lambda: hub.widgets[wid].state.get("symbol") == ".SPY990116C541")
                # another expiration from the contract box
                page.locator(f"{sel} .w-contract").click()
                page.locator("#pop .drop > div").nth(1).click()
                assert wait(lambda: hub.widgets[wid].state.get("expiration") == "2099-02-20 SPY")
                assert wait(lambda: page.evaluate(f"document.querySelector('{sel} .w-contract .val').textContent").startswith("SPY 02/20 "))
                assert not page.errors
        finally:
            p.post({"op": "close"})
            p.proc.wait(5)  # (its threads end before the fakes go)
            time.sleep(1.1)


def test_the_list_is_centered_once_more_when_an_estimated_price_is_settled(tmp_path, monkeypatch):
    """An index that isn't calculated: the list opens on its old value, and is centered once more on the options' implied price when the strikes next to it are quoted (the panel's "settled"); nothing moves it after that, nor once the user has scrolled."""
    ch = spy_chain()
    monkeypatch.setattr(orders, "chain", lambda sym: ch)
    with running(tmp_path, monkeypatch) as (hub, url):
        hub.quotes = {"SPY": {"mark": "540.4", "last": "540.4"}}
        wid = hub.open("options", front=True)
        p = hub.panels[wid]
        at = [Decimal("520.4"), "old"]
        p.spot = lambda e: tuple(at)
        try:
            with browser_page(url) as page:
                sel = f'.panel[data-id="{wid}"]'

                def line():
                    """(the strike over the price line, how far the line is from the middle of the rows drawn)"""
                    rows = drawn(page, wid)[1]
                    if [] not in rows:
                        return None, 99
                    i = rows.index([])
                    return int(rows[i - 1][5]), abs(i - len(rows) / 2)

                def centered(strike):
                    return wait(lambda: line()[0] == strike and line()[1] <= 1.5)

                def stays(text):
                    assert wait(lambda: drawn(page, wid)[2] == text)
                    page.wait_for_timeout(400)
                    return line()[0] is None or line()[1] > 1.5
                assert centered(521) and p.parts["quotes"]["settled"] is False  # the old value: somewhere to start
                at[:] = [Decimal("560.4"), "implied"]
                assert stays("~560.40") and p.parts["quotes"]["settled"] is False  # an estimate from strikes far away (those next to it not quoted): not yet
                for k in (560, 561):
                    hub.quotes[occ("SPY", "C", k)] = hub.quotes[occ("SPY", "P", k)] = {"bid": "1.5", "ask": "1.6"}
                assert centered(561) and p.parts["quotes"]["settled"] is True  # the strikes next to it are quoted: centered once more
                at[0] = Decimal("540.4")
                for k in (540, 541):
                    hub.quotes[occ("SPY", "C", k)] = hub.quotes[occ("SPY", "P", k)] = {"bid": "1.5", "ask": "1.6"}
                assert stays("~540.40")                    # and that is all: the line moves, the rows stay
                page.locator(f"{sel} .spot").click()       # the price button: there, once
                assert centered(541)
                at[0] = Decimal("520.4")
                assert stays("~520.40")
                assert not page.errors
        finally:
            p.closed = True
            time.sleep(0.3)
