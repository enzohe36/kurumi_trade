from kurumi_trade.ui import clip, fit

NAT = [4, 4, 3, 20, 7, 9]
MINS = [4, 4, 3, 6, 3, 4]


def test_fit_natural_when_room():
    assert fit(NAT, MINS, 100) == NAT


def test_fit_scales_proportionally_and_fills_width():
    w = fit(NAT, MINS, 40)
    assert sum(w) == 40
    assert all(a >= m for a, m in zip(w, MINS))
    assert w[3] > w[5] > w[4]  # widest keeps the most


def test_fit_holds_minimums():
    w = fit(NAT, MINS, 26)
    assert w == [4, 4, 3, 6, 4, 5] or (sum(w) == 26 and all(a >= m for a, m in zip(w, MINS)))
    assert fit(NAT, MINS, 5) == MINS  # can't go below: wider than the room


def test_fit_min_never_above_natural():
    assert fit([2, 30], [4, 4], 10) == [2, 8]


def test_clip():
    assert clip("limit 11.96", 20) == "limit 11.96"
    assert clip("limit 11.96", 6) == "limit…"
    assert clip("abc", 1) == "…"


def test_price_column():
    from kurumi_trade.widgets.orders import cells, price_text
    o = {"symbol": "F", "side": "buy", "filled": "0", "quantity": "1", "tif": "GTC Ext Overnight",
         "status": "Live", "fill_price": None, "price": "1.69", "stop": None, "type": "Limit"}
    assert price_text(o) == "1.69"
    assert price_text({**o, "price": "11.9"}) == "11.90"                       # cents
    assert price_text({**o, "type": "Market", "price": None}) == ""               # numbers only
    assert price_text({**o, "type": "Auto Mid", "price": "11.95"}) == "11.95"    # its working limit
    assert price_text({**o, "type": "Auto Mid", "price": None}) == ""
    assert price_text({**o, "type": "Stop", "stop": "1.65", "price": None}) == "1.65"  # the trigger
    assert price_text({**o, "type": "Stop Limit", "stop": "1.65"}) == "1.69"      # the limit
    assert price_text({**o, "status": "Cancelled"}) == "1.69"                   # unfilled: its terms
    assert price_text({**o, "status": "Filled", "fill_price": "1.685"}) == "1.69"
    assert cells(o)[1] == "+1" and cells({**o, "side": "sell"})[1] == "-1"       # qty signed by side
    assert cells({**o, "quantity": 5, "filled": 2})[1] == "+2/5"
    assert cells(o) == ["F", "+1", "lmt", "1.69", "live"]                       # no time in force
    assert [cells({**o, "type": t})[2] for t in ("Market", "Stop", "Stop Limit", "Auto Mid")] == ["mkt", "stp", "stl", "mid"]


def _canvas_texts(cv):
    return [cv.itemcget(i, "text") for i in cv.find_all() if cv.type(i) == "text"]


def test_an_empty_list_says_no_orders():
    """Nothing to show: dim "no orders" where the rows would be, as the controller's "no errors"
    and the portfolio's "no positions"."""
    import tkinter as tk

    from kurumi_trade import ui
    from kurumi_trade.widgets import orders as W
    from kurumi_trade.widgets.base import Link

    W.link = Link(None)
    root = tk.Tk()
    root.withdraw()                       # never shown: no window over the user's screen
    try:
        w = W.Orders(root, {})
        w.cv.unbind("<MouseWheel>")       # keep the trackpad out of it
        root.update_idletasks()
        w.draw()
        note = [i for i in w.cv.find_all() if w.cv.type(i) == "text"]
        assert _canvas_texts(w.cv) == ["no orders"]          # no header either
        assert w.cv.itemcget(note[0], "fill") == ui.DIM
        w.items = [{"order_id": 1, "symbol": "F", "side": "buy", "filled": "0", "quantity": "1",
                    "price": "11.90", "stop": None, "type": "Limit", "tif": "Day",
                    "status": "Live", "fill_price": None, "cancellable": True}]
        w.draw()
        texts = _canvas_texts(w.cv)
        assert "no orders" not in texts and "symbol" in texts and "F" in texts
    finally:
        root.destroy()


