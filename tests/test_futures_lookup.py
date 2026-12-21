"""Futures contract lookup and the per-symbol Instrument: one request where there used to be several, and none at all for a stock. Offline: every request is faked and counted."""
from decimal import Decimal

import json
import time

import pytest

from kurumi_trade import api as api_mod, market, orders
from kurumi_trade.timing import KEEP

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
    """Fakes tastytrade's answers and records every URL asked for."""
    seen = []

    def fake(method, path, *a, **k):
        return json.dumps(answer(path)).encode()

    def answer(path):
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
            raise api_mod.ApiError(404, "Not Found")
        raise AssertionError(f"unexpected request {path}")

    monkeypatch.setattr(api_mod, "_http", fake)
    monkeypatch.setattr(api_mod, "access_token", lambda: "tok")
    monkeypatch.setattr(orders, "access_token", lambda: "tok")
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


def test_a_long_list_is_asked_for_in_parts_and_a_retry_asks_only_for_the_rest(api, monkeypatch):
    """One request for 65 products never came within LATE s, so the list never loaded."""
    codes = [f"A{i:02}" for i in range(44)] + ["NES"]
    real, down = api_mod._http, [True]

    def http(method, path, *a, **k):
        if down[0] and "product-code[]=NES" in path:
            raise TimeoutError("timed out")
        return real(method, path, *a, **k)
    monkeypatch.setattr(api_mod, "_http", http)
    with pytest.raises(OSError):
        market.futures_contracts(codes, "tok")
    assert [p.count("product-code[]=") for p in api] == [20, 20]  # the last part failed
    down[0] = False
    api_mod.reads.clear()                                         # (its wait after a failure)
    by = market.futures_contracts(codes, "tok")
    assert [p.count("product-code[]=") for p in api] == [20, 20, 5]
    assert set(by) == set(codes) and [c["symbol"] for c in by["NES"]] == ["/NESZ6", "/NESH7"]


def test_a_root_costs_one_request_and_carries_its_tick(api):
    f = market.futures_contract("/NES", "tok")
    assert (f["symbol"], f["streamer-symbol"]) == ("/NESZ6", "/NESZ26:XCME") and len(api) == 1


def test_an_explicit_contract_is_found_in_its_products_listing(api):
    f = market.futures_contract("/NESH7", "tok")            # "NESH7" is no product code: its product NES, looked in first
    assert f["symbol"] == "/NESH7"
    assert api == ["/instruments/futures?product-code[]=NES"]  # one request, none for "NESH7" as a product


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


def test_a_front_contract_is_reused_until_the_listing_is_old(api, monkeypatch):
    one = orders.fronts(["/NES"])["/NES"]
    assert orders.fronts(["/NES"]) == {"/NES": one} and len(api) == 1
    assert orders.instrument("/NES") is one
    now = time.time()
    monkeypatch.setattr(api_mod.time, "time", lambda: now + KEEP + 1)  # a roll can show
    rolled = [dict(NES[0], **{"active-month": False}), dict(NES[1], **{"active-month": True})]
    real = api_mod._http
    monkeypatch.setattr(api_mod, "_http", lambda m, p, *a, **k: real(m, p) and json.dumps({"data": {"items": rolled}}).encode())
    assert orders.fronts(["/NES"])["/NES"].symbol == "/NESH7" and len(api) == 2
    assert orders.instrument("/NES").symbol == "/NESH7" and len(api) == 2  # a root follows it


def test_a_products_contracts_are_asked_for_once(api):
    """The streamer symbol and the tick size of one product used to cost a request each, for the identical URL (resolve_symbol, then tick_size / instrument())."""
    market.futures_contracts(["NES"], "tok")
    assert len(api) == 1
    market.futures_contracts(["NES"], "tok")
    assert len(api) == 1                                   # memoized
    market.resolve_symbol("/NES", "tok")
    market.tick_size("/NESZ26:XCME", "future", "tok")
    orders.instrument("/NES")
    assert len(api) == 1, api                              # all three off the same listing
    orders.clear_caches()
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


def test_both_holiday_lists_are_asked_for_together_and_a_failure_is_raised(monkeypatch):
    import threading
    asked, both = [], threading.Barrier(2, timeout=2)

    def request(method, path, access):
        asked.append(path)
        both.wait()  # (passes only if the two are asked for at the same time)
        return {"data": path}
    monkeypatch.setattr(market, "request", request)
    got = market.load_holidays("tok")
    assert got == {"equity": "/market-time/equities/holidays", "cme": "/market-time/futures/holidays/CME"} and len(asked) == 2

    def down(method, path, access):
        if "CME" in path:
            raise OSError("down")
        return {"data": []}
    monkeypatch.setattr(market, "request", down)
    with pytest.raises(OSError):
        market.load_holidays("tok")


def test_the_front_contract_is_one_a_position_can_be_opened_in():
    """tastytrade's active month, unless its listing says an opening order would be refused there (is-fraud-risk, closing only): /MBTF7 on 12/20/2026, flagged while /MBTZ6 still traded."""
    def mbt(month, exp, active=False, flagged=False, closing=False):
        return dict(contract("MBT", month, exp, active=active, closing=closing), **{"is-fraud-risk": flagged})
    pick = lambda items: (market.pick_contract(items) or {}).get("symbol")
    z, f, g, h = ("Z6", "2026-12-24"), ("F7", "2027-01-29"), ("G7", "2027-02-26"), ("H7", "2027-03-25")
    assert pick([mbt(*z), mbt(*f, active=True, flagged=True), mbt(*g, flagged=True), mbt(*h)]) == "/MBTZ6"
    assert pick([mbt(*z), mbt(*f, active=True), mbt(*g, flagged=True)]) == "/MBTF7"                  # the active month, open: it
    assert pick([mbt(*z, closing=True), mbt(*f, active=True, flagged=True), mbt(*h)]) == "/MBTH7"   # the nearest that opens
    assert pick([mbt(*z, closing=True), mbt(*f, active=True, flagged=True)]) == "/MBTF7"            # none opens: the active month
    assert pick([mbt(*z, closing=True), mbt(*f, flagged=True)]) == "/MBTF7"                         # none active either: not closing only
    assert pick([mbt(*z), mbt(*f)]) == "/MBTZ6" and pick([]) is None
