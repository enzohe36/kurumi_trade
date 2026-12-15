from decimal import Decimal as D

from kurumi_trade import orders, quotes


def snap(bid, ask, at):
    q = orders.Quote((D(bid), D(ask), None, None))
    q.at = at
    return q


def test_rest_is_read_once_per_slot_just_after_it(monkeypatch):
    monkeypatch.setattr(quotes.RestQuotes, "margin", 0.0)
    now = [1000.4]
    monkeypatch.setattr(quotes.time, "time", lambda: now[0])
    snaps = {"at": 1000.0}
    calls = []
    monkeypatch.setattr(orders, "quote", lambda i: calls.append(i.symbol) or snap("1", "2", snaps["at"]))
    r = quotes.RestQuotes()
    spy, f = orders.Instrument("Equity", "SPY"), orders.Instrument("Equity", "F")
    assert r.get(spy)[1] == 1000.0
    for _ in range(5):  # before the next slot is due: the last answer, shared
        r.get(spy)
    r.get(f)
    assert calls == ["SPY", "F"]
    assert abs(r.due_in(spy) - 0.6) < 1e-9  # the next slot, 1001.0 (+ margin 0)
    now[0], snaps["at"] = 1001.0, 1001.0  # a change on schedule: the margin creeps down
    assert r.get(spy)[1] == 1001.0 and quotes.RestQuotes.margin == -quotes.MARGIN_DOWN
    m = quotes.RestQuotes.margin
    now[0] = 1002.0  # unchanged: read once more soon (early, or no change?)
    assert r.get(spy)[1] == 1001.0 and abs(r.due_in(spy) - quotes.REST_RETRY) < 1e-9
    now[0] += quotes.REST_RETRY
    snaps["at"] = 1002.0  # new on the retry: the first read was early -> margin up
    assert r.get(spy)[1] == 1002.0 and quotes.RestQuotes.margin == m + quotes.MARGIN_UP


def test_a_quiet_quote_keeps_the_margin_and_the_grid(monkeypatch):
    monkeypatch.setattr(quotes.RestQuotes, "margin", 0.0)
    now = [1000.4]
    monkeypatch.setattr(quotes.time, "time", lambda: now[0])
    monkeypatch.setattr(orders, "quote", lambda i: snap("1", "2", 1000.0))  # never changes
    r = quotes.RestQuotes()
    f = orders.Instrument("Equity", "F")
    r.get(f)
    for k in range(1, 4):
        now[0] = 1000.0 + k  # the slot
        r.get(f)
        now[0] += quotes.REST_RETRY  # unchanged twice: that slot held no change
        r.get(f)
        assert r.seen(f) == 1000.0 + k and abs(r.due_in(f) - (1 - quotes.REST_RETRY)) < 1e-9
    assert quotes.RestQuotes.margin == 0.0
