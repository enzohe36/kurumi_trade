from datetime import date, datetime

from kurumi_trade import hours, market
from kurumi_trade.market import FUT_ROOT, NY, Calendar, future_product, price_decimals

HOL = {"equity": {"market-holidays": ["2026-12-25"], "market-half-days": ["2026-12-24"]},
       "cme": {"market-holidays": ["2026-12-25"], "market-half-days": ["2026-12-24"]}}


def ms(y, mo, d, h, mi):
    return int(datetime(y, mo, d, h, mi, tzinfo=NY).timestamp() * 1000)


def test_equity_sessions():
    c = Calendar("equity", HOL)
    assert c.sessions(date(2026, 12, 7)) == ((ms(2026, 12, 6, 20, 0), ms(2026, 12, 7, 20, 0)),)
    assert c.sessions(date(2026, 12, 25)) == ()                    # holiday
    assert c.sessions(date(2026, 12, 26)) == ((ms(2026, 12, 25, 20, 0), ms(2026, 12, 26, 20, 0)),)  # Saturday: the weekend session
    assert c.sessions(date(2026, 12, 24))[0][1] == ms(2026, 12, 24, 17, 0)  # half day
    assert c.regular(date(2026, 12, 24)) == (ms(2026, 12, 24, 9, 30), ms(2026, 12, 24, 13, 0))


# 2026: Labor Day 9/7 (stock holiday, CME half day), Christmas (both closed), 12/24 (both half), Juneteenth 6/19 (stock holiday, CME half day)
DAYS = {"equity": {"market-holidays": ["2026-09-07", "2026-06-19", "2026-12-25"], "market-half-days": ["2026-12-24"]},
        "cme": {"market-holidays": ["2026-12-25"], "market-half-days": ["2026-09-07", "2026-06-19", "2026-12-24"]}}


def blocks(row, d, kind="future"):
    return Calendar(kind, DAYS, row).sessions(d)


def test_date_types():
    c, f = Calendar("equity", DAYS), Calendar("future", DAYS, "fut_eqrates")
    assert [c.day_type(date(2026, 12, x)) for x in (7, 24, 25, 26)] == ["trading", "half", "closed", None]
    assert c.day_type(date(2026, 9, 7)) == "holiday" and f.day_type(date(2026, 9, 7)) == "holiday"
    assert f.day_type(date(2026, 12, 24)) == "half" and f.day_type(date(2026, 12, 25)) == "closed"


def test_every_row_on_a_trading_day():
    d, ret = date(2026, 12, 8), lambda *b: tuple((ms(2026, 12, 8 - k, h, m), ms(2026, 12, 8, h2, m2)) for k, h, m, h2, m2 in b)
    want = {"stock": ret((1, 20, 0, 20, 0)), "opt_1600": ret((0, 9, 30, 16, 0)), "opt_1615": ret((0, 9, 30, 16, 15)),
            "opt_extended": ret((0, 7, 30, 9, 25), (0, 9, 30, 16, 15)),
            "opt_overnight": ret((1, 20, 15, 9, 25), (0, 9, 30, 17, 0)), "stock_index": ret((0, 9, 30, 16, 5)),
            "vol_index": ret((0, 3, 15, 9, 25), (0, 9, 30, 16, 15)), "vol_index_day": ret((0, 9, 30, 16, 15)),
            "cur_index": ret((0, 8, 0, 17, 15)),
            "fut_eqrates": ret((1, 18, 0, 17, 0)), "fut_vix": ret((1, 18, 0, 17, 0)),
            "fut_energy_metals": ret((1, 18, 0, 17, 0)), "fut_fx": ret((1, 18, 0, 17, 0)),
            "fut_grains": ret((1, 20, 0, 8, 45), (0, 9, 30, 14, 20)), "fut_livestock": ret((0, 9, 30, 14, 5))}
    assert set(want) | {"fut_247", "crypto"} == set(hours.HOURS)
    for row, b in want.items():
        assert blocks(row, d) == b, row


