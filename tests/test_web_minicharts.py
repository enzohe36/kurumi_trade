"""The mini charts panel (panels/minicharts.py): its line, band and gap rules (the Tk widget's tests, on the panel's functions), the parts it sends, and the page drawing them (a headless browser)."""
import time
from datetime import datetime

from kurumi_trade import candles, orders
from kurumi_trade.market import NY, Calendar
from kurumi_trade.panels import minicharts as M
from tests.webhelp import browser_page, running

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
    cal = Calendar("index", HOL)  # SPX: 09:30-16:05
    a, b = ms(16, 0), ms(9, 30, day=10)
    segs = M.line_points([(a, 1.0, 2.0), (b, 3.0, 4.0)], cal, a - 3600_000, b + 10 * BAR)
    assert segs == [[(a, 1.0), (a + BAR, 2.0)], [(b, 2.0), (b + BAR, 4.0)]]  # after the gap: from the last close to the first bar's close (closes only)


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


def test_an_index_the_list_has_as_a_stock_follows_the_index_hours(monkeypatch):
    """The account's lists have SOX and XAU as "Equity": as stocks their lines were flat through the night and the weekend, while their charts (which ask what a symbol is) had no bars."""
    from kurumi_trade import market
    asked = []

    def request(method, path, access=None, **k):
        asked.append(path)
        return {"data": {"items": [{"symbol": "SOX", "is-index": True}, {"symbol": "AAPL", "is-index": False}]}}  # (ZZZ: not listed, not in the answer)
    monkeypatch.setattr(market, "request", request)
    monkeypatch.setattr(M, "access_token", lambda: "tok")
    assert market.indexes(["SOX", "AAPL", "ZZZ"], "tok") == {"SOX"} and len(asked) == 1 and "symbol[]=AAPL&symbol[]=SOX&symbol[]=ZZZ" in asked[0]  # one request for the list
    e = {"symbol": "SOX", "instrument-type": "Equity"}
    sat = int(datetime(2026, 12, 19, 12, 0, tzinfo=NY).timestamp() * 1000)
    assert M.calendar(e, "SOX", {}, HOL).in_session(sat, 5)  # a stock: open on a Saturday
    cal = M.calendar(e, "SOX", {}, HOL, index=True)
    assert (cal.kind, cal.hours) == ("index", "stock_index") and not cal.in_session(sat, 5)
    assert M.calendar({"symbol": "RVX", "instrument-type": "Index"}, "RVX", {}, HOL).hours == "vol_index_day"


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
    cal = Calendar("option", HOL, "opt_1600")  # 09:30-16:00: each day a run, each open a gap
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
    eq = Calendar("equity", HOL)  # 20:00 -> 20:00 every day, the weekend too: one run (as far as it was looked at)
    assert M.runs(eq, ms(12, 0, 8), ms(12, 0, 10)) == [(ms(20, 0, 5), ms(20, 0, 12))]
    sat, sun = ms(12, 0, 12), ms(12, 0, 13)
    assert [(st <= sat, en >= sun) for st, en in M.runs(eq, sat, sun)] == [(True, True)]
    eve = M.runs(eq, ms(12, 0, 24), ms(12, 0, 26))  # Christmas: closed from the half day's 17:00 to Friday 20:00 (Saturday's block)
    assert len(eve) == 2 and (eve[0][1], eve[1][0]) == (ms(17, 0, 24), ms(20, 0, 25))
    idx = Calendar("index", HOL)
    assert M.runs(idx, ms(12, 0, 8), ms(12, 0, 9)) == [(ms(9, 30, 8), ms(16, 5, 8)), (ms(9, 30, 9), ms(16, 5, 9))]