def test_the_x_is_grayed_out_while_a_working_order_cant_be_cancelled():
    """x: red and clickable while tastytrade takes a cancel, dim and dead while it doesn't (an
    order stuck In Flight, or a cancel already sent), gone once the order is finished."""
    import tkinter as tk

    from kurumi_trade import ui
    from kurumi_trade.widgets import orders as W
    from kurumi_trade.widgets.base import Link

    W.link = Link(None)
    root = tk.Tk()
    root.withdraw()                       # never shown: no window over the user's screen
    try:
        w = W.Orders(root, {})
        w.cv.unbind("<MouseWheel>")       # keep the trackpad out of it
        root.update_idletasks()
        o = {"order_id": "auto-1", "symbol": "F", "side": "buy", "filled": "0", "quantity": "1",
             "price": "11.90", "stop": None, "type": "Auto Mid", "tif": "Day",
             "status": "Live", "fill_price": None, "cancellable": True}

        def x_items():
            return [i for i in w.cv.find_all()
                    if w.cv.type(i) == "text" and w.cv.itemcget(i, "text") == "x"]
        for row, want in (({}, (ui.DN, True)),                       # cancellable: red, it cancels
                          ({"cancellable": False, "status": "In Flight"}, (ui.DIM, False)),  # stuck
                          ({"cancellable": False, "status": "Cancel Requested"}, (ui.DIM, False)),
                          ({"cancellable": False, "status": "Filled"}, None),   # finished: no x
                          ({"cancellable": False, "status": "Rejected"}, None)):
            w.items = [{**o, **row}]
            w.draw()
            xs = x_items()
            if want is None:
                assert not xs, row
                continue
            fill, clicks = want
            assert len(xs) == 1 and w.cv.itemcget(xs[0], "fill") == fill, row
            tags = w.cv.gettags(xs[0])  # a dim x has no tag at all: nothing to click
            assert bool(tags) is clicks and all(w.cv.tag_bind(t, "<Button-1>") for t in tags), row
        w.items = [{**o, "cancellable": True}]   # a cancel sent: dim until the status catches up
        w.cancelling.add("auto-1")
        w.draw()
        xs = x_items()
        assert len(xs) == 1 and w.cv.itemcget(xs[0], "fill") == ui.DIM
    finally:
        root.destroy()


def test_prices_round_to_the_instruments_tick():
    from kurumi_trade.widgets.orders import price_text
    o = {"symbol": "F", "itype": "Equity", "side": "buy", "filled": "1", "quantity": "1", "tif": "Day",
         "status": "Filled", "fill_price": "11.9849", "price": "11.99", "stop": None, "type": "Limit", "ticks": None}
    assert price_text(o) == "11.98"                                              # stock: cents
    assert price_text({**o, "fill_price": "0.41575"}) == "0.4158"                # 0.0001 below $1
    es = {**o, "symbol": "/ESZ6", "itype": "Future", "ticks": [[None, "0.25"]]}
    assert price_text({**es, "fill_price": "6850.3333"}) == "6850.33"          # its tick's decimals, not whole points
    assert price_text({**es, "fill_price": "6850.375"}) == "6850.38"           # halves up, not snapped to the tick
    assert price_text({**es, "price": "6850.5", "status": "Live"}) == "6850.50" # padded
    assert price_text({**o, "fill_price": "999.994"}) == "999.99"
    fo = {**o, "symbol": "./MNQZ6 MN2CZ6 261209C21000", "itype": "Future Option", "ticks": None}
    assert price_text({**fo, "fill_price": "21.5"}) == "21.50"                 # tick unknown: at least 2 decimals
    assert price_text({**fo, "fill_price": "21.125"}) == "21.125"              #   more when it has them
    opt = {**o, "symbol": "SPY   261218C00600000", "itype": "Equity Option", "ticks": [["3", "0.05"], [None, "0.10"]]}
    assert price_text({**opt, "fill_price": "1.6833"}) == "1.68"                 # an average: rounded, not snapped
    assert price_text({**opt, "price": "1.7", "status": "Live"}) == "1.70"
    assert price_text({**es, "ticks": None}) == "11.9849"                        # tick unknown: as sent


def test_with_ticks_looks_each_symbol_up_once(monkeypatch):
    from decimal import Decimal
    from kurumi_trade import orders
    looked = []

    def typed(kind, sym):
        looked.append(sym)
        if sym == "/BAD":
            raise LookupError("gone")
        return orders.Instrument("Future", sym, Decimal("0.25"))
    monkeypatch.setattr(orders, "typed", typed)
    monkeypatch.setattr(orders, "_no_ticks", set())
    items = [{"symbol": "F", "itype": "Equity"}, {"symbol": "/ESZ6", "itype": "Future"},
             {"symbol": "/BAD", "itype": "Future"}]
    out = orders.with_ticks(items)
    assert [o["ticks"] for o in out] == [None, [[None, "0.25"]], None]
    orders.with_ticks(items)
    assert looked == ["/ESZ6", "/BAD", "/ESZ6"]  # stocks never; a failed symbol isn't retried


def test_filter_matches_symbol_its_options_and_futures_roots():
    from kurumi_trade.widgets.orders import matches
    stock = {"symbol": "AAPL", "underlying": "AAPL"}
    opt = {"symbol": "AAPL  261218C00200000", "underlying": "AAPL"}
    fut = {"symbol": "/ESZ6", "underlying": "/ES"}
    fopt = {"symbol": "./ESZ6 EW2Z6 261211C6040", "underlying": "/ESZ6"}
    other = {"symbol": "F", "underlying": "F"}
    assert all(matches(o, "") for o in (stock, opt, fut, fopt, other))
    assert [matches(o, "aapl") for o in (stock, opt, fut, other)] == [True, True, False, False]
    assert matches(opt, ".AAPL261218C200") and not matches(stock, ".AAPL261218C200")
    assert matches(fut, "/ES") and matches(fopt, "/ES") and not matches(fut, "/ESH7")
    assert matches(fut, "/ESZ26") and matches(fopt, "/ESZ6") and not matches(fut, "/E")
