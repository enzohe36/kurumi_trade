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


def test_futures_break_the_line_at_their_daily_break():
    cal = Calendar("future", HOL)  # (default row: 18:00 -> 17:00)
    a, b = ms(16, 45), ms(18, 0)
    segs = M.line_points([(a, 1.0, 2.0), (a + 2 * BAR, 2.0, 3.0), (b, 3.0, 4.0)], cal, a - 3600_000, b + 10 * BAR)
    assert len(segs) == 2


def test_the_line_starts_at_the_left_at_the_last_close_and_the_live_close_extends_to_the_feed():
    cal = Calendar("equity", HOL)
    t, now = ms(10, 0), ms(10, 30)
    start = now - M.WINDOW_S * 1000
    old = start - 2 * BAR  # the last trade before the window, in the same session (a thin contract)
    segs = M.line_points([(old, 9.0, 9.0), (t, 1.0, 2.0)], cal, start, now, live_ms=now - 1000)
    assert segs == [[(start, 9.0), (t, 9.0), (t + BAR, 2.0), (now - 1000, 2.0)]]  # flat from the left edge
    assert M.line_points([(t, 1.0, 2.0)], cal, start, now) == [[(t, 1.0), (t + BAR, 2.0)]]  # not live: no extension
    assert M.line_points([(old, 9.0, 9.0)], cal, start, now, live_ms=now - 1000) == [
        [(start, 9.0), (now - 1000, 9.0)]]  # no trade in the window yet: flat across it while live
    assert M.line_points([(old, 9.0, 9.0)], cal, start, now) == []  # (not live: nothing to extend to)


def test_across_a_closed_span_flat_from_the_reopening_as_the_chart():
    fut = Calendar("future", HOL)  # 18:00-17:00: closed 17:00-18:00
    old, start, t, now = ms(16, 50), ms(18, 30), ms(19, 0), ms(19, 30)
    # the window starts after the reopening: flat at the last close from its left edge (the band's P0)
    assert M.line_points([(old, 9.0, 9.0), (t, 1.0, 2.0)], fut, start, now) == [[(start, 9.0), (t, 9.0), (t + BAR, 2.0)]]
    # it starts while closed: from the reopening
    start = ms(17, 10)
    assert M.line_points([(old, 9.0, 9.0), (t, 1.0, 2.0)], fut, start, now) == [
        [(ms(18, 0), 9.0), (t, 9.0), (t + BAR, 2.0)]]
    # a closed span inside the window: the line breaks, and goes on flat from the reopening until the first trade
    a, start = ms(16, 30), ms(16, 0)
    assert M.line_points([(a, 5.0, 6.0), (t, 1.0, 2.0)], fut, start, now) == [
        [(a, 5.0), (a + BAR, 6.0), (ms(17, 0), 6.0)], [(ms(18, 0), 6.0), (t, 6.0), (t + BAR, 2.0)]]


def test_streamer_symbols_of_list_entries():
    fronts = {"/NNQ": orders.Instrument("Future", "/NNQZ6", streamer="/NNQZ26:XCME"), "/XX": None}
    assert M.streamer({"symbol": "/NNQ", "instrument-type": "Future"}, fronts, {}) == "/NNQZ26:XCME"
    assert M.streamer({"symbol": "/XX", "instrument-type": "Future"}, fronts, {}) is None
    assert M.streamer({"symbol": "BTC/USD", "instrument-type": "Cryptocurrency"}, {}, {}) == "BTC/USD:CXTALP"
    assert M.streamer({"symbol": "SPY   261218C00700000", "instrument-type": "Equity Option"}, {}, {}) == ".SPY261218C700"
    assert M.streamer({"symbol": "AAPL", "instrument-type": "Equity"}, {}, {}) == "AAPL"


def test_vix_keeps_its_early_session_and_closes_at_1615():
    vix, spx = Calendar("index", HOL, "vol_index"), Calendar("index", HOL)
    early, late, night = ms(5, 0), ms(16, 10), ms(20, 0)
    assert vix.in_session(early, 1) and vix.in_session(late, 1) and not vix.in_session(night, 1)
    assert not spx.in_session(early, 1) and not spx.in_session(late, 1)
    segs = M.line_points([(early, 22.5, 22.6), (early + BAR, 22.6, 22.7)], vix, early - 3600_000, early + 10 * BAR)
    assert segs == [[(early, 22.5), (early + BAR, 22.6), (early + 2 * BAR, 22.7)]]
    # 09:25 -> 09:30 is closed: a gap
    a, b = ms(9, 20), ms(9, 30)
    assert len(M.line_points([(a, 1.0, 1.0), (b, 2.0, 2.0)], vix, a - 3600_000, b + 10 * BAR)) == 2