def test_half_days_and_holidays_end_each_row():
    ends = lambda row, d: [e for _, e in blocks(row, d)][-1:] or None
    half = date(2026, 12, 24)
    assert ends("stock", half) == [ms(2026, 12, 24, 17, 0)] and ends("opt_1600", half) == [ms(2026, 12, 24, 13, 0)]
    assert ends("opt_extended", half) == [ms(2026, 12, 24, 13, 15)] and ends("cur_index", half) == [ms(2026, 12, 24, 14, 15)]
    assert ends("fut_eqrates", half) == [ms(2026, 12, 24, 13, 15)] and ends("fut_fx", half) == [ms(2026, 12, 24, 13, 45)]  # (12/24: an hour before the other half day's 14:45, tests/test_hours.py)
    assert ends("fut_grains", half) == [ms(2026, 12, 24, 13, 5)] and ends("fut_livestock", half) == [ms(2026, 12, 24, 13, 15)]
    hol = date(2026, 9, 7)
    assert blocks("opt_overnight", hol) == ((ms(2026, 9, 6, 20, 15), ms(2026, 9, 7, 11, 30)),)
    assert blocks("vol_index", hol) == ((ms(2026, 9, 7, 3, 15), ms(2026, 9, 7, 11, 30)),)
    assert ends("fut_eqrates", hol) == [ms(2026, 9, 7, 13, 0)] and ends("fut_vix", hol) == [ms(2026, 9, 7, 11, 30)]
    assert ends("fut_energy_metals", hol) == [ms(2026, 9, 7, 14, 30)] and ends("fut_fx", hol) == [ms(2026, 9, 7, 17, 0)]
    for row in ("stock", "opt_1615", "stock_index", "cur_index", "fut_grains", "fut_livestock"):
        assert blocks(row, hol) == (), row
    for row in set(hours.HOURS) - {"fut_247", "crypto"}:  # closed: nothing at all (SPX options have no overnight session either)
        assert blocks(row, date(2026, 12, 25)) == (), row


def test_247_futures_and_coins():
    c = Calendar("future", DAYS, "fut_247")
    assert c.in_session(ms(2026, 12, 7, 16, 59), 1) and not c.in_session(ms(2026, 12, 7, 17, 0), 2)
    assert c.in_session(ms(2026, 12, 7, 17, 2), 1)
    assert c.in_session(ms(2026, 12, 12, 2, 59), 1) and not c.in_session(ms(2026, 12, 12, 3, 0), 120)  # Sat 3-5
    assert c.in_session(ms(2026, 12, 12, 5, 0), 1) and c.in_session(ms(2026, 12, 13, 12, 0), 1)  # Sunday
    assert c.in_session(ms(2026, 12, 25, 12, 0), 1)  # holidays too
    assert Calendar("crypto", DAYS).in_session(ms(2026, 12, 25, 3, 0), 1)


def test_nothing_after_the_contract_stops():
    c = Calendar("future", DAYS, "fut_eqrates", stop=ms(2026, 12, 18, 9, 30))
    assert c.in_session(ms(2026, 12, 18, 9, 29), 1) and not c.in_session(ms(2026, 12, 18, 9, 30), 1)
    assert c.session_at(ms(2026, 12, 18, 10, 0)) is None


def test_an_index_bar_outside_its_hours_is_dropped_only_as_a_copy_of_the_last_value():
    spx, vix, spy = Calendar("index", DAYS), Calendar("index", DAYS, "vol_index"), Calendar("equity", DAYS)
    at = lambda h, m: ms(2026, 12, 8, h, m)
    assert not spx.resent(at(16, 4), 1, (5, 5, 5, 5), 5)            # inside the hours (to 16:05): always kept
    assert spx.resent(at(16, 5), 1, (5, 5, 5, 5), 5) and spx.resent(at(17, 0), 5, (5, 5), 5)
    assert not spx.resent(at(16, 30), 1, (5, 5, 5, 5.1), 5)          # another value: a corrected close
    assert spx.resent(at(16, 30), 1, (5.1, 5.1, 5.1, 5.1), None)     # nothing to compare with
    assert not spx.resent(at(16, 0), 60, (5, 5, 5, 5), 5)            # an hourly bar that overlaps the hours
    assert not vix.resent(at(16, 14), 1, (5, 5, 5, 5), 5) and vix.resent(at(9, 26), 1, (5, 5, 5, 5), 5)  # (the 09:25 pause)
    assert not spy.resent(ms(2026, 12, 25, 12, 0), 1, (5, 5, 5, 5), 5)  # a trade is a trade, wherever


