import io
import urllib.error

from kurumi_trade import api


def test_an_expired_cached_token_is_renewed_and_the_request_sent_once_more(monkeypatch):
    tokens = iter(["old", "new"])
    monkeypatch.setattr(api, "get_access_token", lambda: next(tokens))
    monkeypatch.setattr(api, "_tok", {"t": -1e9, "v": None})
    sent = []

    class Resp(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *a): pass

    def urlopen(req, timeout):
        auth = req.get_header("Authorization")
        sent.append(auth)
        if auth == "Bearer old":
            raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO(b'{"error": {"message": "This token is invalid or has expired"}}'))
        return Resp(b'{"data": 1}')
    monkeypatch.setattr(api.urllib.request, "urlopen", urlopen)
    assert api.request("GET", "/x", api.access_token()) == {"data": 1}
    assert sent == ["Bearer old", "Bearer new"] and api.access_token() == "new"


def test_a_401_with_a_fresh_token_is_not_retried_forever(monkeypatch):
    monkeypatch.setattr(api, "get_access_token", lambda: "t")
    monkeypatch.setattr(api, "_tok", {"t": -1e9, "v": None})
    sent = []

    def urlopen(req, timeout):
        sent.append(1)
        raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO(b"{}"))
    monkeypatch.setattr(api.urllib.request, "urlopen", urlopen)
    try:
        api.request("GET", "/x", api.access_token())
    except api.ApiError as e:
        assert e.status == 401
    assert len(sent) == 2  # once, then once more with a new token
