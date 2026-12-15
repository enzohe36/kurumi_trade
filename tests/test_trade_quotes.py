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
