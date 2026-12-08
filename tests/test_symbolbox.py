from types import SimpleNamespace

from kurumi_trade.api import ApiError
from kurumi_trade.widgets import symbolbox as S


def test_exact_symbol_comes_first(monkeypatch):
    stocks = {"CL": {"symbol": "CL", "description": "Colgate", "active": True},
              "ZN": {"symbol": "ZN", "description": "Zion Oil", "active": False}}

    def fake(method, path, token=None, **kw):
        sym = path.rsplit("/", 1)[1]
        if sym not in stocks:
            raise ApiError(404, "not found")
        return {"data": stocks[sym]}
    monkeypatch.setattr(S, "request", fake)
    monkeypatch.setattr(S, "access_token", lambda: "t")
    rows = lambda *syms: [{"symbol": s} for s in syms]
    assert [i["symbol"] for i in S.exact_first("cl", rows("/CL", "ANT"))] == ["CL", "/CL", "ANT"]
    assert [i["symbol"] for i in S.exact_first("ZN", rows("/ZN", "ZNTL"))] == ["/ZN", "ZNTL"]  # inactive
    assert [i["symbol"] for i in S.exact_first("/CL", rows("/CL"))] == ["/CL"]

    def enter(typed, results, sel=None):
        box = SimpleNamespace(var=SimpleNamespace(get=lambda: typed), results=results,
                              popup=SimpleNamespace(navigated=sel is not None, sel=sel) if results else None)
        return S.SymbolBox.choice(box)
    assert enter("CL", rows("CL", "/CL")) == "CL"
    assert enter("MNQ", rows("/MNQ")) == "/MNQ"          # no exact match: the search's top row
    assert enter("ZN", rows("/ZN", "ZNTL")) == "/ZN"
    assert enter("ANT", rows("CL", "ANT"), sel=1) == "ANT"
    assert enter("apple", rows("AAPL", "APLE")) == "AAPL"  # a name: the top row
    assert enter("/MNQ", rows("/MNQ", "/MNQZ6")) == "/MNQ"
