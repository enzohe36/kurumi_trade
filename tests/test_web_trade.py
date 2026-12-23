"""The trade panel (panels/trade.py): the form's rules, its orders through the session, and the page drawing it. Offline: symbol lookups, session times and dry runs are faked; nothing is placed."""
import threading
import time
from decimal import Decimal as D

import pytest

from kurumi_trade import orders
from kurumi_trade.panels import trade
from kurumi_trade.timing import Backoff, Trouble
from webhelp import browser_page, panel, running

NOW = {"session": "regular"}  # the session open "now" (orders.session_at)
DEBIT = {"buying-power-effect": {"change-in-buying-power": "11.71", "change-in-buying-power-effect": "Debit"}}


def wait(cond, s=3.0):
    end = time.time() + s
    while time.time() < end:
        v = cond()
        if v:
            return v
        time.sleep(0.01)
    return cond()


@pytest.fixture
def desk(monkeypatch, lookups):
    """Offline: lookups (F a stock, /ES a future), tastytrade's session times, the trigger lookup, dry runs (desk: the bodies dry run)."""
    dry = []
    NOW["session"] = "regular"
    monkeypatch.setattr(orders, "load_hours", lambda: None)
    monkeypatch.setattr(orders, "session_at", lambda inst, allowed=None, t=None: NOW["session"])
    monkeypatch.setattr(orders, "trigger", lambda raw: (raw.upper(), "Equity"))
    monkeypatch.setattr(orders, "preview", lambda body: dry.append(body) or DEBIT)
    monkeypatch.setattr(trade, "TYPING", 0)
    return dry


def opened(state=None, quote=("11.70", "11.71"), symbol="F"):
    """(panel, hub): a trade panel showing symbol, its first quote in (not running: tick() and dispatch() drive it)."""
    p, hub = panel("trade", {"symbol": symbol, **(state or {})})
    assert wait(lambda: p.resolved)
    p.tick()
    if quote:
        p.dispatch({"op": "quote", "symbol": p.symbol, "bid": quote[0], "ask": quote[1]})
    return p, hub


def ev(p, name, **m):
    p.dispatch({"op": "ev", "ev": name, **m})


def account(p, qty=None, bp="1000"):
    pos = [] if qty is None else [{"symbol": p.symbol, "instrument-type": p.inst.type, "quantity": str(abs(qty)),
                                   "quantity-direction": "Short" if qty < 0 else "Long", "average-open-price": "11.00"}]
    p.dispatch({"op": "account", "positions": pos, "balances": {"equity-buying-power": bp, "derivative-buying-power": bp}})


def api_order(oid=7, status="Routed", **kw):
    return {"id": oid, "legs": [{"symbol": "F", "action": "Buy to Open", "quantity": 1, "instrument-type": "Equity", "fills": []}],
            "order-type": "Limit", "time-in-force": "Day", "price": "11.71", "status": status, **kw}


def reply(p, hub, **r):
    p.dispatch({"op": "reply", "ref": hub.sent("order")[-1]["ref"], **r})


def lines(p):
    """The status section's order lines (without what the buttons' dry runs say of the form: said())."""
    mine = {text for _, text, _ in p.notes}
    return [l["text"] for l in p.parts["msgs"]["lines"] if l["text"] not in mine]


def said(p):
    """The status section's lines of the form as it is: the dry runs' refusals and warnings."""
    mine = {text for _, text, _ in p.notes}
    return [l["text"] for l in p.parts["msgs"]["lines"] if l["text"] in mine]


# ---- the buying power effect and avail (tests/test_trade_bp.py) ----
def test_bp_change_sign_and_text():
    debit = {"buying-power-effect": {"change-in-buying-power": "11.001", "change-in-buying-power-effect": "Debit"}}
    credit = {"buying-power-effect": {"change-in-buying-power": "12", "change-in-buying-power-effect": "Credit"}}
    assert trade.bp_change(debit) == D("-11.001") and trade.bp_change(credit) == D("12")
    assert trade.bp_text({"amount": D("-11.001")}) == "-11.00"
    assert trade.bp_text({"amount": D("12")}) == "+12.00"
    assert trade.bp_text({"amount": None}) == "-" and trade.bp_text(None) == "-"
    assert trade.bp_text({"amount": D("-5"), "refused": "no"}) == "refused"


def _form(inst, bp, mid, kind="Limit", price=None):
    """A Trade with just what available() and load_margin() read (no hub)."""
    t = trade.Trade.__new__(trade.Trade)
    t.inst, t.bp, t.type, t.stop = inst, bp, kind, trade.Field()
    t.margin, t.margin_busy, t.margin_wait, t.bp_err, t.margin_no = None, False, Backoff(), Trouble(), False
    t.instr = lambda: inst
    t.price_now = lambda: price
    t.quote_price = lambda k: mid
    t.quote_old = False  # (a fresh quote)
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


def test_a_refused_margin_dry_run_is_an_answer_and_another_symbols_is_dropped(monkeypatch):
    """A contract that is closing only (/MBTF7): tastytrade refuses the margin dry run. No board problem (it is its answer), no avail, not asked again; and a failure that comes back after the symbol changed isn't the new symbol's ("buying power: … /MBTF7 is now closing only" stood on the board under GOOGL)."""
    from kurumi_trade.api import ApiError
    fut = orders.Instrument("Future", "/MBTF7", D("5"))
    calls = []

    def refused(inst, side, p):
        calls.append(p)
        raise ApiError(422, "This expiration cycle for /MBTF7 is now closing only")
    monkeypatch.setattr(orders, "margin", refused)
    t = _form(fut, D("4000"), 90000.0)
    for _ in range(2):
        t.load_margin()
        while t.margin_busy:
            time.sleep(0.001)
    assert len(calls) == 1 and t.margin_no and t.margin is None and not t.bp_err.error and t.available() is None

    def down(inst, side, p):
        t.inst = orders.Instrument("Equity", "GOOGL")  # (the symbol changes while the dry run is out)
        raise OSError("down")
    monkeypatch.setattr(orders, "margin", down)
    t = _form(fut, D("4000"), 90000.0)
    t.load_margin()
    while t.margin_busy:
        time.sleep(0.001)
    assert not t.bp_err.error and not t.margin_wait.left()


def test_futures_margin_goes_out_once_the_quote_is_in_and_backs_off_on_failure(monkeypatch):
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
    t.qty, t.pos = trade.Field(""), None
    assert t.qty_now() == ""                  # the position isn't loaded yet: none
    t.pos = (D("30"), D("9"))
    assert t.qty_now() == "30"                # long: the position
    t.pos = (D("-30"), D("9"))
    assert t.qty_now() == "100"               # short (or flat): avail
    t.pos = (D("0"), None)
    assert t.qty_now() == "100"
    t.bp = D("5")
    assert t.qty_now() == ""                  # avail 0: none
    t.qty = trade.Field(" 7 ")
    assert t.qty_now() == "7"                 # typed: as typed


def test_avail_from_the_live_price_needs_a_fresh_quote():
    t = _form(orders.Instrument("Equity", "F"), D("1000"), 10.0, kind="Market")
    assert t.available() == 100
    t.quote_old = True  # an old quote: no avail (nor a quantity from it)
    assert t.available() is None


# ---- quotes (tests/test_trade_quotes.py) ----
def test_pushed_quotes_count_only_for_the_current_symbol():
    sent = []
    t = trade.Trade.__new__(trade.Trade)
    t.net, t.quote = {"sym": None, "ok_at": 0.0, "err": None}, {}
    t.link = type("L", (), {"send": lambda self, m: sent.append(m)})()
    t.watch(orders.Instrument("Equity", "SPY"))
    assert sent == [{"op": "quote", "symbol": "SPY"}] and t.quote == {}
    t.on_quote({"op": "quote", "symbol": "AAPL", "bid": "352.68", "ask": "353.00"})  # the last symbol's
    assert t.quote == {}
    t.on_quote({"op": "quote", "symbol": "SPY", "bid": "722.70", "ask": "722.74", "bid_size": "300", "ask_size": None})
    assert t.quote == {"bidPrice": 722.70, "askPrice": 722.74, "bidSize": "300", "askSize": None}
    assert t.net["err"] is None
    t.on_quote({"op": "quote", "symbol": "SPY", "error": "timed out"})  # keeps the last quote
    assert t.quote["bidPrice"] == 722.70 and t.net["err"] == "timed out"


