from kurumi_trade import orders
from kurumi_trade.widgets import trade


def test_pushed_quotes_count_only_for_the_current_symbol(monkeypatch):
    sent = []
    monkeypatch.setattr(trade, "link", type("L", (), {"send": lambda self, m: sent.append(m)})())
    trade.watch(orders.Instrument("Equity", "SPY"))
    assert sent == [{"op": "quote", "symbol": "SPY"}] and trade.quote == {}
    trade.on_quote({"op": "quote", "symbol": "AAPL", "bid": "352.68", "ask": "353.00"})  # the last symbol's
    assert trade.quote == {}
    trade.on_quote({"op": "quote", "symbol": "SPY", "bid": "722.70", "ask": "722.74", "bid_size": "300",
                    "ask_size": None})
    assert trade.quote == {"bidPrice": 722.70, "askPrice": 722.74, "bidSize": "300", "askSize": None}
    assert trade.net["err"] is None
    trade.on_quote({"op": "quote", "symbol": "SPY", "error": "timed out"})  # keeps the last quote
    assert trade.quote["bidPrice"] == 722.70 and trade.net["err"] == "timed out"


def test_a_quote_click_never_touches_the_stop():
    class Var:
        def __init__(self, v=""):
            self.v = v

        def get(self):
            return self.v

        def set(self, v):
            self.v = v

    t = trade.Trade.__new__(trade.Trade)
    t.price, t.stop, t.type_now = Var(), Var("11.50"), ["Stop"]
    t.kind = lambda: t.type_now[0]
    t.set_type = lambda k: t.type_now.__setitem__(0, k)
    t.quote_price = lambda k: {"bid": orders.Decimal("11.60"), "ask": orders.Decimal("11.62")}[k]
    t.exact_text = lambda v: f"{v:f}"
    t.use_price("bid")  # a stop order: nothing
    assert (t.kind(), t.price.get(), t.stop.get()) == ("Stop", "", "11.50")
    t.type_now[0] = "Stop Limit"
    t.use_price("ask")  # the limit only
    assert (t.price.get(), t.stop.get()) == ("11.62", "11.50")
    t.type_now[0] = "Market"
    t.use_price("bid")
    assert (t.kind(), t.price.get(), t.stop.get()) == ("Limit", "11.60", "11.50")