def test_rows_by_symbol(monkeypatch):
    items = {"CL": [{"future-product": {"market-sector": "Energy"}}], "ZC": [{"future-product": {"market-sector": "Agriculture"}}],
             "BTC": [{"future-product": {"market-sector": "Cryptocurrencies"}}], "XYZ": []}
    monkeypatch.setattr(market, "futures_contracts", lambda codes, access: {c: items.get(c, []) for c in codes})
    ft = lambda s: market.future_type(s, None)
    assert ft("/CLF27:XNYM") == "fut_energy_metals" and ft("./CLF7 LOF7 70C") == "fut_energy_metals"
    assert ft("/ZCH27") == "fut_grains" and ft("/BTCZ26") == "fut_247" and ft("/XYZZ6") == "fut_eqrates"
    assert ft("/VXF27") == "fut_vix" and ft("/LEG27") == "fut_livestock" and ft("/1OZG7") == "fut_247"
    assert market.index_type("VIX") == "vol_index" and market.index_type("XDE") == "cur_index"
    assert market.index_type("SPX") == "stock_index" and market.index_type("RVX") == "vol_index_day" and future_product("/ES") == "ES"
    assert market.contract_stop({"stops-trading-at": "2026-12-18T14:30:00.000+00:00",
                                 "expires-at": "2026-12-18T22:00:00.000+00:00"}) == ms(2026, 12, 18, 9, 30)


def test_option_rows(monkeypatch):
    from kurumi_trade import orders
    from kurumi_trade.api import ApiError
    from datetime import timezone
    got = {}
    klass = {"SPX": "Equity Index", "XND": "Equity Index", "XAU": "Equity", "SOFI": "Equity", "GDX": "Equity", "SPY": "Equity"}

    def request(method, path, access=None):
        sym = path.rsplit("/", 1)[1]
        if sym == "DOWN":
            raise ApiError(500, "no answer")
        if sym not in klass:
            raise ApiError(404, "not found")
        return {"data": {"market-time-instrument-collection": klass[sym]}}
    monkeypatch.setattr(orders, "sessions", lambda inst: got["s"])
    monkeypatch.setattr(orders, "request", request)
    monkeypatch.setattr(orders, "access_token", lambda: None)

    def row(under, sessions, close_utc):
        got["s"] = sessions
        inst = orders.Instrument("Equity Option", "X")
        inst.underlying, inst.stops = under, datetime(2026, 12, 18, *close_utc, tzinfo=timezone.utc)
        return orders.option_hours(inst)
    assert row("SPX", ["regular", "overnight"], (21, 0)) == "opt_overnight"
    assert row("AAPL", ["regular", "extended"], (21, 0)) == "opt_extended"
    assert row("SOFI", ["regular"], (21, 0)) == "opt_1600" and row("SPY", ["regular"], (21, 15)) == "opt_1615"
    assert row("SPX", ["regular"], (21, 0)) == "opt_1615" and row("XND", ["regular"], (21, 0)) == "opt_1615"  # tastytrade's "Equity Index": 16:00 is only its expiration day's stop
    assert row("XAU", ["regular"], (21, 0)) == "opt_1600"  # a PHLX index: "Equity"
    assert row("OSX", ["regular"], (21, 0)) == "opt_1600"  # its options listed, the index itself not
    assert row("DOWN", ["regular"], (21, 0)) == "opt_1615"  # no answer: the wider hours
    assert row("SOFI", None, (21, 0)) == "opt_1600"
    assert row("GDX", ["regular"], (18, 0)) == "opt_1600" and row("SPY", ["regular"], (18, 15)) == "opt_1615"  # half day


def test_fut_root_and_decimals():
    assert FUT_ROOT.match("/6JZ26:XCME").group(1) == "6J"
    assert FUT_ROOT.match("/NNQZ26:XCME").group(1) == "NNQ"
    assert price_decimals(123.4, 7, "future") == 7
    assert price_decimals(0.5, None, "equity") == 4
    assert price_decimals(50, None, "crypto") == 4