def test_each_panel_keeps_its_own_quote(desk):
    """Panels share a process (the widgets each had their own): a quote is its panel's only."""
    a, _ = opened(quote=("11.70", "11.71"))
    b, _ = opened(quote=None, symbol="SPY")
    assert a.quote["bidPrice"] == 11.70 and b.quote == {} and a.net is not b.net
    assert a.parts["form"]["cells"]["mid"] == "11.705" and b.parts["form"]["cells"]["mid"] == "-"


def test_a_quote_click_never_touches_the_stop():
    t = trade.Trade.__new__(trade.Trade)
    t.price, t.stop, t.type = trade.Field(), trade.Field("11.50"), "Stop"
    t.set_type = lambda k: setattr(t, "type", k)
    t.quote_price = lambda k: {"bid": D("11.60"), "ask": D("11.62")}[k]
    t.exact_text = lambda v: f"{v:f}"
    t.use_price("bid")  # a stop order: nothing
    assert (t.type, t.price.get(), t.stop.get()) == ("Stop", "", "11.50")
    t.type = "Stop Limit"
    t.use_price("ask")  # the limit only
    assert (t.price.get(), t.stop.get()) == ("11.62", "11.50")
    t.type = "Market"
    t.use_price("bid")
    assert (t.type, t.price.get(), t.stop.get()) == ("Limit", "11.60", "11.50")


# ---- the form ----
def test_a_new_panel_shows_the_default_form_and_reports_its_symbol(desk):
    p, hub = opened()
    f = p.parts["form"]
    assert p.parts["title"] == "F" and p.parts["box:box"]["symbol"] == "F"
    assert hub.sent("hello") == [] and hub.sent("quote")[-1]["symbol"] == "F"  # (hello: the running panel's)
    assert {"symbol": "F"} in [m["state"] for m in hub.sent("state")]  # the layout restores it, the group follows
    assert f["type"] == orders.AUTO_MID and [c for _, c in p.parts["conf"]["types"]] == ["mid", "mkt", "lmt", "stp", "stl"]
    assert f["rows"] == {"type": True, "after": True, "price": False, "stop": False, "session": True, "if": True, "last": True}
    assert p.parts["box:if"]["symbol"] == "" and p.parts["box:if"]["hint"] == "F"  # the if box's default, dim: the traded symbol
    assert f["cells"] == {"bid": "11.70", "mid": "11.705", "ask": "11.71", "pos": "pos -", "avail": "avail -"}
    assert f["tif"] == {"value": "day", "demo": True} and f["sess"] == {"value": "regular", "demo": True, "off": []}
    assert all(v["text"] == "" for v in f["f"].values()) and f["f"]["price"]["hint"] == "" and len(f["f"]["after"]["hint"]) == 14
    assert p.parts["msgs"] == {"lines": [], "empty": "no order status"}
    assert f["busy"] is False and f["bp"]["buy"] == {"text": "-", "dim": True}


def test_least_height_is_the_form_the_rule_and_three_status_rows():
    assert trade.FORM_PX == 296 and trade.LEAST_PX == 420  # (whole cells: exactly 3 status rows at the least height)
    assert trade.Trade.CELLS == (5, 14) and trade.Trade.LEAST == (5, 14)  # 420 px: whole cells


def test_a_type_empties_the_boxes_it_grays_out_and_a_later_one_brings_them_back(desk):
    p, hub = opened()
    ev(p, "type", t="Limit")
    ev(p, "input", f="price", text="11.50")
    ev(p, "input", f="after", text="15:30")
    f = p.parts["form"]
    assert f["type"] == "Limit" and f["rows"]["price"] and not f["rows"]["stop"] and f["rows"]["after"]
    assert f["f"]["price"] == {"text": "11.50", "rev": p.price.rev, "hint": "11.50", "on": True}
    ev(p, "type", t="Market")  # lmt -> mkt drops the price; the send time stays (mid, mkt, lmt can have one)
    f = p.parts["form"]
    assert f["f"]["price"]["text"] == "" and not f["f"]["price"]["on"] and f["f"]["after"]["text"] == "15:30"
    ev(p, "type", t="Stop Limit")  # a type that uses the box again: it comes back (a misclick undoes)
    f = p.parts["form"]
    assert f["f"]["price"]["text"] == "11.50" and f["f"]["stop"]["on"] and f["f"]["after"]["text"] == "" and not f["rows"]["after"]  # (stl: no send time)
    ev(p, "type", t=orders.AUTO_MID)  # mid: no price; its send time back
    f = p.parts["form"]
    assert [f["f"][k]["text"] for k in ("price", "after")] == ["", "15:30"] and f["rows"]["after"]
    ev(p, "type", t="Stop Limit")
    ev(p, "input", f="stop", text="11")
    ev(p, "reset")  # the boxes emptied, the type kept; what was emptied is forgotten with the form
    assert p.type == "Stop Limit" and [p.price.get(), p.stop.get(), p.qty.get()] == ["", "", ""]
    ev(p, "type", t="Limit")
    assert p.parts["form"]["f"]["price"]["text"] == "" and p.parts["form"]["f"]["after"]["text"] == ""
    assert hub.sent("state")[-1]["state"]["type"] == "Limit"
    ev(p, "type", t="Nonsense")
    assert p.type == "Limit"


def test_a_grayed_box_takes_no_text(desk):
    p, hub = opened()
    ev(p, "input", f="price", text="11.50")  # under mid: grayed
    ev(p, "step", f="stop", d=1)
    assert p.price.get() == "" and p.stop.get() == ""
    ev(p, "type", t="Stop")
    ev(p, "input", f="gte", text="12")       # under stp: grayed
    assert p.gte_price.get() == ""
    ev(p, "input", f="qty", text="x" * 500)
    assert len(p.qty.get()) == trade.TEXT_MAX


def test_dim_values_follow_the_quote_the_clock_and_the_account(desk):
    p, hub = opened()
    ev(p, "type", t="Limit")
    f = p.parts["form"]
    assert f["f"]["price"]["hint"] == "11.705"  # the mid now, exact
    assert len(f["f"]["after"]["hint"]) == len("12/18 09:45:00") and f["f"]["qty"]["hint"] == ""  # (the position isn't loaded)
    account(p, qty=30)
    assert p.parts["form"]["f"]["qty"]["hint"] == "30" and p.parts["form"]["cells"]["pos"] == "pos 30"
    account(p, qty=None)
    assert p.parts["form"]["f"]["qty"]["hint"] == "85" and p.parts["form"]["cells"]["avail"] == "avail 85"  # 1000 / 11.705
    p.dispatch({"op": "quote", "symbol": "F", "bid": "11.72", "ask": "11.74"})
    assert p.parts["form"]["f"]["price"]["hint"] == "11.73"
    ev(p, "type", t="Stop Limit")
    ev(p, "input", f="stop", text="11.20")
    assert p.parts["form"]["f"]["price"]["hint"] == "11.20"  # a limit at the stop
    ev(p, "type", t="Limit")
    p.net["ok_at"] -= 10  # the quote stops coming: no dim price, bid / mid / ask off, the board says why
    p.tick()
    f = p.parts["form"]
    assert f["old"] and f["f"]["price"]["hint"] == "" and f["cells"]["avail"] == "avail -"
    assert hub.sent("health")[-1]["problems"] == {"quote": "quote: no update"}
    ev(p, "use", k="mid")
    assert p.price.get() == ""  # (off: not usable)


def test_bid_mid_ask_and_pos_avail_clicks(desk):
    p, hub = opened()
    account(p, qty=-30)
    ev(p, "use", k="mid")  # mid -> lmt, the price taken, exact
    assert p.type == "Limit" and p.price.get() == "11.705"
    ev(p, "use", k="pos")
    assert p.qty.get() == "30"
    ev(p, "use", k="avail")
    assert p.qty.get() == "85"
    ev(p, "type", t="Stop")
    ev(p, "use", k="ask")  # under stp: nothing
    assert p.price.get() == "" and p.stop.get() == ""


def test_steppers(desk):
    p, hub = opened()
    ev(p, "type", t="Limit")
    ev(p, "step", f="price", d=1)  # empty: from the dim mid, to the tick on that side
    assert p.price.get() == "11.71"
    ev(p, "step", f="price", d=1)
    ev(p, "step", f="price", d=-1)
    ev(p, "step", f="price", d=-1)
    assert p.price.get() == "11.70"
    account(p, qty=30)
    ev(p, "step", f="qty", d=1)  # empty: from its dim value
    assert p.qty.get() == "31"
    ev(p, "type", t="Stop")
    ev(p, "step", f="stop", d=-1)  # an empty stop: the mid on the nearest tick
    assert p.stop.get() == "11.71"