def test_the_cone_stops_at_a_gap_and_goes_on_wider_after_it():
    import math
    vol = M.Vol(0.001, 0.01 ** 2, 0.0001 ** 2)  # an opening jump and a little per closed interval
    idx = Calendar("option", HOL, "opt_1600")  # a day session, 09:30-16:00
    up = lambda x: 100 * math.exp(math.sqrt(x))
    n = lambda a, b: (b - a) / M.BAR_MS
    start, now = ms(4, 0), ms(10, 0)  # at 10:00: the window starts inside the overnight gap
    segs = M.cone(vol, idx, 100.0, start + 0.25, now + 0.5)  # (floats, as time.time())
    close, gap = ms(16, 0, 8), lambda a, b: vol.gap_var(n(a, b))
    p, b = segs
    assert p == [(ms(16, 0, 8), 100.0, 100.0)]  # P0 at the close before the window: where the dashed lines to the reopening begin
    assert b[0][0] == ms(9, 30) and math.isclose(b[0][2], up(gap(close, ms(9, 30))))  # nothing before the open; there the gap's whole variance, from the close before (P0)
    assert b[-1][0] == now and math.isclose(b[-1][2], up(gap(close, ms(9, 30)) + 6 * 0.001 ** 2))  # then 6 intervals of trading
    assert all(math.isclose(lo * hi, 100.0 ** 2) for _, lo, hi in b) and [t for t, _, _ in b] == sorted(t for t, _, _ in b)
    a, b = M.cone(vol, idx, 100.0, ms(15, 0, 8), ms(10, 0, 9))  # a gap inside the window: two stretches (dashed from one's end to the other's start)
    v0 = 12 * 0.001 ** 2
    assert (a[0][0], a[-1][0], b[0][0], b[-1][0]) == (ms(15, 0, 8), close, ms(9, 30, 9), ms(10, 0, 9))
    assert a[0][2] == 100.0 and math.isclose(a[-1][2], up(v0)) and math.isclose(b[0][2], up(v0 + gap(close, ms(9, 30, 9))))
    assert math.isclose(b[-1][2], up(v0 + gap(close, ms(9, 30, 9)) + 6 * 0.001 ** 2))
    a, e = M.cone(vol, idx, 100.0, ms(15, 0, 8), ms(21, 0, 8))  # a gap going on at now: the band ends at its start, and the dashed lines are on their way to the reopening, cut at now
    assert a[-1][0] == close and math.isclose(a[-1][2], up(v0))
    k = n(close, ms(21, 0, 8)) / n(close, ms(9, 30, 9))
    (t, lo, hi), there = e[0], v0 + gap(close, ms(9, 30, 9))
    assert len(e) == 1 and t == ms(21, 0, 8) and math.isclose(hi, up(v0) + (up(there) - up(v0)) * k)
    assert math.isclose(lo, a[-1][1] + (100 * math.exp(-math.sqrt(there)) - a[-1][1]) * k)
    assert len(M.cone(vol, idx, 100.0, ms(15, 0, 8), close)) == 1  # at the close itself: no gap yet
    gone = Calendar("option", HOL, "opt_1600")
    gone.stop = close  # a contract that stopped: nothing reopens, no dashed lines
    assert len(M.cone(vol, gone, 100.0, ms(15, 0, 8), ms(21, 0, 8))) == 1
    assert M.cone(vol, idx, 100.0, ms(20, 0, 8), ms(23, 0, 8)) == []  # closed all through the window: nothing
    vix = Calendar("index", HOL, "vol_index")  # the 5-minute pause at 09:25: two stretches, the opening jump after it
    a, b = M.cone(vol, vix, 100.0, ms(9, 0), ms(10, 0))
    assert (a[-1][0], b[0][0]) == (ms(9, 25), ms(9, 30)) and math.isclose(b[0][2], up(5 * 0.001 ** 2 + vol.gap_var(1)))
    eq = Calendar("equity", HOL)  # trading all 6 h: 72 intervals, no gap
    a, = M.cone(vol, eq, 100.0, ms(10, 0), ms(16, 0))
    assert math.isclose(a[-1][2], 100 * math.exp(0.001 * math.sqrt(72)))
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


# ---- the panel's parts, and the page ----
LIST = [("AAPL", "Equity"), ("MSFT", "Equity"), ("/NNQ", "Future"), ("QQQ", "Equity"), ("IBM", "Equity"), ("ZZZ", "Equity")]


def wait(cond, s=5.0):
    end = time.time() + s
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def on_thread(p, fn):
    """fn() on the panel's thread; back once it ran."""
    done = []
    p.call(lambda: (fn(), done.append(1)))
    assert wait(lambda: done)


