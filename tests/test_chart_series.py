from kurumi_trade.market import Calendar
from kurumi_trade.widgets import chart

from test_market import HOL, ms


def series(tmp_path, kind="equity"):
    chart.SYMBOL, chart.CAL = "SPY", Calendar(kind, HOL)
    return chart.Series("1m")


def test_fills_missing_minutes_inside_session(tmp_path):
    s = series(tmp_path)
    s.update(ms(2026, 12, 7, 9, 30), (1, 2, 0.5, 1.5, 10))
    s.update(ms(2026, 12, 7, 9, 33), (1.5, 2, 1, 1.8, 5))
    assert len(s.times) == 4
    assert s.bars[ms(2026, 12, 7, 9, 31)] == (1.5, 1.5, 1.5, 1.5, 0.0)
    assert s.filled == {ms(2026, 12, 7, 9, 31), ms(2026, 12, 7, 9, 32)}


def test_no_fill_across_weekend(tmp_path):
    s = series(tmp_path)
    s.update(ms(2026, 12, 4, 19, 59), (1, 1, 1, 1, 1))   # Friday, last minute of the session
    s.update(ms(2026, 12, 6, 20, 0), (1, 1, 1, 1, 1))    # Sunday overnight open
    assert len(s.times) == 2


def test_the_sessions_messages_make_the_series(monkeypatch):
    import time
    monkeypatch.setattr(chart, "cur", series(None))
    t = ms(2026, 12, 7, 9, 30)
    chart.on_bars({"op": "bars", "key": "SPY{=1m}", "reset": True, "bars": [[t, 1, 2, 0.5, 1.5, 10], [t + 60_000, 1.5, 2, 1, 1.8, 5]]})
    chart.on_bars({"op": "bars", "key": "QQQ{=1m}", "reset": True, "bars": [[t + 120_000, 9, 9, 9, 9, 9]]})  # (the one before)
    assert chart.cur.bars == {t: (1, 2, 0.5, 1.5, 10), t + 60_000: (1.5, 2, 1, 1.8, 5)}
    try:
        now = int(time.time() * 1000)
        chart.on_bars({"op": "feed", "series": {"SPY{=1m}": {"seen": now, "error": None, "halt": [t, [[1, 2]]]}}})
        assert chart.live() and chart.halt == {"since": t, "spans": [(1, 2)]}
        chart.on_bars({"op": "feed", "series": {"SPY{=1m}": {"seen": now - 2100, "error": "lost", "halt": [None, []]}}})
        assert not chart.live() and chart.net["error"] == "lost"
    finally:
        chart.halt["since"], chart.halt["spans"] = None, []


def test_body_width_keeps_gap():
    for slot in chart.LEVELS:
        w = chart.body_width(slot)
        assert w == 1 or (w % 2 == 1 and w <= slot - 1)


def test_fill_to_now_while_open_after_a_trade(tmp_path):
    s = series(tmp_path)
    s.update(ms(2026, 12, 7, 5, 54), (1, 1, 1, 1.5, 5))
    assert s.fill_to(ms(2026, 12, 7, 5, 59) + 30_000)  # 05:59:30: bars for 05:55 .. 05:59
    assert s.times[-1] == ms(2026, 12, 7, 5, 59) and s.bars[s.times[-1]] == (1.5, 1.5, 1.5, 1.5, 0.0)
    assert not s.fill_to(ms(2026, 12, 7, 5, 59) + 50_000)  # nothing new within the minute
    s.update(ms(2026, 12, 7, 5, 58), (1.5, 2, 1.5, 2, 3))  # a late trade replaces a flat bar
    assert ms(2026, 12, 7, 5, 58) not in s.filled and s.bars[ms(2026, 12, 7, 5, 59)][3] == 2


def test_no_fill_to_now_when_closed_or_not_traded(tmp_path):
    s = series(tmp_path)
    s.update(ms(2026, 12, 4, 19, 58), (1, 1, 1, 1, 1))  # Friday 19:58
    assert not s.fill_to(ms(2026, 12, 5, 10, 0))         # Saturday: closed
    assert not s.fill_to(ms(2026, 12, 4, 20, 30))         # Friday after the close
    t = series(tmp_path)
    t.update(ms(2026, 12, 7, 19, 50), (1, 1, 1, 1, 1))  # Monday 19:50, the session ending 20:00
    assert not t.fill_to(ms(2026, 12, 7, 20, 30))        # Tuesday's session: no trade in it yet


def test_crosshair_price_to_tick():
    chart.TICK = None
    assert abs(chart.to_tick(727.4719) - 727.47) < 1e-9 and abs(chart.to_tick(0.12347) - 0.1235) < 1e-9
    from decimal import Decimal
    chart.TICK = Decimal("0.25")
    assert chart.to_tick(7294.13) == 7294.25 and chart.to_tick(7294.1) == 7294.0
    chart.TICK = None


def test_halted_minutes_stay_gaps(tmp_path):
    s = series(tmp_path)
    chart.halt["since"], chart.halt["spans"] = None, [(ms(2026, 12, 7, 10, 2), ms(2026, 12, 7, 10, 5))]
    try:
        s.update(ms(2026, 12, 7, 10, 0), (1, 1, 1, 1, 1))
        s.update(ms(2026, 12, 7, 10, 7), (1, 1, 1, 1, 1))  # trading resumes: the halt isn't filled
        assert s.filled == {ms(2026, 12, 7, 10, 1), ms(2026, 12, 7, 10, 5), ms(2026, 12, 7, 10, 6)}
        chart.halt["since"] = ms(2026, 12, 7, 10, 8)  # halted again now: no fill to now
        assert not s.fill_to(ms(2026, 12, 7, 10, 12))
    finally:
        chart.halt["since"], chart.halt["spans"] = None, []


def test_unknown_future_hours_draw_no_fill_bars(tmp_path):
    s = series(tmp_path, "future")  # (no hours given: unknown)
    s.update(ms(2026, 12, 7, 10, 0), (1, 1, 1, 1, 1))
    s.update(ms(2026, 12, 7, 10, 5), (1, 1, 1, 1, 1))
    assert s.filled == set() and not s.fill_to(ms(2026, 12, 7, 10, 9))
