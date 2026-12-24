"""The login and the kept answers (api.Reads): offline, on a test clock where ages matter."""
import io
import json
import socket
import threading
import time
import urllib.error

import pytest

from kurumi_trade import api
from kurumi_trade.timing import KEEP, Backoff, Offline


@pytest.fixture
def login(monkeypatch):
    monkeypatch.setattr(api, "_tok", {"t": -1e18, "v": None})
    monkeypatch.setattr(api, "_login", {"refused": None, "wait": Backoff()})


@pytest.fixture
def clock(monkeypatch):
    t = [time.time()]
    monkeypatch.setattr(time, "time", lambda: t[0])
    return t


class Resp(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): pass


def test_an_expired_login_is_renewed_but_the_request_not_sent_again(monkeypatch, login):
    """An order refused with 401 must not go out a second time by itself."""
    tokens, sent = iter(["old", "new"]), []
    monkeypatch.setattr(api, "get_access_token", lambda: next(tokens))

    def urlopen(req, timeout):
        sent.append(req.get_header("Authorization"))
        if sent[-1] == "Bearer old":
            raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO(b"{}"))
        return Resp(b'{"data": 1}')
    monkeypatch.setattr(api.urllib.request, "urlopen", urlopen)
    with pytest.raises(api.ApiError):
        api.request("POST", "/accounts/x/orders", api.access_token(), body={})
    assert sent == ["Bearer old"]
    assert api.request("POST", "/accounts/x/orders", api.access_token(), body={}) == {"data": 1}
    assert sent == ["Bearer old", "Bearer new"]


def test_the_old_login_goes_on_while_its_renewal_isnt_answered(monkeypatch, login, clock):
    answers = iter(["a", OSError("timed out"), "b"])

    def get():
        a = next(answers)
        if isinstance(a, Exception):
            raise a
        return a
    monkeypatch.setattr(api, "get_access_token", get)
    assert api.access_token() == "a"
    clock[0] += KEEP + 1
    assert api.access_token() == "a"  # no answer: the old one is still good
    assert api.access_token() == "a"  # (not asked again yet)
    clock[0] += 5
    assert api.access_token() == "b"


def test_a_refused_login_is_tried_once_until_a_refresh(monkeypatch, login, clock):
    tried = []

    def get():
        tried.append(1)
        raise api.ApiError(400, "invalid_grant", "{}")
    monkeypatch.setattr(api, "get_access_token", get)
    for _ in range(3):
        with pytest.raises(api.LoginRefused):
            api.access_token()
        clock[0] += 1000
    assert len(tried) == 1 and "press refresh" in api.login_refused().reasons()

    def frames():
        n, tb = 0, api.login_refused().__traceback__
        while tb:
            n, tb = n + 1, tb.tb_next
        return n
    for _ in range(50):  # the kept exception raised again and again holds no more frames each time (it did: memory ran out in hours)
        with pytest.raises(api.LoginRefused):
            api.access_token()
    assert frames() <= 2
    api.clear()
    with pytest.raises(api.LoginRefused):
        api.access_token()
    assert len(tried) == 2


@pytest.fixture
def http(monkeypatch):
    """tastytrade: {path: answer, an exception, or a function}; .calls: the paths asked for."""
    monkeypatch.setattr(api, "access_token", lambda: "t")

    class Http(dict):
        calls = []

        def __call__(self, method, path, *a, **k):
            self.calls.append(path)
            got = self[path]
            got = got() if callable(got) else got
            if isinstance(got, Exception):
                raise got
            return json.dumps(got).encode()
    h = Http()
    h.calls = []
    monkeypatch.setattr(api, "_http", h)
    return h


def test_an_answer_is_kept_ten_minutes_a_no_too(http, clock):
    http["/instruments/equities/F"] = {"data": 1}
    http["/instruments/equities/XX"] = api.ApiError(404, "not found")
    for _ in range(3):
        assert api.request("GET", "/instruments/equities/F") == {"data": 1}
        with pytest.raises(api.ApiError):
            api.request("GET", "/instruments/equities/XX")
    assert http.calls == ["/instruments/equities/F", "/instruments/equities/XX"]
    clock[0] += KEEP + 1
    api.request("GET", "/instruments/equities/F")
    assert len(http.calls) == 3
    clock[0] -= 3600  # the clock set back: not younger than it is
    api.request("GET", "/instruments/equities/F")
    assert len(http.calls) == 4


def test_everyone_who_asks_at_once_shares_one_request(http):
    gate = threading.Event()
    http["/market-metrics?symbols=F"] = lambda: gate.wait(2) and {"data": 7}
    got = []
    ts = [threading.Thread(target=lambda: got.append(api.request("GET", "/market-metrics?symbols=F"))) for _ in range(5)]
    [t.start() for t in ts]
    time.sleep(0.05)
    gate.set()
    [t.join(2) for t in ts]
    assert got == [{"data": 7}] * 5 and len(http.calls) == 1


def test_no_answer_is_asked_again_after_longer_and_longer_waits(http, clock):
    path = "/option-chains/F/nested"
    http[path] = OSError("timed out")
    at, t0 = [], clock[0]
    while clock[0] - t0 < 200:
        n = len(http.calls)
        with pytest.raises(OSError):
            api.request("GET", path)
        if len(http.calls) > n:
            at.append(clock[0] - t0)
        clock[0] += 0.25
    gaps = [b - a for a, b in zip(at, at[1:])]
    assert 0.5 <= gaps[0] <= 1.75 and all(b > a for a, b in zip(gaps[:4], gaps[1:5])) and max(gaps) <= 75
    http["/market-metrics?symbols=F"] = {"data": 1}  # another kind waits for itself only
    assert api.request("GET", "/market-metrics?symbols=F")
    clock[0] += 100
    http[path] = {"data": 2}
    assert api.request("GET", path) == {"data": 2}


def test_offline_is_tried_every_second():
    b = Backoff()
    for _ in range(6):
        b.failed(Offline("no network"))
        assert b.left() <= 1.3


def test_no_network_is_told_from_no_answer(monkeypatch):
    def fail(reason):
        def urlopen(req, timeout):
            raise urllib.error.URLError(reason)
        monkeypatch.setattr(api.urllib.request, "urlopen", urlopen)
    fail(socket.gaierror(8, "nodename nor servname provided"))
    with pytest.raises(Offline):
        api._http("GET", "/x")
    fail(TimeoutError("timed out"))
    with pytest.raises(OSError) as e:
        api._http("GET", "/x")
    assert not isinstance(e.value, Offline)


def test_a_window_asks_the_session_and_keeps_the_answers_age(monkeypatch, clock):
    asked = []
    monkeypatch.setattr(api, "ask", lambda *a: asked.append(a) or ({"data": 1}, clock[0] - 500))
    path = "/instruments/equities/F"
    assert api.access_token() is None
    api.request("GET", path, api.access_token())
    api.request("GET", path, api.access_token())
    assert asked == [("GET", path, None)]
    clock[0] += 101  # 601 s since tastytrade was asked
    api.request("GET", path)
    assert len(asked) == 2
    api.request("POST", "/accounts/x/orders/dry-run", None, body={"a": 1})
    assert asked[-1] == ("POST", "/accounts/x/orders/dry-run", {"a": 1})