def opened(hub, monkeypatch):
    """A mini charts panel on fake data, nothing asked of the session: AAPL up and MSFT down with bars, /NNQ a root at /NNQZ6, QQQ without a trade (its history complete), IBM still loading, ZZZ without a feed symbol or a quote."""
    monkeypatch.setattr(M, "DRAW_S", 0.0)  # (a change shows at the next tick: the tests put quotes in by hand between the hub's own, a second apart)
    monkeypatch.setattr(M.MiniCharts, "fetch_loop", lambda self: None)
    monkeypatch.setattr(hub.candles, "want", lambda *a, **k: None)
    monkeypatch.setattr(hub.candles, "drop", lambda *a, **k: None)
    p = hub.panels[hub.open("minicharts", list="main")]
    assert wait(lambda: hasattr(p, "feed") and p.frame)
    cal = Calendar("crypto", HOL)  # always open, whenever the test runs
    front = orders.Instrument("Future", "/NNQZ6", streamer="/NNQZ26:XCME")
    ents = [{"symbol": s, "instrument-type": k} for s, k in LIST]

    def fill():
        p.lists = [{"name": "main", "watchlist-entries": ents}, {"name": "other", "watchlist-entries": ents[:1]}]
        p.ents, p.shown, p.fronts = ents, "main", {"/NNQ": front}
        p.feeds = {"AAPL": ("AAPL", cal), "MSFT": ("MSFT", cal), "/NNQ": (front.streamer, cal), "QQQ": ("QQQ", cal), "IBM": ("IBM", cal)}
        p.feed.set_symbols(s for s, _ in p.feeds.values())
        p.items = {"AAPL": {"last": "110", "prev-close": "100"}, "MSFT": {"last": "90", "prev-close": "100"},
                   "/NNQZ6": {"last": "25000", "prev-close": "25000"}, "QQQ": {"last": "5", "prev-close": "4", "is-trading-halted": True}}
    on_thread(p, fill)
    t = int(time.time() * 1000) // BAR * BAR - 12 * BAR  # an hour ago
    for s, a, b in (("AAPL", 100.0, 110.0), ("MSFT", 100.0, 90.0), (front.streamer, 25000.0, 25000.0)):
        rows = [[t + k * BAR, a + (b - a) * k / 6, 0, 0, a + (b - a) * (k + 1) / 6, 1] for k in range(6)]
        p.on_bars({"op": "bars", "key": candles.name(s, candles.MINI), "reset": True, "bars": rows})
    seen = int(time.time() * 1000)
    p.on_bars({"op": "feed", "series": {candles.name(s, candles.MINI): {"seen": seen, "error": None, "complete": s != "IBM"}
                                        for s in ("AAPL", "MSFT", front.streamer, "QQQ", "IBM")}})
    assert wait(lambda: (p.parts.get("view") or {}).get("order") and "end" in (p.parts.get("b:/NNQ") or {}))
    return p, t


def test_parts_a_block_per_symbol_in_data_coordinates(tmp_path, monkeypatch):
    with running(tmp_path, monkeypatch) as (hub, _):
        p, t = opened(hub, monkeypatch)
        v = p.parts["view"]
        assert v["order"] == [s for s, _ in LIST] and v["word"] is None and (v["chars"], v["lines"], v["min"]) == (8, 3, 100)
        assert p.parts["lists"] == {"names": ["main", "other"], "list": "main"}
        b, ln = p.parts["b:AAPL"], p.parts["l:AAPL"]
        assert b["c"] == ["AAPL", "", "110.00", "+10.00%"] and b["fg"] == ["fg", "up"] and b["line"] == "up" and b["s"] == "AAPL"
        assert ln["now"] - ln["start"] == M.WINDOW_S * 1000 and ln["cone"] is None  # (too few returns: no band)
        # the line: the six bars close to close from the first one's open, then flat to the feed's last message (its last point, in the b part)
        seg = ln["segs"][-1]
        at = t - ln["start"]
        assert seg[:4] == [at, 100.0, at + BAR, M.sig(100 + 10 / 6)] and seg[-2:] == [at + 6 * BAR, 110.0]
        assert b["end"][1] == 110.0 and b["end"][0] > t + 6 * BAR and (b["lo"], b["hi"]) == (100.0, 110.0)
        assert p.parts["b:MSFT"]["line"] == "dn" and p.parts["b:MSFT"]["fg"] == ["fg", "dn"]
        root = p.parts["b:/NNQ"]  # a root: /NNQ with its month, sent as its contract; unchanged: gray
        assert root["c"][:2] == ["/NNQ", "Z6"] and root["s"] == "/NNQZ6" and root["line"] == "fg" and root["lo"] == root["hi"]
        assert p.parts["b:QQQ"]["word"] == "no trades" and p.parts["b:QQQ"]["c"][3] == "halted" and p.parts["b:QQQ"]["fg"][1] == "dn"
        assert p.parts["b:IBM"]["word"] == "loading" and p.parts["l:IBM"] is None
        zzz = p.parts["b:ZZZ"]  # no feed symbol: no chart, no word; no quote: "-"
        assert zzz["c"] == ["ZZZ", "", "-", "-"] and "word" not in zzz and "line" not in zzz