def test_earnings_mark_covers_the_last_session_before_the_report():
    from datetime import datetime
    from kurumi_trade.market import NY, Calendar, coming_regular_day, earnings_session
    hol = {"market-holidays": ["2026-12-25"], "market-half-days": ["2026-12-24"]}
    cal = Calendar("equity", {"equity": hol, "cme": hol})

    def ms(s):
        return datetime.fromisoformat(s).replace(tzinfo=NY).timestamp() * 1000
    assert str(coming_regular_day(cal, ms("2026-12-09T08:00"))) == "2026-12-09"  # before the open
    assert str(coming_regular_day(cal, ms("2026-12-09T15:59"))) == "2026-12-09"  # in the session
    assert str(coming_regular_day(cal, ms("2026-12-09T16:00"))) == "2026-12-10"  # after the close
    assert str(coming_regular_day(cal, ms("2026-12-11T18:00"))) == "2026-12-14"  # the weekend
    # AMC Wed Dec 9: from Tue's close through Wed's session
    amc = lambda t: earnings_session("2026-12-09", "AMC", cal, ms(t))
    assert not amc("2026-12-08T15:59") and amc("2026-12-08T16:00") and amc("2026-12-09T09:30")
    assert amc("2026-12-09T15:59") and not amc("2026-12-09T16:00")  # released: gone
    # BMO Thu Dec 10: the same Wednesday session
    bmo = lambda t: earnings_session("2026-12-10", "BMO", cal, ms(t))
    assert bmo("2026-12-08T20:00") and bmo("2026-12-09T12:00") and not bmo("2026-12-09T16:00")
    assert not bmo("2026-12-10T08:00")  # before the open, after the release
    # BMO Mon Dec 14: Friday's session; nothing over the weekend
    assert earnings_session("2026-12-14", "BMO", cal, ms("2026-12-11T12:00"))
    assert not earnings_session("2026-12-14", "BMO", cal, ms("2026-12-12T12:00"))
    # unknown time: both candidate sessions
    assert earnings_session("2026-12-10", None, cal, ms("2026-12-09T12:00"))
    assert earnings_session("2026-12-10", None, cal, ms("2026-12-10T12:00"))
    # AMC on Christmas Eve (half day, closes 13:00); BMO the day after Christmas -> the 24th
    assert earnings_session("2026-12-24", "AMC", cal, ms("2026-12-24T12:59"))
    assert not earnings_session("2026-12-24", "AMC", cal, ms("2026-12-24T13:00"))
    assert earnings_session("2026-12-28", "BMO", cal, ms("2026-12-24T10:00"))
    assert not earnings_session("2026-11-02", "AMC", cal, ms("2026-12-09T12:00"))  # the past report
    assert not earnings_session(None, None, cal, ms("2026-12-09T12:00"))


def test_option_calendar_with_overnight_hours():
    from datetime import date, datetime
    from kurumi_trade.market import NY, Calendar
    hol = {"market-holidays": ["2026-12-25"], "market-half-days": []}
    ms = lambda s: datetime.fromisoformat(s).replace(tzinfo=NY).timestamp() * 1000
    plain = Calendar("option", {"equity": hol, "cme": hol})
    xsp = Calendar("option", {"equity": hol, "cme": hol}, "opt_overnight")
    assert plain.session_at(ms("2026-12-07T22:00")) is None
    s, e = xsp.session_at(ms("2026-12-07T22:00"))  # Monday night: Tuesday's session
    assert (s, e) == (ms("2026-12-07T20:15"), ms("2026-12-08T09:25"))
    assert xsp.session_at(ms("2026-12-08T18:00")) is None              # the 17:00-20:15 gap
    assert xsp.session_at(ms("2026-12-08T09:27")) is None              # the 09:25-09:30 pause
    assert xsp.sessions(date(2026, 12, 14))[0][0] == ms("2026-12-13T20:15")  # Monday's opens Sunday night
    assert xsp.sessions(date(2026, 12, 25)) == ()                       # closed
