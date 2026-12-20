"""The trading hours table (hours.py) on real dates: one per exception, as CME's and the exchanges' schedules had them (checked 12/2026)."""
from datetime import date, datetime

from kurumi_trade import hours
from kurumi_trade.market import NY, Calendar

# tastytrade's two calendars, the dates used here: Good Friday 2026 (CME open for the jobs report), Juneteenth and July 3 2026 (Fridays), Labor Day, Thanksgiving and the day after, 12/24, Christmas, New Year's, Independence Day 2027 (observed Monday 7/5)
DAYS = {"equity": {"market-holidays": ["2025-12-25", "2026-01-01", "2026-04-03", "2026-06-19", "2026-07-03", "2026-09-07", "2026-11-26",
                                       "2026-12-25", "2027-01-01", "2027-07-05"],
                   "market-half-days": ["2025-12-24", "2026-11-27", "2026-12-24"]},
        "cme": {"market-holidays": ["2025-12-25", "2026-01-01", "2026-12-25", "2027-01-01"],
                "market-half-days": ["2025-12-24", "2026-04-03", "2026-06-19", "2026-07-03", "2026-09-07", "2026-11-26", "2026-11-27",
                                     "2026-12-24", "2027-07-05"]}}
KIND = {"stock": "equity", "crypto": "crypto"}


def cal(row):
    kind = KIND.get(row) or ("future" if row.startswith("fut_") else "index" if row.endswith(("_index", "_index_day")) else "option")
    return Calendar(kind, DAYS, row)


def on(row, day):
    """The row's blocks on a date, readable: ["12/23 18:00-12/24 13:45"]."""
    f = lambda t: datetime.fromtimestamp(t / 1000, NY).strftime("%m/%d %H:%M")
    return [f"{f(s)}-{f(e)}" for s, e in cal(row).sessions(date.fromisoformat(day))]


def test_every_cell_reads_and_every_tag_is_one_the_dates_get():
    known = {"trading", "half", "holiday", "closed", "sat", "sun", "weekend", "any", "holiday:good_friday", "holiday:friday",
             "half:before_closed", "trading:after_major", "half:after_major"}
    for row, cells in hours.HOURS.items():
        assert set(cells) <= known, row
        for cell in cells.values():
            assert all(o < c <= 1440 and o >= -1440 for o, c in hours.parse(cell)), (row, cell)
    assert hours.parse("none") == () and hours.parse("20:00-8:45 9:30-14:20") == ((-240, 525), (570, 860))
    assert hours.parse("20:00-20:00") == ((-240, 1200),) and hours.parse("17:02-24:00") == ((1022, 1440),)
    assert set(hours.DEFAULT_HOURS.values()) | set(hours.INDEX_TYPE.values()) | set(hours.FUTURE_TYPE.values()) | set(hours.SECTOR_TYPE.values()) <= set(hours.HOURS)


def test_the_tags_of_a_date():
    f, e = cal("fut_fx"), cal("stock")
    t = lambda c, day: hours.tags(date.fromisoformat(day), c.day_type)
    assert t(f, "2026-12-08") == ["trading", "any"] and t(f, "2026-12-12") == ["sat", "weekend", "any"]
    assert t(f, "2026-12-13") == ["sun", "weekend", "any"] and t(f, "2026-12-25") == ["closed", "any"]
    assert t(f, "2026-12-24") == ["half:before_closed", "half", "any"] and t(e, "2026-12-24") == ["half:before_closed", "half", "any"]
    assert t(f, "2026-11-27") == ["half:after_major", "half", "any"]              # the day after Thanksgiving
    assert t(f, "2026-11-26") == ["holiday", "any"] and t(f, "2026-09-07") == ["holiday", "any"]
    assert t(f, "2026-06-19") == ["holiday:friday", "holiday", "any"]
    assert t(f, "2026-04-03") == ["holiday:good_friday", "holiday:friday", "holiday", "any"] == t(e, "2026-04-03")
    assert t(f, "2025-12-26") == ["trading:after_major", "trading", "any"]        # after Christmas
    assert t(f, "2027-07-06") == ["trading:after_major", "trading", "any"]        # after Independence Day (observed)
    assert t(f, "2026-09-08") == ["trading", "any"]                                # after Labor Day: an ordinary day
    assert t(f, "2026-12-28") == ["trading", "any"]                                # Monday after a Friday Christmas: the weekend in between


