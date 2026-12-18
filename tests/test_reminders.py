import threading
from datetime import date, datetime, timezone

from kurumi_trade import market, reminders as R
from kurumi_trade.timing import Trouble
from kurumi_trade.widgets import portfolio as P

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
        ("2026-12-24", "closing only 12/24", "/MBTF7")]  # 4 trading days ahead; still the more traded
    far = item("/MBTF7", "2027-01-29")
    assert R.future_lines(far, [far], {}, CAL, date(2026, 12, 18)) == []
    assert R.future_lines(far, [far], {}, CAL, date(2027, 1, 22)) == [("2027-01-29", "closing only 01/29", "/MBTF7")]
    cl = item("/CLF7", "2026-12-21", "2026-12-14", closing=True)
    assert R.future_lines(cl, [cl], {}, CAL, date(2026, 12, 18)) == [("2026-12-14", "closing only", "/CLF7")]


def test_an_option_on_its_last_trading_day():
    assert R.option_line(".SPX", "2026-12-17", date(2026, 12, 17)) == ("2026-12-17", "last trading day", ".SPX")
    assert R.option_line(".SPX", "2026-12-17", date(2026, 12, 16)) is None
    assert R.option_line(".SPX", None, date(2026, 12, 17)) is None


class Canvas:
    """Records what is drawn (a stand-in for the portfolio's canvas)."""
    def __init__(self, w, h):
        self.size, self.items = (w, h), []

    def winfo_width(self):
        return self.size[0]

    def winfo_height(self):
        return self.size[1]

    def create_text(self, x, y, **k):
        self.items.append(("text", y, k.get("text"), k.get("fill")))
        return len(self.items)

    def create_line(self, *a, **k):
        self.items.append(("line", a[1], None, None))
        return len(self.items)

    def create_rectangle(self, *a, **k):
        return 0

    def find_withtag(self, tag):
        return []

    def __getattr__(self, name):
        return lambda *a, **k: None


class Label:
    def winfo_width(self):
        return 400

    def configure(self, **k):
        pass


def portfolio(h, positions, last_days):
    w = P.Portfolio.__new__(P.Portfolio)
    w.cv, w.summary, w.rh, w.cw, w.font = Canvas(400, h), Label(), 20, 8, None
    w.positions, w.balances, w.marks, w.insts, w.stale = positions, {}, {}, {}, False
    w.pos = w.top = w.rpos = w.rtop = 0
    w.hover, w.carry = None, None
    w.listings, w.cal, w.last_days, w.rem_err = {}, CAL, last_days, Trouble()
    w.bars_lock = threading.Lock()
    w.daily, w.daily_seen, w.daily_err, w.daily_done = {}, {}, {}, set()
    return w


def test_the_reminders_give_way_first_then_the_positions_down_to_3_rows(monkeypatch):
    opts = [f".SPY261218C{600 + i}" for i in range(6)]
    pos = [{"symbol": s, "instrument-type": "Equity Option", "quantity": "1", "multiplier": "100"} for s in opts]
    days = {s: "2026-12-18" for s in opts}
    monkeypatch.setattr(R, "trade_date", lambda now: date(2026, 12, 18))
    now = et(2026, 12, 18, 12, 0)
    monkeypatch.setattr(P.time, "time", lambda: now)

    def rows_drawn(h):
        w = portfolio(h, pos, days)
        w.draw()
        line = next(y for kind, y, *_ in w.cv.items if kind == "line")
        texts = [(y, t) for kind, y, t, _ in w.cv.items if kind == "text"]
        return len({y for y, t in texts if y < line}), sum(t == "last trading day" for y, t in texts)

    assert rows_drawn(20 * 15) == (7, 6)    # room for all: header + 6 positions, 6 reminders
    assert rows_drawn(20 * 11) == (7, 3)    # shorter: the reminders give way first, down to 3
    assert rows_drawn(20 * 9) == (5, 3)     # shorter still: then the positions (they scroll)


def test_placeholders_loading_then_no_reminders():
    pos = [{"symbol": ".SPY261218C600", "instrument-type": "Equity Option", "quantity": "1", "multiplier": "100"}]
    w = portfolio(300, pos, {})
    w.draw()
    assert ("loading", P.ui.DIM) in [(t, f) for k, y, t, f in w.cv.items if k == "text"]  # its date not read yet
    w = portfolio(300, pos, {".SPY261218C600": "2027-01-15"})
    w.draw()
    assert ("no reminders", P.ui.DIM) in [(t, f) for k, y, t, f in w.cv.items if k == "text"]


def test_the_positions_take_the_extra_height():
    pos = [{"symbol": ".SPY261218C600", "instrument-type": "Equity Option", "quantity": "1", "multiplier": "100"}]
    w = portfolio(300, pos, {".SPY261218C600": "2027-01-15"})
    w.draw()
    assert w.split == 300 - 3 * 20  # "no reminders": 3 rows at the bottom, the rest the positions'


def test_at_the_least_height_the_positions_keep_3_rows_and_the_reminders_give_up_the_rest(monkeypatch):
    opts = [f".SPY261218C{600 + i}" for i in range(8)]
    pos = [{"symbol": s, "instrument-type": "Equity Option", "quantity": "1", "multiplier": "100"} for s in opts]
    monkeypatch.setattr(R, "trade_date", lambda now: date(2026, 12, 18))
    now = et(2026, 12, 18, 12, 0)
    monkeypatch.setattr(P.time, "time", lambda: now)
    w = portfolio(2 * 3 * 20 + P.RULE_PX - 2, pos, {s: "2026-12-18" for s in opts})  # 3 + 3 rows less 2 px
    w.draw()
    line = next(y for kind, y, *_ in w.cv.items if kind == "line")
    assert w.split == 3 * 20 + P.RULE_PX  # the positions: 3 rows (header + 2)
    assert len({y for k, y, t, _ in w.cv.items if k == "text" and y < line}) == 3
    assert sum(t == "last trading day" for k, y, t, _ in w.cv.items) == 3  # the third cut by 2 px, still drawn
