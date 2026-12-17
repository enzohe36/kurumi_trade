from datetime import datetime

from kurumi_trade import orders
from kurumi_trade.market import NY, Calendar
from kurumi_trade.widgets import minicharts as M

HOL = {"equity": {"market-holidays": ["2026-12-25"], "market-half-days": ["2026-12-24"]},
       "cme": {"market-holidays": ["2026-12-25"], "market-half-days": ["2026-12-24"]}}
BAR = M.BAR_MS


def ms(h, m, day=9):
    return int(datetime(2026, 12, day, h, m, tzinfo=NY).timestamp() * 1000)


def test_consecutive_bars_join_close_to_close():
    cal = Calendar("equity", HOL)
    t = ms(10, 0)
    segs = M.line_points([(t, 1.0, 2.0), (t + BAR, 2.5, 3.0)], cal, t - 3600_000, t + 10 * BAR)
    assert segs == [[(t, 1.0), (t + BAR, 2.0), (t + 2 * BAR, 3.0)]]


def test_an_interval_without_trades_in_a_session_is_flat():
    cal = Calendar("equity", HOL)
    t = ms(10, 0)
    segs = M.line_points([(t, 1.0, 2.0), (t + 3 * BAR, 2.5, 3.0)], cal, t - 3600_000, t + 10 * BAR)
    assert segs == [[(t, 1.0), (t + BAR, 2.0), (t + 3 * BAR, 2.0), (t + 4 * BAR, 3.0)]]


def test_closed_hours_break_the_line():
    cal = Calendar("index", HOL)  # SPX: regular hours only
    a, b = ms(15, 55), ms(9, 30, day=10)
    segs = M.line_points([(a, 1.0, 2.0), (b, 3.0, 4.0)], cal, a - 3600_000, b + 10 * BAR)
    assert segs == [[(a, 1.0), (a + BAR, 2.0)], [(b, 3.0), (b + BAR, 4.0)]]


def test_unknown_futures_hours_join_only_consecutive_bars():
    cal = Calendar("future", HOL)  # no hours: no sessions known
    t = ms(10, 0)
    segs = M.line_points([(t, 1.0, 2.0), (t + BAR, 2.0, 3.0), (t + 5 * BAR, 3.0, 4.0)], cal, t - 3600_000,
                         t + 10 * BAR)
    assert len(segs) == 2


def test_window_drops_old_bars_and_the_live_close_extends_to_the_feed():
    cal = Calendar("equity", HOL)
    t, now = ms(10, 0), ms(10, 30)
    start = now - M.WINDOW_S * 1000
    old = start - 2 * BAR
    segs = M.line_points([(old, 9.0, 9.0), (t, 1.0, 2.0)], cal, start, now, live_ms=now - 1000)
    assert segs == [[(t, 1.0), (t + BAR, 2.0), (now - 1000, 2.0)]]
    assert M.line_points([(t, 1.0, 2.0)], cal, start, now) == [[(t, 1.0), (t + BAR, 2.0)]]  # not live: no extension


def test_streamer_symbols_of_list_entries():
    fronts = {"/NNQ": orders.Instrument("Future", "/NNQZ6", streamer="/NNQZ26:XCME"), "/XX": None}
    assert M.streamer({"symbol": "/NNQ", "instrument-type": "Future"}, fronts, {}) == "/NNQZ26:XCME"
    assert M.streamer({"symbol": "/XX", "instrument-type": "Future"}, fronts, {}) is None
    assert M.streamer({"symbol": "BTC/USD", "instrument-type": "Cryptocurrency"}, {}, {}) == "BTC/USD:CXTALP"
    assert M.streamer({"symbol": "SPY   261218C00700000", "instrument-type": "Equity Option"}, {}, {}) == ".SPY261218C700"
    assert M.streamer({"symbol": "AAPL", "instrument-type": "Equity"}, {}, {}) == "AAPL"


