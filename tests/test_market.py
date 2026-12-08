from datetime import date, datetime

from kurumi_trade.market import FUT_ROOT, NY, Calendar, future_hours, future_product, price_decimals

HOL = {"equity": {"market-holidays": ["2026-12-25"], "market-half-days": ["2026-12-24"]},
       "cme": {"market-holidays": ["2026-12-25"], "market-half-days": ["2026-12-24"]}}


def ms(y, mo, d, h, mi):
    return int(datetime(y, mo, d, h, mi, tzinfo=NY).timestamp() * 1000)


def test_equity_sessions():
    c = Calendar("equity", HOL)
    assert c.sessions(date(2026, 12, 7)) == ((ms(2026, 12, 6, 20, 0), ms(2026, 12, 7, 20, 0)),)
    assert c.sessions(date(2026, 12, 25)) == ()                    # holiday
    assert c.sessions(date(2026, 12, 26)) == ()                    # Saturday
    assert c.sessions(date(2026, 12, 24))[0][1] == ms(2026, 12, 24, 17, 0)  # half day
    assert c.regular(date(2026, 12, 24)) == (ms(2026, 12, 24, 9, 30), ms(2026, 12, 24, 13, 0))


def test_future_daily_break():
    c = Calendar("future", HOL, future_hours("/ESZ26:XCME"))
    assert c.known and c.in_session(ms(2026, 12, 7, 16, 59), 1)
    assert not c.in_session(ms(2026, 12, 7, 17, 30), 1)
    assert c.in_session(ms(2026, 12, 7, 18, 0), 1)
    assert c.in_session(ms(2026, 12, 6, 18, 0), 1) and not c.in_session(ms(2026, 12, 6, 17, 0), 1)  # Sunday open
    assert not c.in_session(ms(2026, 12, 24, 13, 30), 1)  # half day: until 13:00


def test_grain_and_livestock_breaks():
    zc = Calendar("future", HOL, future_hours("/ZCH27:XCBT"))
    assert zc.in_session(ms(2026, 12, 7, 8, 44), 1) and not zc.in_session(ms(2026, 12, 7, 9, 0), 1)  # 07:45-08:30 CT
    assert zc.in_session(ms(2026, 12, 7, 9, 30), 1) and not zc.in_session(ms(2026, 12, 7, 14, 20), 1)
    assert not zc.in_session(ms(2026, 12, 7, 17, 0), 1) and zc.in_session(ms(2026, 12, 7, 20, 0), 1)
    le = Calendar("future", HOL, future_hours("/LEG27"))
    assert le.in_session(ms(2026, 12, 7, 10, 0), 1) and not le.in_session(ms(2026, 12, 7, 15, 0), 1)
    assert not le.in_session(ms(2026, 12, 7, 22, 0), 1)


def test_unknown_future_hours_never_in_session():
    for sym in ("/BTCZ26:XCME", "/MZCH27"):
        c = Calendar("future", HOL, future_hours(sym))
        assert not c.known and not c.in_session(ms(2026, 12, 7, 11, 0), 1)
    assert future_product("./ESZ6 E2AZ6 6800C") == "ES" and future_product("/ES") == "ES"


def test_crypto_always_open():
    assert Calendar("crypto", HOL).in_session(ms(2026, 12, 25, 3, 0), 1)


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
    xsp = Calendar("option", {"equity": hol, "cme": hol}, ("20:15", 1, "17:00"))
    assert plain.session_at(ms("2026-12-07T22:00")) is None
    s, e = xsp.session_at(ms("2026-12-07T22:00"))  # Monday night: Tuesday's session
    assert (s, e) == (ms("2026-12-07T20:15"), ms("2026-12-08T17:00"))
    assert xsp.session_at(ms("2026-12-08T18:00")) is None              # the 17:00-20:15 gap
    assert xsp.sessions(date(2026, 12, 14))[0][0] == ms("2026-12-13T20:15")  # Monday's opens Sunday night
    assert xsp.sessions(date(2026, 12, 25)) == ()                       # holiday
