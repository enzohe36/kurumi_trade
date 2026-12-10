"""Futures contract lookup and the per-symbol Instrument: one request where there used to be
several, and none at all for a stock. Offline: every request is faked and counted."""
from decimal import Decimal

import pytest

from kurumi_trade import market, orders

D = Decimal


def contract(code, month, exp, active=False, closing=False, tick="0.25"):
    """A contract as tastytrade lists it: /NESZ6 is streamed as /NESZ26:XCME."""
    return {"product-code": code, "symbol": f"/{code}{month}",
            "streamer-symbol": f"/{code}{month[0]}2{month[1:]}:XCME",
            "tick-size": tick, "expiration-date": exp, "active-month": active, "is-closing-only": closing}


NES = [contract("NES", "Z6", "2026-12-18", active=True), contract("NES", "H7", "2027-03-19")]
NNQ = [contract("NNQ", "U6", "2026-09-18", closing=True), contract("NNQ", "Z6", "2026-12-18"),
       contract("NNQ", "H7", "2027-03-19")]


@pytest.fixture
def api(monkeypatch):
    """Fakes market/orders requests and records every URL asked for."""
    seen = []

    def fake(method, path, access, body=None):
        seen.append(path)
        if path.startswith("/instruments/futures?"):
            items = []
            for code in [p.split("=", 1)[1] for p in path.split("?", 1)[1].split("&")
                         if p.startswith("product-code[]=")]:
                items += {"NES": NES, "NNQ": NNQ}.get(code, [])
            for sym in [p.split("=", 1)[1] for p in path.split("?", 1)[1].split("&")
                        if p.startswith("symbol[]=")]:
                items += [c for c in NES + NNQ if c["symbol"] == sym]
            return {"data": {"items": items}}
        if path.startswith("/instruments/equities/"):
            return {"data": {"is-index": False}}
        if path.startswith("/instruments/cryptocurrencies/"):
            if path.endswith("/BTC%2FUSD"):
                return {"data": {"symbol": "BTC/USD", "tick-size": "0.01"}}
            raise market.ApiError(404, "Not Found")
        raise AssertionError(f"unexpected request {path}")

    monkeypatch.setattr(market, "request", fake)
    monkeypatch.setattr(orders, "request", fake)
    monkeypatch.setattr(orders, "access_token", lambda: "tok")
    monkeypatch.setattr(market, "access_token", lambda: "tok", raising=False)
    orders._instruments.clear()
    orders._fronts.clear()
    market.clear_futures()
    market._crypto.clear()
    return seen


# ---- picking the front contract ----

def test_pick_prefers_the_active_month():
    assert market.pick_contract(NES)["symbol"] == "/NESZ6"


def test_pick_falls_back_to_the_nearest_still_trading():
    # NNQ has no active month; the September one is closing-only, so December is the front
    assert market.pick_contract(NNQ)["symbol"] == "/NNQZ6"


def test_pick_is_none_without_a_tradable_contract():
    assert market.pick_contract([]) is None
    assert market.pick_contract([contract("X", "U6", "2026-09-18", closing=True)]) is None


# ---- one request for many product codes ----

def test_many_codes_come_back_grouped_from_one_request(api):
    by = market.futures_contracts(["NES", "NNQ", "ZZZ"], "tok")
    assert len(api) == 1 and api[0].count("product-code[]=") == 3
    assert [c["symbol"] for c in by["NES"]] == ["/NESZ6", "/NESH7"]
    assert by["ZZZ"] == []                                  # nothing listed: an empty list, no error


def test_a_root_costs_one_request_and_carries_its_tick(api):
    f = market.futures_contract("/NES", "tok")
    assert (f["symbol"], f["streamer-symbol"]) == ("/NESZ6", "/NESZ26:XCME") and len(api) == 1


def test_an_explicit_contract_is_found_in_its_products_listing(api):
    f = market.futures_contract("/NESH7", "tok")            # "NESH7" is no product code: its product NES
    assert f["symbol"] == "/NESH7"
    assert len(api) == 2 and "product-code[]=NESH7" in api[0] and "product-code[]=NES" in api[1]


def test_the_feeds_two_digit_year_finds_the_contract(api):
    """/MBTZ26 is the feed's name (/MBTZ26:XCME); tastytrade's is /MBTZ6."""
    assert market.futures_contract("/NESZ26", "tok")["symbol"] == "/NESZ6"
    assert market.futures_contract("/nesh27", "tok")["symbol"] == "/NESH7"
    assert market.futures_contract("/NESZ26:XCME", "tok")["symbol"] == "/NESZ6"   # what a chart shares


def test_a_contract_outside_its_products_listing_is_asked_by_symbol(api):
    with pytest.raises(LookupError):
        market.futures_contract("/NESM9", "tok")
    assert "symbol[]=/NESM9" in api[-1]


def test_nothing_listed_raises(api):
    with pytest.raises(LookupError):
        market.futures_contract("/ZZZ", "tok")