def test_typed_text_keeps_its_revision_and_the_panels_own_changes_bump_it(desk):
    """The page overwrites a box being typed in only when its revision changed: typing must not change it, the panel's own changes must."""
    p, hub = opened()
    ev(p, "type", t="Limit")
    rev = p.parts["form"]["f"]["price"]["rev"]
    for text in ("1", "11", "11.", "11.5"):
        ev(p, "input", f="price", text=text)
        assert p.parts["form"]["f"]["price"] == {"text": text, "rev": rev, "hint": text, "on": True}
    p.dispatch({"op": "quote", "symbol": "F", "bid": "11.60", "ask": "11.70"})  # (nor does anything that isn't a change of the box)
    p.tick()
    assert p.parts["form"]["f"]["price"]["rev"] == rev
    ev(p, "step", f="price", d=1)  # a stepper
    assert p.parts["form"]["f"]["price"]["text"] == "11.51" and (r1 := p.parts["form"]["f"]["price"]["rev"]) > rev
    ev(p, "use", k="bid")  # a bid / mid / ask click
    assert p.parts["form"]["f"]["price"]["text"] == "11.60" and (r2 := p.parts["form"]["f"]["price"]["rev"]) > r1
    ev(p, "type", t="Market")  # a type switch emptying it
    assert p.parts["form"]["f"]["price"]["text"] == "" and (r3 := p.parts["form"]["f"]["price"]["rev"]) > r2
    ev(p, "type", t="Limit")  # (and bringing it back)
    assert p.parts["form"]["f"]["price"]["text"] == "11.60" and (r4 := p.parts["form"]["f"]["price"]["rev"]) > r3
    ev(p, "reset")
    assert p.parts["form"]["f"]["price"]["text"] == "" and (r5 := p.parts["form"]["f"]["price"]["rev"]) > r4
    p.dispatch({"op": "set", "symbol": "F", "reset": True, "form": {"quantity": "5", "type": "Limit", "tif": "Day", "price": "11.9"}})  # an orders row
    assert wait(lambda: p.resolved)
    p.tick()
    assert p.parts["form"]["f"]["price"]["text"] == "11.9" and p.parts["form"]["f"]["price"]["rev"] > r5
    qrev = p.parts["form"]["f"]["qty"]["rev"]
    ev(p, "input", f="qty", text="6")
    assert p.parts["form"]["f"]["qty"] == {"text": "6", "rev": qrev, "hint": "", "on": True}
    assert hub.sent("state")[-1]["state"] == {"quantity": "6"}


def test_sessions(desk):
    p, hub = opened()
    assert p.session_now() == "regular" and p.api_tif() == "Day" and not p.regular_only()
    NOW["session"] = "extended"
    p.tick()
    assert p.parts["form"]["sess"] == {"value": "extended", "demo": True, "off": []}  # following the clock, dim
    ev(p, "type", t="Market")  # regular hours only: the others can't be picked, none open: empty
    assert p.regular_only() and p.parts["form"]["sess"] == {"value": "", "demo": True, "off": ["extended", "overnight"]}
    ev(p, "sess", v="extended")
    assert p.session is None  # (refused: off)
    ev(p, "type", t="Limit")
    ev(p, "sess", v="overnight")
    assert p.parts["form"]["sess"] == {"value": "overnight", "demo": False, "off": []} and p.api_tif() == "Ext Overnight"
    ev(p, "tif", v="gtc")
    assert p.parts["form"]["tif"] == {"value": "gtc", "demo": False} and p.api_tif() == "GTC Ext Overnight"
    assert hub.sent("state")[-1]["state"] == {"tif": "GTC Ext Overnight", "session": "overnight"}
    ev(p, "type", t="Stop")  # a type that can't use the session picked drops it; a later one gets it back
    assert p.session is None and p.parts["form"]["sess"]["value"] == ""
    ev(p, "type", t="Stop Limit")  # regular hours only too: rejected once placed with an extended time in force
    assert p.regular_only() and p.session is None and p.sessions_off() == ["extended", "overnight"]
    ev(p, "type", t="Limit")
    assert p.session == "overnight"
    p.allowed = ["regular", "extended"]  # sessions the symbol doesn't trade in: off
    assert p.sessions_off() == ["overnight"]
    ev(p, "reset")
    assert (p.tif, p.session, p.tif_set) == ("day", None, False)


def test_futures_have_no_session(desk):
    p, hub = opened(symbol="/ES", quote=("7000.25", "7000.75"))
    f = p.parts["form"]
    assert p.symbol == "/ESZ6" and not f["rows"]["session"] and f["sess"]["value"] == "" and p.api_tif() == "Day"
    assert f["cells"]["mid"] == "7000.50" and f["cells"]["bid"] == "7000.25"


# ---- conditional orders ----
def cond(p, symbol="AAPL"):
    ev(p, "pick", box="if", text=symbol)
    assert wait(lambda: p.cond_resolved)
    p.tick()


def held_row(n=1, **kw):
    """A conditional order as the session's orders list shows it."""
    from kurumi_trade.conditions import Conditions
    return Conditions.row({"id": f"if-{n}", "status": "waiting", "time": "t", "symbol": "F", "itype": "Equity", "side": "buy",
                           "quantity": 1, "closing": False, "type": "Limit", "price": "11.71", "life": "day", "session": None,
                           "cond": {"symbol": "AAPL", "instrument-type": "Equity", "comparator": "lte", "threshold": "300"}, **kw})


def test_an_if_symbol_and_one_price_make_a_conditional_order_of_the_type_picked(desk):
    p, hub = opened()
    account(p, qty=None)
    ev(p, "type", t="Limit")
    assert p.parts["form"]["f"]["price"]["hint"] == "11.705"
    cond(p)
    f = p.parts["form"]
    assert p.type == "Limit" and p.cond == ("AAPL", "Equity") and f["rows"]["last"] and p.parts["box:if"]["symbol"] == "AAPL"
    assert f["f"]["price"]["hint"] == ""  # no dim mid: it goes out later
    ev(p, "input", f="after", text="15:30")  # with a send time too: watched from then on
    ev(p, "input", f="lte", text="300")
    ev(p, "input", f="qty", text="1")
    assert p.cond_prices() == {"lte": "300"} and p.held()
    ev(p, "place", side="buy")
    assert hub.sent("order")[-1]["price"] == ""  # (sent to be refused: "price: none entered")
    reply(p, hub, ok=False, error="price: none entered")
    ev(p, "input", f="price", text="11.705")
    ev(p, "sess", v="extended")
    NOW["session"] = None  # (closed now: a conditional order isn't refused for that)
    ev(p, "place", side="buy")
    req = hub.sent("order")[-1]
    assert {k: v for k, v in req.items() if k not in ("op", "ref", "id")} == \
        {"symbol": "F", "side": "buy", "quantity": "1", "type": "Limit", "tif": "Day", "price": "11.71",
         "if_symbol": "AAPL", "if_lte": "300", "session": "extended", "after": "15:30"}
    assert lines(p) == ["placing buy 1 F limit 11.71 (11.705 to the tick) after 15:30 if AAPL ≤ 300"]
    reply(p, hub, ok=True, conditional=[held_row()])
    assert p.last_oids == ["if-1"] and lines(p)[-1] == "buy to open 1 F limit 11.71 day if AAPL ≤ 300: waiting" and not p.busy
    # the order it places once the condition is met is followed too (its origin)
    placed = {**orders.summary(api_order(7, "Live")), "origin": "if-1"}
    p.dispatch({"op": "orders", "orders": [placed]})
    assert lines(p)[-1] == "buy to open 1 F limit 11.71 day: live"
    ev(p, "type", t="Stop")  # stp, stl rest at tastytrade: no condition; it comes back with a later type
    f = p.parts["form"]
    assert p.cond is None and p.parts["box:if"]["symbol"] == "" and p.lte_price.get() == ""
    assert not f["rows"]["if"] and not f["rows"]["last"] and not f["rows"]["after"]
    ev(p, "type", t=orders.AUTO_MID)  # mid can have one
    assert p.cond == ("AAPL", "Equity") and p.lte_price.get() == "300" and p.type == orders.AUTO_MID
    ev(p, "pick", box="if", text="")  # the if box emptied and confirmed: no condition, its prices gone
    assert p.cond is None and p.lte_price.get() == "" and not p.cond_prices() and p.after_at.get() == "15:30"  # (the send time is its own)
    ev(p, "type", t="Limit")
    assert p.parts["form"]["rows"]["after"] and p.after_at.get() == "15:30"  # (back once it can have one again)


