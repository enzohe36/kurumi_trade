from datetime import date, datetime, timezone

from kurumi_trade import market, reminders as R

HOL = {"equity": {"market-holidays": ["2026-12-25"], "market-half-days": ["2026-12-24"]},
       "cme": {"market-holidays": ["2026-12-25"], "market-half-days": ["2026-12-24"]}}
CAL = market.Calendar("future", HOL)


def ms(y, m, d):
    return int(datetime(y, m, d, tzinfo=timezone.utc).timestamp() * 1000)


def et(y, m, d, hh, mm):
    return datetime(y, m, d, hh, mm, tzinfo=market.NY).timestamp()


def item(sym, exp, cod=None, closing=False):
    return {"symbol": sym, "streamer-symbol": sym + ":X", "expiration-date": exp,
            "closing-only-date": cod or exp, "is-closing-only": closing}


def test_the_futures_trade_date_starts_at_18_et():
    assert R.trade_date(et(2026, 12, 18, 17, 59)) == date(2026, 12, 18)
    assert R.trade_date(et(2026, 12, 18, 18, 0)) == date(2026, 12, 19)


def test_trading_days_skip_weekends_and_cme_holidays():
    assert R.trading_days(CAL, date(2026, 12, 18), date(2026, 12, 24)) == 4  # Mon-Thu (12/24 a half day: trading)
    assert R.trading_days(CAL, date(2026, 12, 18), date(2026, 12, 28)) == 5  # 12/25 closed, weekend
    assert R.trading_days(CAL, date(2026, 12, 18), date(2026, 12, 18)) == 0


def test_roll_when_the_next_contract_traded_more_on_the_previous_day():
    z, f, h = item("/ZSF7", "2027-01-14", "2027-01-08"), item("/ZSH7", "2027-03-12"), item("/ZSK7", "2027-05-14")
    items = [h, z, f]
    bars = {"/ZSF7:X": {ms(2026, 12, 17): 126966, ms(2026, 12, 18): 99999},
            "/ZSH7:X": {ms(2026, 12, 17): 133055, ms(2026, 12, 18): 1}}
    today = date(2026, 12, 18)
    assert R.next_contract(z, items) is f
    assert R.future_lines(z, items, bars, CAL, today) == [("2027-01-08", "roll: /ZSH7 more traded", "/ZSH7")]
    bars["/ZSH7:X"][ms(2026, 12, 17)] = 1000  # today's bar doesn't count: still the more traded
    assert R.future_lines(z, items, bars, CAL, today) == []
    assert R.future_lines(z, items, {"/ZSF7:X": {}}, CAL, today) == []  # the next one's bars not known yet


def test_closing_only_within_5_trading_days_or_already():
    mbt, nxt = item("/MBTZ6", "2026-12-24"), item("/MBTF7", "2027-01-29")
    bars = {"/MBTZ6:X": {ms(2026, 12, 17): 55578}, "/MBTF7:X": {ms(2026, 12, 17): 4274}}
    assert R.future_lines(mbt, [mbt, nxt], bars, CAL, date(2026, 12, 18)) == [
        ("2026-12-24", "closing only 12/24/2026", "/MBTF7")]  # 4 trading days ahead; still the more traded
    far = item("/MBTF7", "2027-01-29")
    assert R.future_lines(far, [far], {}, CAL, date(2026, 12, 18)) == []
    assert R.future_lines(far, [far], {}, CAL, date(2027, 1, 22)) == [("2027-01-29", "closing only 01/29/2027", "/MBTF7")]
    cl = item("/CLF7", "2026-12-21", "2026-12-14", closing=True)
    assert R.future_lines(cl, [cl], {}, CAL, date(2026, 12, 18)) == [("2026-12-14", "closing only", "/CLF7")]


def test_an_option_on_its_last_trading_day():
    assert R.option_line(".SPX", "2026-12-17", date(2026, 12, 17)) == ("2026-12-17", "last trading day", ".SPX")
    assert R.option_line(".SPX", "2026-12-17", date(2026, 12, 16)) is None
    assert R.option_line(".SPX", None, date(2026, 12, 17)) is None