def test_vix_keeps_its_early_session_and_closes_at_1615():
    from kurumi_trade.market import index_hours
    vix, spx = Calendar("index", HOL, index_hours("VIX")), Calendar("index", HOL, index_hours("SPX"))
    early, late, night = ms(5, 0), ms(16, 10), ms(20, 0)
    assert vix.in_session(early, 1) and vix.in_session(late, 1) and not vix.in_session(night, 1)
    assert not spx.in_session(early, 1) and not spx.in_session(late, 1)
    segs = M.line_points([(early, 22.5, 22.6), (early + BAR, 22.6, 22.7)], vix, early - 3600_000, early + 10 * BAR)
    assert segs == [[(early, 22.5), (early + BAR, 22.6), (early + 2 * BAR, 22.7)]]
    # 09:25 -> 09:30 is closed: a gap
    a, b = ms(9, 20), ms(9, 30)
    assert len(M.line_points([(a, 1.0, 1.0), (b, 2.0, 2.0)], vix, a - 3600_000, b + 10 * BAR)) == 2


def test_five_min_vol_within_sessions_with_carried_closes():
    import math
    import statistics
    cal = Calendar("future", HOL, (("18:00", 1, "17:00"),))
    M5 = M.BAR_MS
    a = ms(10, 0)
    bars = [(a, 100.0), (a + M5, 101.0), (a + 3 * M5, 100.0)]  # one empty interval: a zero return
    bars += [(ms(18, 0), 200.0), (ms(18, 5), 202.0)]            # after the 17:00 close: the gap left out
    rets = [math.log(101 / 100), 0.0, math.log(100 / 101), math.log(202 / 200)]
    old = M.HV_MIN
    try:
        M.HV_MIN = 4
        assert abs(M.five_min_vol(bars, cal) - statistics.stdev(rets)) < 1e-12
        M.HV_MIN = 5
        assert M.five_min_vol(bars, cal) is None  # too few returns: no band
    finally:
        M.HV_MIN = old


def test_five_min_vol_keeps_the_last_trading_days():
    cal = Calendar("future", HOL, (("18:00", 1, "17:00"),))
    old = M.HV_MIN
    try:
        M.HV_MIN = 1
        # Dec 7 (Mon): a big move; Dec 8 and 9: small ones. With days=2 only Dec 8 and 9 count.
        bars = [(ms(10, 0, 7), 100.0), (ms(10, 5, 7), 150.0),
                (ms(10, 0, 8), 100.0), (ms(10, 5, 8), 101.0), (ms(10, 0, 9), 100.0), (ms(10, 5, 9), 99.0)]
        assert M.five_min_vol(bars, cal, days=2) < 0.02 < M.five_min_vol(bars, cal, days=3)
    finally:
        M.HV_MIN = old


def test_band_scales_by_open_intervals_in_the_window():
    import math
    cal = Calendar("equity", HOL)
    start = ms(10, 0)
    assert M.session_intervals(cal, start, start + M.WINDOW_S * 1000) == 72
    late = ms(18, 0)  # 18:00 -> 24:00: 20:00 closes the equity session; the next opens at 20:00 (D+1 trade date)
    assert M.session_intervals(cal, late, late + M.WINDOW_S * 1000) == 72
    idx = Calendar("index", HOL)
    assert M.session_intervals(idx, ms(13, 0), ms(19, 0)) == 36  # 13:00 -> 16:00 open, then closed
    lo, hi = M.band([[(start, 100.0), (start + 1, 101.0)]], 0.001, cal, start, start + M.WINDOW_S * 1000)
    assert math.isclose(hi, 100 * math.exp(0.001 * math.sqrt(72))) and math.isclose(lo * hi, 100 ** 2)
    assert M.band([], 0.001, cal, start, start + 1) is None and M.band([[(start, 1.0)]], None, cal, start, start + 1) is None


def test_a_bar_across_the_windows_start_is_cut_there():
    cal = Calendar("equity", HOL)
    t = ms(10, 0)
    segs = M.line_points([(t, 1.0, 2.0)], cal, t + BAR // 4, t + 10 * BAR)
    assert segs == [[(t + BAR // 4, 1.25), (t + BAR, 2.0)]]


def test_the_current_bar_ends_at_the_feeds_last_message():
    cal = Calendar("equity", HOL)
    t = ms(10, 0)
    assert M.line_points([(t, 1.0, 2.0)], cal, t - 3600_000, t + 60_000) == [[(t, 1.0), (t + 60_000, 2.0)]]