def test_a_price_alone_makes_it_conditional_on_the_traded_symbol(desk):
    p, hub = opened()
    account(p, qty=10)
    ev(p, "type", t="Market")
    assert not p.held()
    ev(p, "input", f="lte", text="10")  # the ≤ box filled: conditional, on the if box's default
    assert p.held() and p.cond is None
    ev(p, "place", side="sell")
    req = hub.sent("order")[-1]
    assert {k: v for k, v in req.items() if k not in ("op", "ref", "id")} == \
        {"symbol": "F", "side": "sell", "quantity": "10", "type": "Market", "tif": "Day", "if_symbol": "F", "if_lte": "10"}
    assert lines(p) == ["placing sell 10 (pos) F market if F ≤ 10"]
    reply(p, hub, ok=False, error="x")
    ev(p, "input", f="lte", text="")  # emptied: an ordinary order again, sent now
    NOW["session"] = "regular"
    ev(p, "place", side="sell")
    req = hub.sent("order")[-1]
    assert "if_symbol" not in req and "after" not in req and not p.held()
    reply(p, hub, ok=False, error="x")
    ev(p, "input", f="after", text="15:30")  # a send time alone: held by the server too, no condition
    NOW["session"] = None  # (closed now: it isn't refused for that)
    ev(p, "place", side="sell")
    req = hub.sent("order")[-1]
    assert p.held() and {k: v for k, v in req.items() if k not in ("op", "ref", "id")} == \
        {"symbol": "F", "side": "sell", "quantity": "10", "type": "Market", "tif": "Day", "after": "15:30"}
    assert lines(p) == ["placing sell 10 (pos) F market after 15:30"]


def test_an_options_default_if_symbol_is_its_underlying(desk, monkeypatch):
    opt = orders.Instrument("Equity Option", "SPY   261218C00700000")
    opt.underlying = "SPY"
    monkeypatch.setattr(orders, "instrument", lambda s: opt)
    p, hub = opened(symbol=".SPY261218C700")
    assert p.parts["box:if"]["hint"] == "SPY" and p.cond_symbol() == "SPY"


def test_an_if_symbol_without_a_price_is_sent_to_be_refused(desk):
    p, hub = opened()
    cond(p)
    ev(p, "input", f="qty", text="1")
    ev(p, "place", side="buy")
    req = hub.sent("order")[-1]
    assert req["if_price"] == "" and req["type"] == orders.AUTO_MID  # (the session names it: "condition price: none entered")


def test_both_prices_make_two_conditional_orders(desk):
    p, hub = opened()
    account(p, qty=10)
    cond(p, "F")
    ev(p, "type", t="Market")
    ev(p, "input", f="gte", text="13")
    ev(p, "input", f="lte", text="10")
    f = p.parts["form"]
    assert f["type"] == "Market" and f["rows"]["type"] and not f["rows"]["price"] and not f["rows"]["stop"]
    ev(p, "type", t="Limit")  # the type buttons stay usable
    ev(p, "type", t="Market")
    NOW["session"] = None  # closed: it waits for regular hours
    ev(p, "tif", v="gtc")
    ev(p, "place", side="sell")
    req = hub.sent("order")[-1]
    assert {k: v for k, v in req.items() if k not in ("op", "ref", "id")} == \
        {"symbol": "F", "side": "sell", "quantity": "10", "type": "Market", "tif": "GTC", "if_symbol": "F",
         "if_gte": "13", "if_lte": "10"}
    assert lines(p) == ["placing sell 10 (pos) F market if F ≥ 13 / if F ≤ 10"]
    rows = [held_row(n, side="sell", closing=True, quantity=10, type="Market", price=None, life="gtc",
                     cond={"symbol": "F", "instrument-type": "Equity", "comparator": c, "threshold": v})
            for n, (c, v) in enumerate((("gte", "13"), ("lte", "10")), 1)]
    reply(p, hub, ok=True, conditional=rows)
    assert p.last_oids == ["if-1", "if-2"] and len(lines(p)) == 3
    assert lines(p)[2] == "sell to close 10 F market gtc if F ≤ 10: waiting"
    # the first to trigger closes the position; the other is cancelled by the server
    p.dispatch({"op": "orders", "orders": [{**rows[1], "status": "Cancelled", "cancellable": False,
                                            "error": "position is 0: nothing left for it to close"}]})
    assert lines(p)[-2:] == ["cancelled", "position is 0: nothing left for it to close"]


def test_an_orders_row_of_a_conditional_order_fills_it_in(desk):
    from kurumi_trade.panels.orders import form_of
    p, hub = opened()
    ev(p, "type", t="Limit")
    ev(p, "input", f="price", text="1")
    row = held_row(side="sell", closing=True, quantity=10, type="Market", price=None, life="gtc", session=None,
                   cond={"symbol": "F", "instrument-type": "Equity", "comparator": "gte", "threshold": "13"})
    form = form_of(row)
    assert form["session_pick"] is None and form["tif"] == "GTC"
    p.dispatch({"op": "set", "symbol": "F", "reset": True, "form": form})
    assert p.parts["box:box"]["picked"] == "F"
    assert wait(lambda: p.resolved)
    p.tick()
    assert (p.type, p.qty.get(), p.price.get()) == ("Market", "10", "")
    assert (p.gte_price.get(), p.lte_price.get(), p.cond) == ("13", "", ("F", "Equity")) and p.parts["box:if"]["symbol"] == "F"
    assert (p.tif, p.tif_set, p.session) == ("gtc", True, None) and p.form_next is None
    assert {"form": None} in [m["state"] for m in hub.sent("state")]  # applied once; not part of the saved layout


def test_a_symbol_from_the_session_resets_the_form(desk):
    p, hub = opened()
    ev(p, "type", t="Limit")
    ev(p, "input", f="price", text="11.5")
    ev(p, "input", f="qty", text="3")
    p.dispatch({"op": "set", "symbol": "F"})  # the same symbol, no reset (a link group): the form stays
    assert wait(lambda: p.resolved)
    p.tick()
    assert (p.type, p.price.get(), p.qty.get()) == ("Limit", "11.5", "3")
    p.dispatch({"op": "set", "symbol": "F", "reset": True})  # a row click: a fresh form
    assert wait(lambda: p.resolved)
    p.tick()
    assert (p.type, p.price.get(), p.qty.get()) == (orders.AUTO_MID, "", "")
    ev(p, "type", t="Limit")
    ev(p, "input", f="price", text="11.5")
    p.dispatch({"op": "set", "symbol": "SPY", "group": 2})  # another symbol: reset anyway, the group taken
    assert wait(lambda: p.resolved)
    p.tick()
    assert (p.symbol, p.type, p.price.get(), p.group) == ("SPY", orders.AUTO_MID, "", 2) and p.parts["title"] == "SPY"
    assert hub.sent("quote")[-1]["symbol"] == "SPY" and p.quote == {}
    p.dispatch({"op": "set", "symbol": "ZZZZQ"})  # one that can't be opened: under the box, the symbol stays
    assert wait(lambda: p.resolved)
    p.tick()
    assert hub.emitted("boxfail")[-1]["text"] == "unknown symbol ZZZZQ" and p.symbol == "SPY" and p.parts["box:box"]["symbol"] == "SPY"


def test_restored_state(desk):
    p, hub = opened({"type": "Limit", "quantity": "5", "tif": "GTC", "group": 3})
    assert (p.type, p.qty.get(), p.tif, p.tif_set, p.session, p.group) == ("Limit", "5", "gtc", True, None, 3)