def test_vol_previous_tick_returns_and_gap_jumps(monkeypatch):
    import math
    import statistics
    monkeypatch.setattr(M, "HV_MIN", 1)
    monkeypatch.setattr(M, "GAP_MIN", 2)
    cal = Calendar("index", HOL)  # 09:30-16:00: each day a run, each open a gap
    bars = [(ms(9, 30, 7), 99.0, 100.0),                                   # then 77 quiet intervals to 16:00
            (ms(9, 30, 8), 100.0, 101.0), (ms(9, 45, 8), 101.0, 100.0),    # opens where it closed: a 0 jump
            (ms(9, 30, 9), 102.0, 103.0)]                                  # opens 2% up: the gap's
    now = ms(10, 2, 9) + 0.5                                               # (10:00 not complete yet; a float, as time.time())
    v = M.five_min_vol(bars, cal, now=now)
    rets = [math.log(100 / 99)] + [0.0] * 77
    rets += [math.log(101 / 100), 0.0, 0.0, math.log(100 / 101)] + [0.0] * 74
    rets += [math.log(103 / 102)] + [0.0] * 5
    assert math.isclose(v.sigma5, statistics.stdev(rets))
    # two overnight gaps, one length: no per-interval part, the opening jump their mean square
    assert math.isclose(v.open2, math.log(1.02) ** 2 / 2) and v.closed2 == 0.0
    assert math.isclose(v.gap_var(210), v.open2)
    monkeypatch.setattr(M, "GAP_MIN", 3)
    assert (M.five_min_vol(bars, cal, now=now).open2, M.five_min_vol(bars, cal, now=now).closed2) == (0.0, 0.0)  # too few gaps
    monkeypatch.setattr(M, "HV_MIN", 1000)
    assert M.five_min_vol(bars, cal, now=now) is None                      # too few returns: no band


def test_without_a_trade_at_the_open_the_move_is_the_first_trades(monkeypatch):
    import math
    monkeypatch.setattr(M, "HV_MIN", 1)
    monkeypatch.setattr(M, "GAP_MIN", 1)
    cal = Calendar("index", HOL)
    got = {}
    monkeypatch.setattr(M.statistics, "stdev", lambda xs: got.setdefault("r", list(xs)) and 1.0)
    bars = [(ms(15, 55, 8), 100.0, 100.0), (ms(10, 0, 9), 102.0, 103.0)]  # a thin market: first trade at 10:00
    M.five_min_vol(bars, cal, now=ms(10, 5, 9))
    assert got["r"][-7:] == [0.0] * 6 + [math.log(103 / 100)]  # quiet from the open, then the whole move


def test_vol_keeps_the_last_trading_days(monkeypatch):
    monkeypatch.setattr(M, "HV_MIN", 1)
    cal = Calendar("future", HOL, "fut_eqrates")
    # Dec 7 (Mon): a big move; Dec 8 and 9: small ones. With days=2 only Dec 8 and 9 count.
    bars = [(ms(10, 0, 7), 100.0, 100.0), (ms(10, 5, 7), 100.0, 150.0), (ms(10, 0, 8), 150.0, 150.0),
            (ms(10, 5, 8), 150.0, 151.0), (ms(10, 0, 9), 151.0, 151.0), (ms(10, 5, 9), 151.0, 150.0)]
    now = ms(16, 0, 9)
    assert M.five_min_vol(bars, cal, now, days=2).sigma5 < 0.002 < M.five_min_vol(bars, cal, now, days=3).sigma5


