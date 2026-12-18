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
    now = int(time.time() * 1000)
    chart.on_bars({"op": "feed", "series": {"SPY{=1m}": {"seen": now, "error": None}}})
    assert chart.live()
    chart.on_bars({"op": "feed", "series": {"SPY{=1m}": {"seen": now - 2100, "error": "lost"}}})
    assert not chart.live() and chart.net["error"] == "lost"
    chart.state["dirty"] = False
    chart.on_bars({"op": "feed", "series": {"SPY{=1m}": {"seen": now, "error": None, "complete": True}}})
    assert chart.net["complete"] and chart.state["dirty"]  # history complete, no bar with it: redrawn for "no trades"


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


def test_fill_to_now_only_inside_the_hours(tmp_path):
    s = series(tmp_path)
    s.update(ms(2026, 12, 4, 19, 58), (1, 1, 1, 1, 1))  # Friday 19:58
    assert s.fill_to(ms(2026, 12, 5, 10, 0)) and s.times[-1] == ms(2026, 12, 4, 19, 59)  # Saturday: up to 20:00
    assert not s.fill_to(ms(2026, 12, 5, 11, 0))
    t = series(tmp_path)
    t.update(ms(2026, 12, 7, 19, 50), (1, 1, 1, 1, 1))  # Monday 19:50: on into Tuesday's block, traded or not
    assert t.fill_to(ms(2026, 12, 7, 20, 30)) and t.times[-1] == ms(2026, 12, 7, 20, 30)


def test_crosshair_price_to_tick():
    chart.TICK = None
    assert abs(chart.to_tick(727.4719) - 727.47) < 1e-9 and abs(chart.to_tick(0.12347) - 0.1235) < 1e-9
    from decimal import Decimal
    chart.TICK = Decimal("0.25")
    assert chart.to_tick(7294.13) == 7294.25 and chart.to_tick(7294.1) == 7294.0
    chart.TICK = None


def test_halts_are_filled(tmp_path):
    s = series(tmp_path)
    s.update(ms(2026, 12, 7, 10, 0), (1, 1, 1, 1, 1))
    s.update(ms(2026, 12, 7, 10, 7), (1, 1, 1, 1, 1))  # a halt in between: filled as any quiet minutes
    assert len(s.filled) == 6


def test_futures_without_a_row_take_the_default_hours(tmp_path):
    s = series(tmp_path, "future")  # (no row given: equity index & rates hours)
    s.update(ms(2026, 12, 7, 10, 0), (1, 1, 1, 1, 1))
    s.update(ms(2026, 12, 7, 10, 5), (1, 1, 1, 1, 1))
    assert len(s.filled) == 4
    s.update(ms(2026, 12, 7, 18, 0), (1, 1, 1, 1, 1))  # the 17:00-18:00 break stays a gap
    assert not any(ms(2026, 12, 7, 17, 0) <= t < ms(2026, 12, 7, 18, 0) for t in s.filled)


def test_an_index_keeps_its_closing_value_and_drops_the_resends(tmp_path):
    s = series(tmp_path, "index")
    s.update(ms(2026, 12, 7, 15, 59), (1, 1, 1, 1, 0))
    s.update(ms(2026, 12, 7, 16, 0), (2, 2, 2, 2, 0))   # the closing value
    s.update(ms(2026, 12, 7, 16, 30), (2, 2, 2, 2, 0))  # re-sent after hours: dropped
    assert s.times == [ms(2026, 12, 7, 15, 59), ms(2026, 12, 7, 16, 0)]