# ---- orders ----
def test_buy_places_at_once_and_the_order_is_followed(desk):
    p, hub = opened()
    account(p, qty=None)
    ev(p, "type", t="Limit")
    ev(p, "input", f="qty", text="1")
    ev(p, "place", side="buy")
    req = hub.sent("order")[-1]
    assert {k: v for k, v in req.items() if k not in ("ref", "id")} == \
        {"op": "order", "symbol": "F", "side": "buy", "quantity": "1", "type": "Limit", "tif": "Day", "price": "11.71"}
    assert lines(p) == ["placing buy 1 F limit 11.71 (mid 11.705)"] and p.parts["msgs"]["lines"][0]["fg"] == "dim"
    assert abs(p.parts["msgs"]["lines"][0]["t"] - time.time()) < 5  # epoch seconds: the page writes HH:MM:SS
    assert p.parts["form"]["busy"]
    ev(p, "place", side="buy")  # nothing else while it isn't answered
    assert len(hub.sent("order")) == 1
    # its push came before the reply (filled at once): looked at again once the reply names the order
    filled = {**orders.summary(api_order(7, "Filled")), "filled": "1", "fill_price": "11.705"}
    p.dispatch({"op": "orders", "orders": [filled]})
    assert len(lines(p)) == 1
    reply(p, hub, ok=True, order=api_order(7, "Routed"), warnings=[{"message": "a warning"}])
    assert lines(p)[1:] == ["buy to open 1 F limit 11.71 day: routed", "a warning", "filled 1 @ 11.705"]
    assert [l["fg"] for l in p.parts["msgs"]["lines"]] == ["dim", "fg", "fg", "hi"] and not p.parts["form"]["busy"]
    p.dispatch({"op": "orders", "orders": [filled]})  # no change: no line
    assert len(lines(p)) == 4
    ev(p, "place", side="sell")  # the messages: the new order's from now on
    assert lines(p) == ["placing sell 1 F limit 11.70 (mid 11.705)"]
    reply(p, hub, ok=True, order=api_order(8, "Rejected", **{"reject-reason": "no shares to borrow"}))
    assert lines(p)[-1] == "no shares to borrow" and p.parts["msgs"]["lines"][-1]["fg"] == "dn"


def test_placing_lines_name_the_prices_sent(desk):
    p, hub = opened()
    account(p, qty=30)

    def placing(side="buy"):
        ev(p, "place", side=side)
        reply(p, hub, ok=False, error="x")
        return lines(p)[0], hub.sent("order")[-1]
    assert placing()[0] == "placing buy 30 (pos) F auto mid"
    ev(p, "type", t="Market")
    assert placing()[0] == "placing buy 30 (pos) F market"
    ev(p, "type", t="Limit")
    ev(p, "input", f="price", text="11.705")
    line, req = placing("sell")
    assert line == "placing sell 30 (pos) F limit 11.70 (11.705 to the tick)" and req["price"] == "11.70"
    ev(p, "input", f="price", text="4.05")
    assert placing()[0] == "placing buy 30 (pos) F limit 4.05"
    ev(p, "type", t="Stop Limit")
    ev(p, "input", f="price", text="")
    ev(p, "input", f="stop", text="3.90")
    line, req = placing()
    assert line == "placing buy 30 (pos) F stop limit 3.90 / 3.90 (limit = stop)" and (req["price"], req["stop"]) == ("3.90", "3.90")
    ev(p, "type", t="Stop")
    line, req = placing()
    assert line == "placing buy 30 (pos) F stop market 3.90" and "price" not in req
    ev(p, "type", t="Limit")
    ev(p, "input", f="after", text="15:30")
    assert placing()[0].endswith("limit none after 15:30") and hub.sent("order")[-1]["price"] == ""  # (held: no dim mid; refused by name)
    ev(p, "input", f="after", text="")
    account(p, qty=None)
    assert placing()[0].startswith("placing buy 85 (avail) F limit")
    account(p, qty=None, bp="0")
    line, req = placing()
    assert line.startswith("placing buy none F limit") and req["quantity"] == ""  # (the session refuses it by name)


def test_a_click_from_a_page_that_was_behind_places_nothing(desk):
    p, hub = opened()
    account(p, qty=30)
    ev(p, "place", side="buy", late=True)
    assert hub.sent("order") == [] and not p.busy and lines(p) == []
    assert hub.emitted("note")[-1] == {"op": "emit", "id": 1, "name": "note", "at": "side",
                                       "text": "buy: not sent, this page was behind; try again"}
    ev(p, "place", side="hold")
    assert hub.sent("order") == []
    ev(p, "place", side="buy", late=False)
    assert len(hub.sent("order")) == 1


def test_orders_tastytrade_takes_in_regular_hours_only_are_refused_while_it_is_closed(desk):
    p, hub = opened()
    account(p, qty=30)
    NOW["session"] = "extended"
    ev(p, "type", t="Market")
    ev(p, "place", side="buy")
    assert hub.sent("order") == [] and not p.busy
    assert lines(p) == ["refused: regular session closed now (mkt: regular hours only; lmt works)"] and p.parts["msgs"]["lines"][-1]["fg"] == "dn"
    assert said(p) == ["would be refused: regular session closed now (mkt: regular hours only; lmt works)"]  # (said before the click, as the form was)
    NOW["session"] = None  # nothing open: a limit has no session either
    ev(p, "type", t="Limit")
    ev(p, "place", side="buy")
    assert hub.sent("order") == [] and lines(p)[-1] == "refused: session: none (the symbol doesn't trade now for this order: pick one)"
    ev(p, "sess", v="extended")  # one picked: it goes
    ev(p, "place", side="buy")
    assert hub.sent("order")[-1]["tif"] == "Ext"


def test_an_auto_mid_run_is_followed_through_the_orders_pushes(desk):
    p, hub = opened()
    account(p, qty=30)
    ev(p, "place", side="sell")
    run = {"order_id": "auto-1", "symbol": "F", "action": "Sell to Close", "side": "sell", "quantity": "30", "filled": "0",
           "fill_price": None, "type": orders.AUTO_MID, "tif": "Day", "price": "11.70", "stop": None, "status": "Live", "error": None}
    reply(p, hub, ok=True, auto=run)
    assert p.last_oids == ["auto-1"] and lines(p)[-1] == "sell to close 30 F auto mid 11.70 day: live"
    p.dispatch({"op": "orders", "orders": [{**run, "filled": "10", "fill_price": "11.70"}]})
    assert lines(p)[-1] == "live 10/30 @ 11.70"
    p.dispatch({"op": "orders", "orders": [{**run, "status": "Filled", "filled": "30", "fill_price": "11.70"}]})
    assert lines(p)[-1] == "filled 30 @ 11.70"


# ---- the buying power effect in buy / sell ----
def ran(p):
    """Let the dry runs that are due go out and their answer be taken."""
    p.tick()
    if p.bpe_busy:
        assert wait(lambda: p.bpe_done)
    p.tick()


def test_the_dry_run_is_the_order_a_click_would_send(desk):
    p, hub = opened()
    account(p, qty=None)
    ev(p, "input", f="qty", text="1")
    ran(p)
    assert [(b["order-type"], b["price"], b["time-in-force"], b["legs"][0]["action"]) for b in desk] == [
        ("Limit", "11.71", "Day", "Buy to Open"), ("Limit", "11.70", "Day", "Sell to Open")]  # auto mid: the limit it starts as, the mid toward each fill side
    assert p.parts["form"]["bp"] == {"buy": {"text": "-11.71", "dim": False}, "sell": {"text": "-11.71", "dim": False}}
    del desk[:]
    ev(p, "type", t="Market")  # as a market order, judged at the far side
    ran(p)
    assert [b["order-type"] for b in desk] == ["Market", "Market"] and "price" not in desk[0]
    assert p.plans["buy"][2] == 11.71 and p.plans["sell"][2] == 11.70
    del desk[:]
    ev(p, "type", t="Stop Limit")
    ev(p, "input", f="stop", text="12.00")  # (an empty price: a limit at the stop)
    ran(p)
    assert [(b["order-type"], b["price"], b["stop-trigger"]) for b in desk] == [("Stop Limit", "12.00", "12.00")] * 2
    del desk[:]
    NOW["session"] = "extended"
    ev(p, "type", t="Limit")  # the session now, as it would go out
    ran(p)
    assert [b["time-in-force"] for b in desk] == ["Ext", "Ext"]


