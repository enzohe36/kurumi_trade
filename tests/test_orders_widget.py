from kurumi_trade.widgets.orders import clip, fit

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
    assert price_text({**o, "type": "Market", "price": None}) == "mkt"
    assert price_text({**o, "type": "Auto Mid", "price": "11.95"}) == "auto mid"  # no moving number
    assert price_text({**o, "type": "Stop", "stop": "1.65", "price": None}) == "stop mkt"
    assert price_text({**o, "type": "Stop Limit", "stop": "1.65"}) == "stop 1.69"   # the limit
    assert price_text({**o, "status": "Cancelled"}) == "1.69"                   # unfilled: its terms
    assert price_text({**o, "status": "Filled", "fill_price": "1.685"}) == "@1.69"
    assert price_text({**o, "symbol": "/MESZ6", "type": "Stop Limit", "price": "6050.25"}) == "stop 6050.25"
    assert cells(o)[4] == "gtc ovn"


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