def test_resolve_symbol_still_resolves(api):
    assert market.resolve_symbol("/NES", "tok") == "/NESZ26:XCME"
    assert market.resolve_symbol("AAPL", "tok") == "AAPL"        # no request for a stock
    assert market.resolve_symbol("BTC/USD", "tok") == "BTC/USD:CXTALP"
    assert market.resolve_symbol("/NESZ26:XCME", "tok") == "/NESZ26:XCME"
    assert len(api) == 2                                          # the futures root and the pair


def test_a_slash_is_crypto_only_when_listed(api):
    """BRK/A is a stock (share class A), not a crypto pair: tastytrade says, not the slash."""
    assert market.resolve_symbol("BRK/A", "tok") == "BRK/A"
    assert market.symbol_kind("BRK/A", "tok") == "equity"
    assert "/instruments/equities/BRK%2FA" in api
    assert market.symbol_kind("BTC/USD:CXTALP", "tok") == "crypto"
    assert orders.instrument("brk/b").symbol == "BRK/B"
    n = len(api)
    market.resolve_symbol("BRK/A", "tok")
    assert len(api) == n                                          # looked up once


# ---- orders.instrument / typed / fronts ----

def test_a_futures_instrument_takes_one_request_not_two(api):
    i = orders.instrument("/NES")
    assert (i.type, i.symbol, i.streamer, i.tick) == ("Future", "/NESZ6", "/NESZ26:XCME", D("0.25"))
    assert len(api) == 1, api          # it used to fetch the product's contracts twice
    orders.instrument("/NES")
    assert len(api) == 1               # cached


def test_typed_needs_no_request_for_a_stock(api):
    i = orders.typed("Equity", "aapl")
    assert (i.type, i.symbol, i.tick) == ("Equity", "AAPL", None) and api == []
    # and it is the Instrument instrument() would have returned, cents and all
    j = orders.instrument("AAPL")
    assert (i.type, i.symbol, i.tick, i.streamer) == (j.type, j.symbol, j.tick, j.streamer)
    assert i.decimals(D("223.50")) == 2 and i.decimals(D("0.42")) == 4


def test_typed_still_looks_up_the_kinds_that_carry_their_own_tick(api):
    assert orders.typed("Future", "/NES").tick == D("0.25") and len(api) == 1


def test_fronts_takes_one_request_for_every_root(api):
    got = orders.fronts(["/NES", "/NNQ", "/ZZZ"])
    assert len(api) == 1 and api[0].count("product-code[]=") == 3
    assert got["/NES"].symbol == "/NESZ6" and got["/NNQ"].symbol == "/NNQZ6"
    assert "/ZZZ" not in got                      # nothing listed: left out, as front() raises
    assert got["/NES"].tick == D("0.25")


def test_fronts_reuses_a_fresh_contract_and_matches_front(api):
    one = orders.front("/NES")
    n = len(api)
    assert orders.fronts(["/NES"]) == {"/NES": one} and len(api) == n   # fresh: no request
    assert orders.instrument("/NES") is one                            # the root keeps its contract


def test_fronts_rolls_once_the_contract_is_stale(api, monkeypatch):
    orders.fronts(["/NES"])
    n = len(api)
    monkeypatch.setattr(orders, "FRONT_TTL", -1)      # the contract we picked is stale
    monkeypatch.setattr(market, "FUTURES_TTL", -1)    # and so is the listing it came from
    orders.fronts(["/NES"])
    assert len(api) == n + 1


def test_a_listing_is_never_held_longer_than_the_contract_picked_from_it():
    """A roll has to show: fronts() re-picks after FRONT_TTL, so the listing it re-picks from
    must have expired by then, or it would pick the old month out of the memo again."""
    assert market.FUTURES_TTL < orders.FRONT_TTL


def test_a_products_contracts_are_asked_for_once(api):
    """The streamer symbol and the tick size of one product used to cost a request each, for the
    identical URL (resolve_symbol, then tick_size / instrument())."""
    market.futures_contracts(["NES"], "tok")
    assert len(api) == 1
    market.futures_contracts(["NES"], "tok")
    assert len(api) == 1                                   # memoized
    market.resolve_symbol("/NES", "tok")
    market.tick_size("/NESZ26:XCME", "future", "tok")
    orders.instrument("/NES")
    assert len(api) == 1, api                              # all three off the same listing
    market.clear_futures()
    market.futures_contracts(["NES"], "tok")
    assert len(api) == 2                                   # a refresh asks again


def test_only_the_codes_not_already_known_are_fetched(api):
    market.futures_contracts(["NES"], "tok")
    assert len(api) == 1
    by = market.futures_contracts(["NES", "NNQ"], "tok")   # NES known, NNQ not
    assert len(api) == 2 and "product-code[]=NNQ" in api[1] and "product-code[]=NES" not in api[1]
    assert [c["symbol"] for c in by["NES"]] == ["/NESZ6", "/NESH7"] and len(by["NNQ"]) == 3


def test_a_product_with_nothing_listed_is_not_asked_for_twice(api):
    assert market.futures_contracts(["ZZZ"], "tok")["ZZZ"] == []
    assert market.futures_contracts(["ZZZ"], "tok")["ZZZ"] == []
    assert len(api) == 1


def test_fronts_without_roots_asks_nothing(api):
    assert orders.fronts([]) == {} and api == []