def test_what_the_form_itself_would_refuse_is_refused_at_once_without_a_dry_run(desk):
    p, hub = opened()
    ran(p)
    assert desk == [] and p.parts["form"]["bp"]["buy"] == {"text": "-", "dim": True}  # the position isn't loaded: opening or closing isn't known
    account(p, qty=3)
    ev(p, "input", f="qty", text="5")
    assert p.parts["form"]["bp"]["sell"] == {"text": "refused", "dim": False}  # selling 5 of 3 held: known at once, in the app's own words
    assert said(p) == ["sell would be refused: position is 3: at most 3 to close in one order"]
    ran(p)
    assert [b["legs"][0]["action"] for b in desk] == ["Buy to Open"] and p.parts["form"]["bp"]["buy"]["text"] == "-11.71"
    del desk[:]
    ev(p, "input", f="qty", text="1")
    ev(p, "type", t="Limit")
    ev(p, "input", f="price", text="x")
    assert said(p) == ["would be refused: price: not a number"]  # both sides alike: one line
    ev(p, "input", f="price", text="")
    assert said(p) == []  # gone with the change that made it
    NOW["session"] = ""  # no session open: nothing would go out
    ran(p)
    assert desk[2:] == [] and p.parts["form"]["bp"]["buy"]["text"] == "refused"
    assert said(p) == ["would be refused: session: none (the symbol doesn't trade now for this order: pick one)"]
    NOW["session"] = "extended"
    ev(p, "type", t="Market")  # regular hours only
    assert said(p) == ["would be refused: regular session closed now (mkt: regular hours only; lmt works)"]
    ev(p, "input", f="after", text="23:59:59")  # a held one: the click is accepted and held; nothing to run now
    n = len(desk)
    ran(p)
    assert len(desk) == n and p.parts["form"]["bp"]["buy"] == {"text": "-", "dim": True} and said(p) == []
    ev(p, "input", f="after", text="")
    ev(p, "type", t="Stop")
    assert said(p) == ["would be refused: regular session closed now (stp: regular hours only; lmt works)"]
    NOW["session"] = "regular"
    ev(p, "type", t="Limit")
    ev(p, "type", t="Stop")
    assert said(p) == ["would be refused: stop: none entered"]
    account(p, qty=None, bp="0")
    ev(p, "type", t="Limit")
    ev(p, "input", f="qty", text="")  # no buying power: no dim quantity
    assert said(p) == ["would be refused: quantity: none entered"]
    p.bp = None  # buying power not loaded yet: not known, nothing said
    p.draw()
    assert said(p) == [] and p.parts["form"]["bp"]["buy"] == {"text": "-", "dim": True}


def test_an_order_of_the_symbol_placed_or_cancelled_is_dry_run_again(desk):
    p, hub = opened()
    account(p, qty=1)
    ev(p, "input", f="qty", text="1")
    ran(p)
    n = len(desk)
    row = {"order_id": 7, "symbol": "F", "status": "Live", "filled": "0"}
    p.dispatch({"op": "orders", "orders": [row]})  # a resting close: tastytrade takes one per position
    p.tick()
    assert p.bpe_busy and p.parts["form"]["bp"]["sell"]["dim"]
    ran(p)
    assert len(desk) == n + 2
    p.dispatch({"op": "orders", "orders": [row, {"order_id": 8, "symbol": "AAPL", "status": "Live", "filled": "0"}]})  # another symbol's: not
    ran(p)
    assert len(desk) == n + 2
    p.dispatch({"op": "orders", "orders": [{**row, "status": "Cancelled"}]})
    ran(p)
    assert len(desk) == n + 4 and not p.parts["form"]["bp"]["sell"]["dim"]


def test_a_value_that_changes_by_itself_is_dry_run_at_once_without_dimming(desk):
    p, hub = opened()
    account(p, qty=None)
    ev(p, "input", f="qty", text="1")
    ran(p)
    assert len(desk) == 2
    p.dispatch({"op": "quote", "symbol": "F", "bid": "12.00", "ask": "12.02"})  # the mid an auto mid order goes out at moved
    p.tick()
    assert p.bpe_busy and not p.parts["form"]["bp"]["buy"]["dim"]
    ran(p)
    assert len(desk) == 4 and [b["price"] for b in desk[2:]] == ["12.01", "12.01"]
    ran(p)
    ran(p)
    assert len(desk) == 4  # nothing changed: not again
    ev(p, "type", t="Market")
    ran(p)
    p.dispatch({"op": "quote", "symbol": "F", "bid": "12.00", "ask": "12.05"})  # a market order's far side, though its body is the same
    ran(p)
    assert len(desk) == 8
    ev(p, "type", t="Limit")
    ev(p, "input", f="price", text="11.50")
    ran(p)
    n = len(desk)
    p.dispatch({"op": "quote", "symbol": "F", "bid": "12.10", "ask": "12.15"})  # a typed price and quantity: the quote isn't part of the order
    ran(p)
    assert len(desk) == n
    ev(p, "input", f="price", text="")  # the dim price (the mid) is
    ran(p)
    p.dispatch({"op": "quote", "symbol": "F", "bid": "12.20", "ask": "12.21"})
    ran(p)
    assert len(desk) == n + 4 and desk[-2]["price"] == "12.21"
    p.bpe_at -= 61  # the safety net: again after CHECK s though nothing changed
    ran(p)
    assert len(desk) == n + 6 and not p.parts["form"]["bp"]["buy"]["dim"]


def test_a_typed_value_waits_for_the_typing_to_end_and_a_click_does_not(desk, monkeypatch):
    p, hub = opened()
    account(p, qty=None)
    ev(p, "input", f="qty", text="1")
    ran(p)
    monkeypatch.setattr(trade, "TYPING", 30)
    ev(p, "input", f="qty", text="2")
    assert p.parts["form"]["bp"]["buy"]["dim"]  # dim until its answer
    p.tick()
    p.dispatch({"op": "quote", "symbol": "F", "bid": "12.00", "ask": "12.02"})  # (a change by itself meanwhile waits with it)
    p.tick()
    assert len(desk) == 2 and not p.bpe_busy
    ev(p, "step", f="qty", d=1)  # a click: at once
    ran(p)
    assert len(desk) == 4 and desk[-1]["legs"][0]["quantity"] == 3 and not p.parts["form"]["bp"]["buy"]["dim"]
    ev(p, "input", f="qty", text="4")
    p.bpe_hold = 0  # (the wait is over)
    ran(p)
    assert len(desk) == 6 and desk[-1]["legs"][0]["quantity"] == 4


def test_one_pair_of_dry_runs_at_a_time_and_an_older_forms_answer_is_dropped(desk, monkeypatch):
    go = threading.Event()
    monkeypatch.setattr(orders, "preview", lambda body: desk.append(body) or go.wait(3) and DEBIT)
    p, hub = opened()
    account(p, qty=None)
    ev(p, "input", f="qty", text="1")
    p.tick()
    assert p.bpe_busy
    ev(p, "input", f="qty", text="2")  # while the first pair is out
    p.tick()
    p.tick()
    assert len(desk) <= 2
    go.set()
    assert wait(lambda: p.bpe_done)
    p.tick()  # the older form's answer: dropped, and the newest form goes out
    assert p.bpe == {} and p.parts["form"]["bp"]["buy"]["dim"] and p.bpe_busy
    ran(p)
    assert desk[-1]["legs"][0]["quantity"] == 2 and p.parts["form"]["bp"]["buy"] == {"text": "-11.71", "dim": False}


def test_a_position_change_is_dry_run_again(desk):
    p, hub = opened()
    account(p, qty=None)
    ev(p, "input", f="qty", text="1")
    ran(p)
    account(p, qty=5)  # selling now closes
    p.tick()
    assert p.bpe_busy and p.parts["form"]["bp"]["sell"]["dim"]  # dim until its answer
    ran(p)
    assert not p.parts["form"]["bp"]["sell"]["dim"]
    assert len(desk) == 4 and desk[-1]["legs"][0]["action"] == "Sell to Close"


def test_a_failed_dry_run_goes_to_the_board_and_the_last_answer_stays_dim(desk, monkeypatch):
    p, hub = opened()
    account(p, qty=None)
    ev(p, "input", f="qty", text="1")
    ran(p)

    def down(body):
        raise OSError("down")
    monkeypatch.setattr(orders, "preview", down)
    ev(p, "input", f="qty", text="2")
    ran(p)
    assert p.bpe_err.error and p.bpe_due is not None and p.bpe_wait.left() > 0  # asked again, after its wait
    p.bpe_err.at -= 10
    p.tick()
    assert "buying power effect" in hub.sent("health")[-1]["problems"]["bpe"]
    assert p.parts["form"]["bp"]["buy"] == {"text": "-11.71", "dim": True} and said(p) == [] and lines(p) == []  # (never as text in the panel)
    monkeypatch.setattr(orders, "preview", lambda body: DEBIT)
    p.bpe_wait.until = 0
    ran(p)
    assert not p.bpe_err.error and not p.parts["form"]["bp"]["buy"]["dim"]