def test_a_trade_moves_only_the_small_part_and_a_symbol_gone_drops_its_parts(tmp_path, monkeypatch):
    with running(tmp_path, monkeypatch) as (hub, _):
        p, t = opened(hub, monkeypatch)
        on_thread(p, lambda: setattr(p, "frame", (p.frame[0] + 3000, p.frame[1] + 3000)))  # (no step of the window during the test)
        on_thread(p, p.draw)
        line = p.sent["l:AAPL"]
        now = int(time.time() * 1000) // BAR * BAR
        p.on_bars({"op": "bars", "key": candles.name("AAPL", candles.MINI), "reset": False, "bars": [[now, 110.0, 0, 0, 120.0, 1]]})
        assert wait(lambda: p.parts["b:AAPL"]["end"][1] == 120.0)  # the current bar's close: the last point
        assert p.parts["b:AAPL"]["hi"] == 120.0
        if now == int(time.time() * 1000) // BAR * BAR and now > t + 6 * BAR:  # (not across a 5m boundary)
            p.on_bars({"op": "bars", "key": candles.name("AAPL", candles.MINI), "reset": False, "bars": [[now, 110.0, 0, 0, 121.0, 1]]})
            assert wait(lambda: p.parts["b:AAPL"]["end"][1] == 121.0)
            line = line if now == t + 6 * BAR else p.sent["l:AAPL"]
        on_thread(p, lambda: (p.on_session({"op": "quotes", "items": {**p.items, "AAPL": {"last": "95", "prev-close": "100"}}})))
        assert wait(lambda: p.parts["b:AAPL"]["line"] == "dn")  # a quote: the color
        on_thread(p, lambda: p.ev_list({"name": "other"}))
        on_thread(p, lambda: (setattr(p, "ents", p.ents[:1]), setattr(p, "shown", "other"), setattr(p, "dirty", True)))
        assert wait(lambda: p.parts["view"]["order"] == ["AAPL"] and p.parts["b:MSFT"] is None)
        assert p.parts["l:MSFT"] is None and p.parts["lists"]["list"] == "other" and hub.widgets[p.id].state["list"] == "other"


def test_the_placeholders_in_place_of_the_blocks(tmp_path, monkeypatch):
    with running(tmp_path, monkeypatch) as (hub, _):
        p, _t = opened(hub, monkeypatch)
        on_thread(p, lambda: (setattr(p, "ents", []), setattr(p, "dirty", True)))
        assert wait(lambda: p.parts["view"]["word"] == "no symbols" and p.parts["b:AAPL"] is None)
        on_thread(p, lambda: (setattr(p, "list", "gone"), setattr(p, "dirty", True)))
        assert wait(lambda: p.parts["view"]["word"] == "pick a list")
        on_thread(p, lambda: (setattr(p, "lists", []), setattr(p, "dirty", True)))
        assert wait(lambda: p.parts["view"]["word"] == "no watchlists")


def test_old_bars_dim_the_line_and_go_to_the_board(tmp_path, monkeypatch):
    with running(tmp_path, monkeypatch) as (hub, _):
        p, _t = opened(hub, monkeypatch)
        old = int((time.time() - 60) * 1000)
        on_thread(p, lambda: p.feed.since.update({s: time.time() - 60 for s in p.feed.since}))
        p.on_bars({"op": "feed", "series": {candles.name(s, candles.MINI): {"seen": old, "error": "candle feed down", "complete": True}
                                            for s in ("AAPL", "MSFT", "QQQ", "IBM", "/NNQZ26:XCME")}})
        assert wait(lambda: p.parts["b:AAPL"]["line"] == "dim")
        assert p.parts["b:QQQ"]["word"] == "loading"  # (not known to be without trades any more)
        assert wait(lambda: p.link.problems.get("feed") == "mini charts candle feed: candle feed down")


JS_BLOCKS = """() => [...document.querySelectorAll('.mc-b')].map(b => {
  const r = b.getBoundingClientRect(), c = b.querySelector('canvas'), d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
  const seen = {};
  for (let i = 0; i < d.length; i += 4) if (d[i + 3] > 200) seen[[d[i], d[i + 1], d[i + 2]].join(',')] = 1;
  const t = b.querySelector('.mc-t').children;
  return {k: b.dataset.k, left: Math.round(r.left), top: Math.round(r.top), name: t[0].children[0].textContent, tail: t[0].children[1].textContent,
          last: t[1].textContent, lastFg: t[1].className, pct: t[2].textContent, pctFg: t[2].className, word: b.querySelector('.mc-w').textContent,
          colors: Object.keys(seen), cw: c.getBoundingClientRect().width, scaled: c.width / c.getBoundingClientRect().width};
})"""