def test_gap_fit_opening_jump_and_per_interval_part():
    import math
    a, b = 0.001 ** 2, 0.0002 ** 2
    gaps = [(n, s * math.sqrt(a + b * n)) for n in (12, 12, 12, 600, 600) for s in (1, -1)]  # breaks and weekends, exact
    fa, fb = M.fit_gaps(gaps)
    assert math.isclose(fa, a) and math.isclose(fb, b)
    assert M.fit_gaps(gaps[:2]) == (0.0, 0.0)                                     # too few gaps
    one = [(600, 0.01), (620, -0.02), (610, 0.0)]                                  # one length (a stock's weekends): mean square
    assert M.fit_gaps(one) == (sum(j * j for _, j in one) / 3, 0.0)
    assert M.fit_gaps([(12, 0.02), (12, -0.02), (600, 0.001), (600, 0.0)])[1] == 0.0  # longer gaps no bigger: no per-interval part
    fa, fb = M.fit_gaps([(1, 0.0), (1, 0.0), (600, 0.01), (600, -0.01)])
    assert fa >= 0 and fb > 0                                                      # never a negative opening jump


def test_runs_join_touching_blocks():
    eq = Calendar("equity", HOL)  # 20:00 -> 20:00 every weekday: one run Sunday night to Friday night
    assert M.runs(eq, ms(12, 0, 8), ms(12, 0, 10)) == [(ms(20, 0, 6), ms(20, 0, 11))]
    idx = Calendar("index", HOL)
    assert M.runs(idx, ms(12, 0, 8), ms(12, 0, 9)) == [(ms(9, 30, 8), ms(16, 0, 8)), (ms(9, 30, 9), ms(16, 0, 9))]


def test_the_cone_is_flat_while_closed_and_steps_at_each_open():
    import math
    vol = M.Vol(0.001, 0.01 ** 2, 0.0001 ** 2)  # an opening jump and a little per closed interval
    idx = Calendar("index", HOL)
    start, now = ms(4, 0), ms(10, 0)  # SPX at 10:00: the window starts inside the overnight gap
    b = M.cone(vol, idx, 100.0, start + 0.25, now + 0.5)  # (floats, as time.time())
    assert max(hi for t, lo, hi in b if t < ms(9, 30)) == 100.0 and b[0] == (start, 100.0, 100.0)  # flat while closed
    gap = vol.gap_var((ms(9, 30) - ms(16, 0, 8)) / M.BAR_MS)  # the whole gap, from the close before (P0)
    after = [hi for t, lo, hi in b if t == ms(9, 30)]
    assert math.isclose(after[-1], 100 * math.exp(math.sqrt(gap)))                      # its whole jump at the open
    assert math.isclose(b[-1][2], 100 * math.exp(math.sqrt(gap + 6 * 0.001 ** 2)))     # then 6 intervals
    assert all(math.isclose(lo * hi, 100.0 ** 2) for _, lo, hi in b)
    night = M.cone(vol, idx, 100.0, ms(15, 0, 8), ms(21, 0, 8))  # a gap going on at now: nothing of it yet
    assert math.isclose(night[-1][2], 100 * math.exp(math.sqrt(12 * 0.001 ** 2)))
    eq = Calendar("equity", HOL)  # trading all 6 h: 72 intervals, no gap
    assert math.isclose(M.cone(vol, eq, 100.0, ms(10, 0), ms(16, 0))[-1][2], 100 * math.exp(0.001 * math.sqrt(72)))
    assert M.cone(None, eq, 100.0, ms(10, 0), ms(16, 0)) is None and M.cone(vol, eq, None, ms(10, 0), ms(16, 0)) is None


def test_p0_is_the_price_at_the_windows_start():
    bars = [(ms(15, 50), 1.0, 2.0), (ms(15, 55), 2.0, 4.0)]
    assert M.price_at(bars, ms(15, 57) + 30_000) == 3.0   # inside a bar: on its way from open to close
    assert M.price_at(bars, ms(18, 0)) == 4.0             # closed: the last close
    assert M.price_at(bars, ms(15, 0)) is None


def test_a_bar_across_the_windows_start_is_cut_there():
    cal = Calendar("equity", HOL)
    t = ms(10, 0)
    segs = M.line_points([(t, 1.0, 2.0)], cal, t + BAR // 4, t + 10 * BAR)
    assert segs == [[(t + BAR // 4, 1.25), (t + BAR, 2.0)]]


def test_the_current_bar_ends_at_the_feeds_last_message():
    cal = Calendar("equity", HOL)
    t = ms(10, 0)
    assert M.line_points([(t, 1.0, 2.0)], cal, t - 3600_000, t + 60_000) == [[(t, 1.0), (t + 60_000, 2.0)]]