def test_a_refused_dry_run_says_refused_and_why(desk, monkeypatch):
    """tastytrade's "no" (a contract it takes no opening order in: /MBTF7 on 12/20/2026; not enough buying power): an answer: "refused" in the button, the reason a status line of the form as it is, nothing on the board, not asked again."""
    from kurumi_trade.api import ApiError
    closing = '{"error": {"code": "preflight_check_failure", "errors": [{"message": "closing only"}]}}'
    margin = ('{"error": {"code": "margin_check_failed", "message": "not enough buying power"}, "data": {"buying-power-effect": '
              '{"change-in-buying-power": "1234.5", "change-in-buying-power-effect": "Debit"}}}')

    def refused(body):
        raise ApiError(422, "no", closing if body["legs"][0]["quantity"] == 1 else margin)
    monkeypatch.setattr(orders, "preview", refused)
    p, hub = opened()
    account(p, qty=None)
    ev(p, "input", f="qty", text="1")
    ran(p)
    assert not p.bpe_err.error and p.bpe_due is None and not p.bpe_wait.left()
    assert p.parts["form"]["bp"]["buy"] == {"text": "refused", "dim": False}
    assert said(p) == ["would be refused: closing only"]  # both sides alike: one line
    ran(p)
    assert len(said(p)) == 1
    monkeypatch.setattr(orders, "preview", lambda body: refused(body) if body["legs"][0]["action"].startswith("Buy") else DEBIT)
    ev(p, "input", f="qty", text="2")
    ran(p)
    assert said(p) == ["buy would be refused: not enough buying power (-1234.50)"]  # the amount with its reason
    assert p.parts["form"]["bp"]["buy"]["text"] == "refused" and p.parts["form"]["bp"]["sell"]["text"] == "-11.71"
    monkeypatch.setattr(orders, "preview", lambda body: DEBIT)
    ev(p, "input", f="qty", text="3")
    ran(p)
    assert said(p) == [] and p.parts["msgs"]["empty"]  # the form's as it is: gone with the refusal


def test_an_accepted_dry_runs_warning_is_a_status_line_but_not_a_held_orders(desk, monkeypatch):
    warned = {**DEBIT, "warnings": [{"code": "x", "message": "Your order will begin working during next valid session."}]}
    monkeypatch.setattr(orders, "preview", lambda body: desk.append(body) or warned)
    p, hub = opened()
    account(p, qty=None)
    ev(p, "input", f="qty", text="1")
    ran(p)
    assert said(p) == ["Your order will begin working during next valid session."]
    assert p.parts["form"]["bp"]["buy"] == {"text": "-11.71", "dim": False}
    ev(p, "place", side="buy")  # the order's own lines come with it, by time
    assert [l["text"][:10] for l in p.parts["msgs"]["lines"]] == ["Your order", "placing bu"]
    ev(p, "type", t="Limit")
    ev(p, "input", f="price", text="11.00")
    ev(p, "input", f="after", text="23:59:59")  # a held order: run as if sent now, its warnings (about now) left out
    ran(p)
    assert desk[-1]["order-type"] == "Limit" and said(p) == []


# ---- the page (a headless browser; skipped without playwright) ----
@pytest.fixture
def served(tmp_path, monkeypatch, desk):
    with running(tmp_path, monkeypatch) as (hub, url):
        hub.quotes = {"F": {"bid": "11.70", "ask": "11.71", "bid-size": 3, "ask-size": 4}}
        yield hub, url


def shown(page, wid):
    """What the page shows of trade panel wid: its rows' names (and whether grayed), buttons, boxes."""
    return page.evaluate("""wid => {
        const p = document.querySelector(`.panel[data-id="${wid}"]`), q = s => [...p.querySelectorAll(s)];
        const box = i => ({ text: i.value, hint: i.placeholder, off: i.disabled, border: getComputedStyle(i.parentElement).borderColor });
        return {
            title: p.querySelector('.bar span').textContent,
            names: q('.tname').map(e => [e.textContent, e.classList.contains('off')]),
            types: q('[data-type]').map(e => [e.textContent, e.classList.contains('sel'), e.classList.contains('off')]),
            cells: Object.fromEntries(q('[data-k]').map(e => [e.dataset.k, e.textContent])),
            cellsOff: q('[data-k]').filter(e => e.classList.contains('off')).map(e => e.dataset.k),
            f: Object.fromEntries(q('input[data-f]').map(i => [i.dataset.f, box(i)])),
            stepsOff: q('[data-step]').filter(e => e.classList.contains('off')).map(e => e.dataset.step),
            drops: q('.tcell > .box > .val').map(e => [e.textContent, e.classList.contains('dim'), e.parentElement.classList.contains('off')]),
            sides: q('.side').map(e => [e.children[0].textContent, e.children[1].textContent, e.classList.contains('off'), getComputedStyle(e).backgroundColor]),
            status: p.querySelector('.tstatus .board').innerText,
            reset: p.querySelector('.top .btn').textContent,
            formH: p.querySelector('.tform').getBoundingClientRect().height,
            statusH: p.querySelector('.tstatus').getBoundingClientRect().height,
            widths: q('[data-k]').map(e => e.getBoundingClientRect().width),
            valueW: p.querySelector('.tcell').getBoundingClientRect().width,
            pad: p.querySelector('.main').style.marginRight,
        };
    }""", wid)