def test_the_page_shows_a_block_per_symbol_and_reflows(tmp_path, monkeypatch):
    with running(tmp_path, monkeypatch) as (hub, url):
        p, _t = opened(hub, monkeypatch)
        picked = []
        p.pick = lambda sym, **more: picked.append((sym, more))
        with browser_page(url) as page:
            page.wait_for_function("document.querySelectorAll('.mc-b').length == 6")
            page.wait_for_timeout(200)
            blocks = page.evaluate(JS_BLOCKS)
            by = {b["k"]: b for b in blocks}
            assert [b["k"] for b in blocks] == [s for s, _ in LIST]
            a = by["AAPL"]
            assert (a["name"], a["tail"], a["last"], a["pct"]) == ("AAPL", "", "110.00", "+10.00%")
            assert a["lastFg"] == "r fg" and a["pctFg"] == "r up" and a["word"] == ""
            assert "57,255,136" in a["colors"] and "255,92,87" in by["MSFT"]["colors"] and "184,184,184" in by["/NNQ"]["colors"]  # the lines: up, down, unchanged
            assert (by["/NNQ"]["name"], by["/NNQ"]["tail"]) == ("/NNQ", "Z6")
            assert by["QQQ"]["word"] == "no trades" and by["QQQ"]["pct"] == "halted" and by["QQQ"]["colors"] == []
            assert by["IBM"]["word"] == "loading" and (by["ZZZ"]["last"], by["ZZZ"]["pct"], by["ZZZ"]["word"]) == ("-", "-", "")
            # a new panel (14 cells): three blocks per row, a row of blocks 3 lines and half a line under the one above
            assert len({b["top"] for b in blocks}) == 2 and len({b["left"] for b in blocks}) == 3
            assert blocks[3]["left"] == blocks[0]["left"] and blocks[3]["top"] - blocks[0]["top"] == 3 * 18 + 9
            assert blocks[1]["left"] - blocks[0]["left"] == round(a["cw"] + (8 + 2 + 3) * 7) and a["cw"] >= 100
            assert page.evaluate("document.querySelector('.panel[data-id=\"%d\"] .box .val').textContent" % p.id) == "main"
            # a click acts as a watchlist row's: a root gives its contract
            page.click('.mc-b[data-k="/NNQ"]')
            assert wait(lambda: picked == [("/NNQZ6", {"trade": True, "free": True})])
            # narrower (the least width: one block): one per row, the chart at least 100 px
            cell = hub.widgets[p.id].state["cell"]
            hub.set_cell(p.id, [cell[0], cell[1], M.MiniCharts.LEAST[0], cell[3]])
            page.wait_for_function("new Set([...document.querySelectorAll('.mc-b')].map(b => b.style.left)).size == 1")
            narrow = page.evaluate(JS_BLOCKS)
            assert len({b["top"] for b in narrow}) == len(narrow) == 6 and narrow[0]["cw"] >= 100
            assert "57,255,136" in narrow[0]["colors"]  # (drawn again at the new size, from what the page has)
            # the placeholder in place of the blocks: top left
            p.call(lambda: (setattr(p, "ents", []), setattr(p, "dirty", True)))
            page.wait_for_function("document.querySelectorAll('.mc-b').length == 0")
            assert page.evaluate("document.querySelector('.mc .empty').textContent") == "no symbols"
            assert not page.errors


def test_what_is_shown_changing_is_drawn_at_once_a_price_once_a_second(tmp_path, monkeypatch):
    with running(tmp_path, monkeypatch) as (hub, _):
        p, _t = opened(hub, monkeypatch)
        monkeypatch.setattr(M, "DRAW_S", 60.0)
        assert p.parts["b:IBM"]["word"] == "loading"
        on_thread(p, lambda: p.items.update({"AAPL": {"last": "120", "prev-close": "100"}}))
        time.sleep(0.5)
        assert p.parts["b:AAPL"]["c"][2] == "110.00"  # a price: at the next redraw
        seen = int(time.time() * 1000)
        p.on_bars({"op": "feed", "series": {candles.name("IBM", candles.MINI): {"seen": seen, "error": None, "complete": True}}})
        assert wait(lambda: p.parts["b:IBM"]["word"] == "no trades", 2)  # a series all here: at once
        assert p.parts["b:AAPL"]["c"][2] == "120.00"


def test_the_feed_says_whether_a_series_state_changed():
    got = []
    f = M.Feed(lambda series, days: None, got.append)
    f.set_symbols(["AAPL"])
    key = candles.name("AAPL", candles.MINI)
    f.take({"op": "bars", "key": key, "reset": True, "bars": [[1000, 1.0, 0, 0, 2.0, 1]]})
    f.take({"op": "feed", "series": {key: {"seen": int(time.time() * 1000), "error": None, "complete": True}}})
    assert got == [False, True]