def test_energy_metals_and_fx_close_early_when_no_session_follows():
    for row in ("fut_energy_metals", "fut_fx"):
        assert on(row, "2026-11-27") == ["11/26 18:00-11/27 14:45"]               # the half day after Thanksgiving
        assert on(row, "2026-12-24") == ["12/23 18:00-12/24 13:45"]               # 12/24: an hour earlier
        assert on(row, "2025-12-24") == ["12/23 18:00-12/24 13:45"]
        assert on(row, "2026-06-19") == ["06/18 18:00-06/19 13:00"]               # a Friday holiday
        assert on(row, "2026-07-03") == ["07/02 18:00-07/03 13:00"]
    assert on("fut_energy_metals", "2026-09-07") == ["09/06 18:00-09/07 14:30"]   # a Monday holiday
    assert on("fut_fx", "2026-09-07") == ["09/06 18:00-09/07 17:00"]
    assert on("fut_eqrates", "2026-12-24") == ["12/23 18:00-12/24 13:15"] and on("fut_eqrates", "2026-06-19") == ["06/18 18:00-06/19 13:00"]
    assert on("fut_vix", "2026-06-19") == ["06/18 18:00-06/19 11:30"] and on("opt_overnight", "2026-06-19") == ["06/18 20:15-06/19 11:30"]


def test_good_friday_with_a_session():
    assert on("fut_eqrates", "2026-04-03") == ["04/02 18:00-04/03 11:15"] == on("fut_fx", "2026-04-03")
    assert on("fut_vix", "2026-04-03") == ["04/02 18:00-04/03 09:15"]
    for row in ("fut_energy_metals", "opt_overnight", "vol_index", "fut_grains", "fut_livestock", "stock", "opt_1615", "stock_index"):
        assert on(row, "2026-04-03") == [], row


def test_the_grains_have_no_night_session_after_the_major_holidays():
    assert on("fut_grains", "2026-11-27") == ["11/27 09:30-11/27 13:05"]          # after Thanksgiving
    assert on("fut_grains", "2025-12-26") == ["12/26 09:30-12/26 14:20"]          # after Christmas
    assert on("fut_grains", "2026-01-02") == ["01/02 09:30-01/02 14:20"]          # after New Year's
    assert on("fut_grains", "2027-07-06") == ["07/06 09:30-07/06 14:20"]          # after Independence Day
    assert on("fut_grains", "2026-09-08") == ["09/07 20:00-09/08 08:45", "09/08 09:30-09/08 14:20"]  # after Labor Day: the night session
    assert on("fut_grains", "2026-12-28") == ["12/27 20:00-12/28 08:45", "12/28 09:30-12/28 14:20"]  # Monday after a Friday Christmas
    assert on("fut_grains", "2026-12-24") == ["12/23 20:00-12/24 08:45", "12/24 09:30-12/24 13:05"]
    assert on("fut_eqrates", "2025-12-26") == ["12/25 18:00-12/26 17:00"]         # (the others open that evening)


def test_stocks_trade_through_the_weekend_but_not_into_a_holiday():
    assert on("stock", "2026-12-11") == ["12/10 20:00-12/11 20:00"]
    assert on("stock", "2026-12-12") == ["12/11 20:00-12/12 20:00"] and on("stock", "2026-12-13") == ["12/12 20:00-12/13 20:00"]
    assert on("stock", "2026-12-14") == ["12/13 20:00-12/14 20:00"]
    assert on("stock", "2026-09-06") == ["09/05 20:00-09/06 20:00"] and on("stock", "2026-09-07") == []  # Labor Day: it stops Sunday 20:00
    assert on("stock", "2026-12-24") == ["12/23 20:00-12/24 17:00"] and on("stock", "2026-12-25") == []
    for row in ("opt_1600", "opt_extended", "opt_overnight", "stock_index", "vol_index", "cur_index", "fut_eqrates", "fut_grains"):
        assert on(row, "2026-12-12") == [] == on(row, "2026-12-13"), row


def test_indexes():
    assert on("stock_index", "2026-12-08") == ["12/08 09:30-12/08 16:05"] and on("stock_index", "2026-12-24") == ["12/24 09:30-12/24 13:05"]
    assert on("vol_index_day", "2026-12-08") == ["12/08 09:30-12/08 16:15"] and on("vol_index_day", "2026-12-24") == ["12/24 09:30-12/24 13:15"]
    assert on("vol_index", "2026-09-07") == ["09/07 03:15-09/07 11:30"] and on("vol_index_day", "2026-09-07") == []
    assert on("cur_index", "2026-12-24") == ["12/24 08:00-12/24 14:15"]


def test_the_247_futures_and_the_coins_as_rows():
    assert on("fut_247", "2026-12-07") == ["12/07 00:00-12/07 17:00", "12/07 17:02-12/08 00:00"]
    assert on("fut_247", "2026-12-25") == ["12/25 00:00-12/25 17:00", "12/25 17:02-12/26 00:00"]  # a closed day: as any
    assert on("fut_247", "2026-12-12") == ["12/12 00:00-12/12 03:00", "12/12 05:00-12/13 00:00"]
    assert on("fut_247", "2026-12-13") == ["12/13 00:00-12/14 00:00"] == on("crypto", "2026-12-13")
    assert on("crypto", "2026-12-25") == ["12/25 00:00-12/26 00:00"]
    assert on("fut_247", "2026-03-08") == ["03/08 00:00-03/09 00:00"]             # (the clocks change: still the whole day)