def test_the_page_draws_the_form_and_a_type_click_grays_the_right_boxes(served):
    pytest.importorskip("playwright.sync_api")
    hub, url = served
    wid = hub.open("trade", front=True, symbol="F")
    assert wait(lambda: wid in hub.panels and getattr(hub.panels[wid], "symbol", None) == "F")
    p = hub.panels[wid]
    assert wait(lambda: p.quote)
    with browser_page(url) as page:
        sel = f'.panel[data-id="{wid}"]'
        assert wait(lambda: shown(page, wid)["cells"].get("mid") == "11.705" and shown(page, wid)["widths"][:3] == [60, 60, 59])  # (the buttons' shares follow the cell's width a frame later)
        s = shown(page, wid)
        assert s["title"] == "F" and s["reset"] == "reset"
        assert [n for n, _ in s["names"]] == ["type", "", "price", "stop", "", "qty", "time", "sess", "after", "if", "last", ""]
        assert [n for n, off in s["names"] if off] == ["price", "stop"]  # under mid
        assert s["types"] == [["mid", True, False], ["mkt", False, False], ["lmt", False, False], ["stp", False, False], ["stl", False, False]]
        assert s["cells"] == {"bid": "11.70", "mid": "11.705", "ask": "11.71", "pos": "pos -", "avail": "avail -"} and s["cellsOff"] == []
        assert [k for k, v in s["f"].items() if v["off"]] == ["price", "stop"] and not s["f"]["qty"]["off"]
        assert s["f"]["price"]["border"] == "rgb(74, 74, 74)" and s["f"]["qty"]["border"] == "rgb(184, 184, 184)"  # dim / active box borders
        assert s["stepsOff"] == ["price-", "price+", "stop-", "stop+"]
        assert s["drops"] == [["day", True, False], ["regular", True, False]]  # the defaults, dim
        assert [(a, b, off) for a, b, off, _ in s["sides"]] == [("buy", "-", False), ("sell", "-", False)]
        assert [bg for *_, bg in s["sides"]] == ["rgb(57, 255, 136)", "rgb(255, 92, 87)"]
        assert s["status"] == "no order status"
        # sizes: the form's height as the panel counts it (its least height), the rest the status section's; bid / mid / ask fill the value column
        assert s["formH"] == p.parts["conf"]["form_px"] == trade.FORM_PX and s["statusH"] == 420 - (trade.LEAST_PX - 54)
        assert s["valueW"] == 5 * 49 - 58 and s["pad"] in ("", "0px") and s["widths"][:3] == [60, 60, 59], s["widths"]  # (4 px apart, as any two enclosures, in whole px: the px left over to the first ones)
        assert page.locator(f"{sel} .tstatus .board").evaluate("e => getComputedStyle(e).userSelect") == "text"  # to select and copy

        # a type click: the panel grays the boxes the type doesn't use; the dim price is the mid now
        page.locator(f'{sel} [data-type="lmt"]').click()
        assert wait(lambda: shown(page, wid)["types"][2] == ["lmt", True, False])
        s = shown(page, wid)
        assert [n for n, off in s["names"] if off] == ["stop"] and [k for k, v in s["f"].items() if v["off"]] == ["stop"]
        assert s["f"]["price"]["hint"] == "11.705" and s["stepsOff"] == ["stop-", "stop+"] and len(s["f"]["after"]["hint"]) == 14
        page.locator(f'{sel} [data-type="stp"]').click()
        assert wait(lambda: [k for k, v in shown(page, wid)["f"].items() if v["off"]] == ["price", "after", "gte", "lte"])  # (stp: no send time, no condition)

        # typing: every change goes to the panel, and what comes back doesn't touch the box being typed in
        page.locator(f'{sel} [data-type="lmt"]').click()
        assert wait(lambda: not shown(page, wid)["f"]["price"]["off"])
        price = page.locator(f'{sel} input[data-f="price"]')
        price.click()
        page.keyboard.type("11.5", delay=30)
        assert wait(lambda: p.price.get() == "11.5") and p.price.rev == p.parts["form"]["f"]["price"]["rev"]
        assert price.input_value() == "11.5" and price.evaluate("e => document.activeElement === e")
        # the panel's own change (a stepper, its revision moved) does show in the focused box
        page.locator(f'{sel} [data-step="price+"]').click()
        assert wait(lambda: price.input_value() == "11.51") and price.evaluate("e => document.activeElement === e")
        page.keyboard.type("5")
        assert wait(lambda: p.price.get() == "11.515")
        page.locator(f'{sel} [data-k="bid"]').click()
        assert wait(lambda: price.input_value() == "11.70")
        # a stale text with the same revision (as a part sent before the last key arrived) is not written into the focused box; into an unfocused one it is
        page.keyboard.type("9")
        assert wait(lambda: p.price.get() == "11.709")
        stale = {**p.parts["form"], "f": {**p.parts["form"]["f"], "price": {**p.parts["form"]["f"]["price"], "text": "11.70"}}}
        hub.cast({"op": "part", "id": wid, "name": "form", "value": stale})
        page.wait_for_timeout(150)
        assert price.input_value() == "11.709"
        page.keyboard.press("Enter")  # done with the box
        assert not price.evaluate("e => document.activeElement === e")
        hub.cast({"op": "part", "id": wid, "name": "form", "value": stale})
        assert wait(lambda: price.input_value() == "11.70")
        hub.cast({"op": "part", "id": wid, "name": "form", "value": p.parts["form"]})
        assert wait(lambda: price.input_value() == "11.709")

        # the time and session boxes, the if box (two conditions; stp grays it)
        page.locator(f"{sel} .tcell > .box > .val").nth(0).click()
        page.locator("#pop .drop > div").nth(1).click()
        assert wait(lambda: p.tif == "gtc" and shown(page, wid)["drops"][0] == ["good till canceled", False, False])
        cond = page.locator(f'{sel} [data-row="if"] input')
        cond.click()
        page.keyboard.type(".x")  # (an option-like text: not searched)
        page.keyboard.press("Enter")
        assert wait(lambda: p.cond == (".X", "Equity") and not shown(page, wid)["f"]["gte"]["off"])
        page.locator(f'{sel} input[data-f="gte"]').fill("13")
        page.locator(f'{sel} input[data-f="lte"]').fill("10")
        assert wait(lambda: p.cond_prices() == {"gte": "13", "lte": "10"} and not any(off for _, _, off in shown(page, wid)["types"]))
        assert page.locator(f'{sel} [data-row="last"] .pre').all_inner_texts() == ["≥", "≤"]
        page.locator(f'{sel} [data-type="stp"]').click()
        assert wait(lambda: p.cond is None and cond.is_disabled() and shown(page, wid)["f"]["gte"]["off"])
        page.locator(f'{sel} [data-type="mkt"]').click()
        assert wait(lambda: p.cond == (".X", "Equity") and not cond.is_disabled() and p.cond_prices() == {"gte": "13", "lte": "10"})
        page.locator(f'{sel} .top .btn').click()  # reset
        assert wait(lambda: p.cond is None and shown(page, wid)["f"]["gte"]["text"] == "" and shown(page, wid)["drops"][0] == ["day", True, False])
        assert p.type == "Market" and shown(page, wid)["types"][1] == ["mkt", True, False]  # the form emptied, the type the user's
        page.locator(f'{sel} [data-type="mid"]').click()
        assert wait(lambda: p.type == orders.AUTO_MID and shown(page, wid)["types"][0] == ["mid", True, False])

        # buy: placed at once through the session; the status lines with their time, the newest in view
        orders_sent = []
        handle = hub.handle
        hub.handle = lambda conn, m: orders_sent.append(m) if m and m.get("op") == "order" else handle(conn, m)
        page.locator(f'{sel} input[data-f="qty"]').fill("1")
        assert wait(lambda: p.qty.get() == "1")
        page.locator(f'{sel} .side.buy').click()
        assert wait(lambda: orders_sent) and orders_sent[0]["type"] == orders.AUTO_MID and orders_sent[0]["quantity"] == "1"
        assert wait(lambda: shown(page, wid)["sides"][0][2])  # off until it is answered
        line = shown(page, wid)["status"]
        assert line[2] == ":" and line[8:] == " placing buy 1 F auto mid" and time.strftime("%H:%M", time.localtime(p.msgs[0][0])) == line[:5]
        p.post({"op": "reply", "ref": orders_sent[0]["ref"], "ok": False, "error": "quantity: none entered"})
        assert wait(lambda: shown(page, wid)["status"].endswith("refused: quantity: none entered") and not shown(page, wid)["sides"][0][2])
        assert page.locator(f"{sel} .tstatus .line").nth(1).evaluate("e => getComputedStyle(e).color") == "rgb(255, 92, 87)"

        # a wider panel: the value column 3 chars at a time, bid / mid / ask a char each, then empty space at the right
        hub.quotes["F"] = {"bid": "11.70123456", "ask": "11.71123456"}
        cell = hub.widgets[wid].state["cell"]
        assert wait(lambda: shown(page, wid)["cells"]["mid"] == "11.7062…")  # 8 chars in a new panel
        hub.set_cell(wid, [*cell[:2], 6, 16])
        assert wait(lambda: shown(page, wid)["valueW"] == 187 + 42)
        s = shown(page, wid)
        assert s["pad"] == "7px" and s["cells"]["mid"] == "11.706234…"  # 10 chars at most
        hub.set_cell(wid, [*cell[:2], 9, 16])
        assert wait(lambda: shown(page, wid)["pad"] == f"{9 * 49 - 245 - 42}px") and shown(page, wid)["valueW"] == 187 + 42
        assert page.errors == []


def test_a_buy_click_from_a_page_that_is_behind_is_flashed_under_the_buttons(served):
    pytest.importorskip("playwright.sync_api")
    hub, url = served
    wid = hub.open("trade", front=True, symbol="F")
    assert wait(lambda: wid in hub.panels and getattr(hub.panels[wid], "symbol", None) == "F")
    p, sent = hub.panels[wid], []
    handle = hub.handle
    hub.handle = lambda conn, m: sent.append(m) if m and m.get("op") == "order" else handle(conn, m)
    hub.late = lambda seen: True  # every page is behind
    with browser_page(url) as page:
        sel = f'.panel[data-id="{wid}"]'
        assert wait(lambda: shown(page, wid)["cells"].get("mid") == "11.705")
        page.locator(f'{sel} input[data-f="qty"]').fill("1")
        assert wait(lambda: p.qty.get() == "1")
        page.locator(f"{sel} .side.sell").click()
        assert wait(lambda: page.locator("#pop .note").count() == 1)
        assert page.locator("#pop .note").inner_text() == "sell: not sent, this page was behind; try again"
        note, side = page.locator("#pop .note").bounding_box(), page.locator(f"{sel} .side.buy").bounding_box()
        assert note["y"] >= side["y"] + side["height"] and note["x"] == side["x"]  # dropped under the control used
        assert sent == [] and not p.busy and p.msgs == []
        assert page.errors == []
