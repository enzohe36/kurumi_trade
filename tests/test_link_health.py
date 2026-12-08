from kurumi_trade.widgets.base import Link


def test_health_sent_only_on_change():
    link = Link(None)
    sent = []
    link.send = sent.append
    link.health("feed", "feed: reconnecting")
    link.health("feed", "feed: reconnecting")
    link.health("quotes", None)
    link.health("feed", None)
    assert sent == [{"op": "health", "problems": {"feed": "feed: reconnecting"}}, {"op": "health", "problems": {}}]
