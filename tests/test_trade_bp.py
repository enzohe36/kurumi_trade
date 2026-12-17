from decimal import Decimal as D

import pytest

from kurumi_trade.timing import Backoff, Trouble
from kurumi_trade import orders
from kurumi_trade.widgets import trade


def test_bp_prices_by_order_type():
    q = dict(mid=D("10.05"))
    assert trade.bp_prices(orders.AUTO_MID, "9", "", **q, side_mid=D("10.06")) == [D("10.06")]  # the mid toward the fill side
    assert trade.bp_prices("Limit", "9.50", "", **q) == [D("9.50")]             # its limit
    assert trade.bp_prices("Stop Limit", "9.50", "9.60", **q) == [D("9.50")]
    assert trade.bp_prices("Stop", "", "9.60", **q) == [D("9.60")]              # its stop
    assert trade.bp_prices("Market", "", "", **q, far=D("10.10")) == [D("10.10")]  # the far side (buy: ask, sell: bid)
    assert trade.bp_prices("Market", "", "", **q) is None  # wait for the quote
    assert trade.bp_prices(orders.AUTO_MID, "", "", mid=None) is None  # (no side mid yet)
    assert trade.bp_prices("Limit", "", "", **q) == [q["mid"]]  # empty: it goes out at the mid
    assert trade.bp_prices("Stop Limit", "", "9.60", **q) == [D("9.60")]  # empty: a limit at the stop
    with pytest.raises(ValueError):
        trade.bp_prices(orders.BRACKET, "", "9.60", **q)  # (a bracket's limit has no default)
    with pytest.raises(ValueError):
        trade.bp_prices("Limit", "x", "", **q)
    with pytest.raises(ValueError):
        trade.bp_prices("Stop", "", "", **q)  # (no stop: nothing it would go out at)


def test_bp_change_sign_and_text():
    debit = {"buying-power-effect": {"change-in-buying-power": "11.001", "change-in-buying-power-effect": "Debit"}}
    credit = {"buying-power-effect": {"change-in-buying-power": "12", "change-in-buying-power-effect": "Credit"}}
    assert trade.bp_change(debit) == D("-11.001") and trade.bp_change(credit) == D("12")
    assert trade.bp_text([D("-11.001")]) == "-11.00"
    assert trade.bp_text([D("12")]) == "+12.00"
    assert trade.bp_text([]) == "-" and trade.bp_text(None) == "-"


class _Var:
    def __init__(self, v=""):
        self.v = v

    def get(self):
        return self.v


def _form(inst, bp, mid, kind="Limit", price=None):
    """A Trade with just what available() and load_margin() read (no window)."""
    t = trade.Trade.__new__(trade.Trade)
    t.inst, t.bp, t.type, t.stop = inst, bp, kind, _Var()
    t.margin, t.margin_busy, t.margin_wait, t.bp_err = None, False, Backoff(), Trouble()
    t.instr = lambda: inst
    t.kind = lambda: kind
    t.price_now = lambda: price
    t.quote_price = lambda k: mid
    t.qbtns = {"mid": type("B", (), {"disabled": False})()}  # (a fresh quote)
    return t


def test_equity_option_avail_is_premium_and_fees_without_a_dry_run(monkeypatch):
    monkeypatch.setattr(orders, "margin", lambda *a: pytest.fail("no dry run for an equity option"))
    opt = orders.Instrument("Equity Option", "SPY   261214C00740000", ticks=[(None, D("0.01"))])
    t = _form(opt, D("424.10"), 0.03, price="0.03")
    t.load_margin()
    assert t.margin is None and not t.margin_busy
    assert t.available() == int(D("424.10") / (D("0.03") * 100 + trade.OPTION_FEE)) == 102  # 4.12 each (the dry run's)
    t.bp = D("4.11")
    assert t.available() == 0


def test_futures_margin_goes_out_once_the_quote_is_in_and_backs_off_on_failure(monkeypatch):
    import time
    fut = orders.Instrument("Future", "/MESZ6", D("0.25"))
    calls = []

    def margin(inst, side, p):
        calls.append(p)
        if len(calls) == 1:
            raise OSError("down")
        return D("1500")
    monkeypatch.setattr(orders, "margin", margin)
    t = _form(fut, D("4000"), None)
    t.load_margin()  # no quote yet: nothing
    assert calls == [] and t.available() is None
    t.quote_price = lambda k: 6800.1
    t.load_margin()
    while t.margin_busy:
        time.sleep(0.001)
    assert calls == [D("6800.00")] and t.margin is None and t.margin_wait.left() > 0
    t.load_margin()  # (backing off: not again yet)
    assert len(calls) == 1
    t.margin_wait.until = 0.0
    t.load_margin()
    while t.margin_busy:
        time.sleep(0.001)
    assert t.margin == (D("1500"), D("6800.00")) and t.available() == 2
    t.load_margin()  # once per symbol
    assert len(calls) == 2


def test_an_empty_qty_goes_out_as_the_long_position_else_avail():
    stock = orders.Instrument("Equity", "F")
    t = _form(stock, D("1000"), 10.0, price="10.00")
    t.qty, t.pos = _Var(""), None
    assert t.qty_now() == ""                  # the position isn't loaded yet: none
    t.pos = (D("30"), D("9"))
    assert t.qty_now() == "30"                # long: the position
    t.pos = (D("-30"), D("9"))
    assert t.qty_now() == "100"               # short (or flat): avail
    t.pos = (D("0"), None)
    assert t.qty_now() == "100"
    t.bp = D("5")
    assert t.qty_now() == ""                  # avail 0: none
    t.qty = _Var(" 7 ")
    assert t.qty_now() == "7"                 # typed: as typed


def test_avail_from_the_live_price_needs_a_fresh_quote():
    t = _form(orders.Instrument("Equity", "F"), D("1000"), 10.0, kind="Market")
    assert t.available() == 100
    t.qbtns["mid"].disabled = True  # an old quote: no avail (nor a quantity from it)
    assert t.available() is None
