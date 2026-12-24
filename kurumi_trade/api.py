"""tastytrade's REST API (stdlib only), and who may ask it: only the main session. A window's
request() goes to the session (Link sets `ask`), so windows share its answers.

- request("GET", path): data the session keeps (Reads): one answer for everyone who asks, used for KEEP s (an option's details: until a refresh), then asked for again. The account, the watchlists and quotes are never kept: whoever reads them times it (account.Account, quotes.Snapshots).
- Anything else (orders, cancels, dry runs, watchlist edits) is sent once, never again by itself.
- A read without any data for LATE s is unanswered. Unanswered reads of one kind wait longer and longer (timing.Backoff); callers just go on asking: until then they get the last error.
- "No" (4xx) is an answer: kept like one.

Secrets: api_keys/tastytrade_client_secret.txt and api_keys/tastytrade_refresh_token.txt (or env TT_CLIENT_SECRET / TT_REFRESH_TOKEN). TT_SANDBOX=1 uses the cert environment.
"""
import http.client
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from .paths import KEY_DIR
from .timing import CHECK, KEEP, LATE, Backoff, Offline, age, offline

BASE = "https://api.cert.tastyworks.com" if os.getenv("TT_SANDBOX") else "https://api.tastyworks.com"
UA = "kurumi-trade/0.1"
VERSION = "20250813"  # the API version the app was written for and tested with (Accept-Version)

ask = None  # in a window: ask(method, path, body) -> (data, when it was read), through the session


class ApiError(RuntimeError):
    def __init__(self, status, message, body=""):
        super().__init__(f"HTTP {status}: {message}")
        self.status, self.body, self.message = status, body, message

    @property
    def definite(self):
        """The server's answer about the request itself (4xx: not found, invalid), as opposed to no answer yet (5xx, timeout 408, rate limit 429, expired login 401): asking again later can't change it."""
        return 400 <= self.status < 500 and self.status not in (401, 408, 429)

    def reasons(self):
        """The API's own error messages ("errors"[].message, else "error".message), or str(self)."""
        try:
            err = json.loads(self.body)["error"]
        except (ValueError, KeyError, TypeError):
            return str(self)
        msgs = [e.get("message") or e.get("code") for e in err.get("errors", [])]
        return "; ".join(m for m in msgs if m) or err.get("message") or str(self)


class LoginRefused(ApiError):
    """tastytrade refused the login. Not tried again until a refresh: repeated failed logins get the IP address blocked for hours."""
    definite = False  # (nothing was said about the request itself)

    def reasons(self):
        return f"login refused ({super().reasons()}): press refresh to try again"


def why(e):
    """An exception as text for the user."""
    if isinstance(e, ApiError):
        return e.reasons()
    if offline(e):
        return "no network"
    return f"{type(e).__name__}: {e}"


def unanswered(e):
    """Whether a read that failed with e simply has no answer yet (no network, timeout, 5xx, 429): to be asked for again."""
    return isinstance(e, OSError) or isinstance(e, ApiError) and not e.definite


def read_secret(name, env=None):
    if env and (v := os.getenv(env)):
        return v.strip()
    p = KEY_DIR / name
    if p.exists():
        return p.read_text().strip()
    raise FileNotFoundError(f"missing {p}" + (f" (or env {env})" if env else ""))


def _http(method, path, token=None, form=None, body=None, timeout=LATE):
    """One request to tastytrade -> the answer's bytes. timeout: s without any data before it is given up (a slow download that goes on isn't)."""
    headers = {"User-Agent": UA, "Accept": "application/json", "Accept-Version": VERSION}
    data = None
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        text = e.read().decode(errors="replace")  # error pages can come gzipped
        if e.code == 401 and token:
            renew(token)  # expired: the next request gets a new one
        raise ApiError(e.code, f"{method} {path.split('?')[0]}: {text[:500]}", text) from None
    except http.client.HTTPException as e:  # cut short
        raise OSError(f"{type(e).__name__}: {e}") from None
    except urllib.error.URLError as e:
        if offline(e.reason):
            raise Offline(str(e.reason)) from None
        raise


def _parse(raw):
    try:
        return json.loads(raw) if raw.strip() else {}  # e.g. a DELETE answered with no body
    except ValueError:
        raise OSError("not understood: the answer isn't JSON") from None


def keep_for(path):
    """s a GET's answer is used: 0 for what its reader times itself, or must have fresh."""
    if path.startswith(("/accounts/", "/market-data/", "/watchlists")):
        return 0.0
    if path.startswith(("/instruments/equity-options/", "/instruments/future-options/", "/customers/me/accounts")):
        return float("inf")  # (an option's details, the account number: they don't change)
    return KEEP


def request(method, path, token=None, form=None, body=None, timeout=None):
    """tastytrade's answer, parsed (shared: don't change it). token: access_token() (a window has none: the session adds its own). timeout: an order's, whose outcome is followed anyway."""
    if ask is not None:
        if method == "GET" and keep_for(path):
            return reads.get(path)
        return ask(method, path, body)[0]
    if method == "GET" and keep_for(path):
        return reads.get(path)
    return _parse(_http(method, path, token, form, body, timeout or LATE))


class _Kept:
    def __init__(self):
        self.busy = threading.Lock()  # held while it is asked for: the others wait for that answer
        self.raw = self.data = self.error = None
        self.at = float("-inf")       # when it was asked for (time.time())
        self.keep = KEEP


class Reads:
    """GET answers by path, each kept for keep_for(path) s. A failed one is asked for again once its kind's Backoff is over (until then: the same error)."""

    def __init__(self):
        self.lock = threading.Lock()
        self.kept = {}   # path -> _Kept
        self.waits = {}  # kind -> Backoff

    @staticmethod
    def kind(path):
        """What waits together after a failure: the endpoint, without its symbol or query."""
        return "/".join(path.split("?")[0].split("/")[:3])

    def clear(self):
        with self.lock:
            self.kept.clear()
            self.waits.clear()

    def _get(self, path):
        with self.lock:
            for p in [p for p, k in self.kept.items() if age(k.at) > k.keep and not k.busy.locked()]:
                if p != path:
                    del self.kept[p]
            k = self.kept.setdefault(path, _Kept())
            wait = self.waits.setdefault(self.kind(path), Backoff())
        with k.busy:
            if age(k.at) <= k.keep:
                if k.error:
                    raise k.error.with_traceback(None)
                return k
            if wait.left():
                raise (wait.error or OSError("no answer")).with_traceback(None)
            sent = time.time()
            try:
                if ask is not None:
                    k.data, k.at = ask("GET", path, None)
                    k.raw = None
                else:
                    k.raw, k.data = _http("GET", path, access_token()), None
                    k.at = sent
                k.error, k.keep = None, keep_for(path)
                wait.ok()
            except ApiError as e:
                if not e.definite:
                    wait.failed(e)
                    raise
                wait.ok()  # ("no" is an answer)
                k.error, k.raw, k.data, k.at, k.keep = e, None, None, sent, KEEP
                raise
            except OSError as e:
                wait.failed(e)
                raise
            return k

    def get(self, path):
        """The answer, parsed (the same object until it is asked for again)."""
        k = self._get(path)
        with k.busy:
            if k.data is None:
                k.data = _parse(k.raw)
            return k.data

    def forget(self, path):
        """An answer that turned out useless (a token refused): asked for again next time."""
        with self.lock:
            self.kept.pop(path, None)

    def at(self, path):
        """When the answer held was asked for (now, when there is none)."""
        k = self.kept.get(path)
        return k.at if k and k.at > 0 else time.time()

    def raw(self, path):
        """(its bytes, when it was asked for), to pass on to a window."""
        k = self._get(path)
        return k.raw, k.at


reads = Reads()


# ---- the login ----
_tok = {"t": -1e9, "v": None}
_tok_lock = threading.Lock()
_login = {"refused": None, "wait": Backoff()}
TOKEN_LIFE = 900.0  # s tastytrade takes an access token


def get_access_token():
    return _parse(_http("POST", "/oauth/token", form={
        "grant_type": "refresh_token",
        "refresh_token": read_secret("tastytrade_refresh_token.txt", "TT_REFRESH_TOKEN"),
        "client_secret": read_secret("tastytrade_client_secret.txt", "TT_CLIENT_SECRET"),
    }))["access_token"]


def access_token():
    """The login's access token, renewed every KEEP s (it expires after 15 minutes; while a renewal isn't answered, the old one goes on). A refused login isn't tried again until
    clear(). None in a window: the session adds its own."""
    if ask is not None:
        return None
    with _tok_lock:
        if age(_tok["t"]) > KEEP:
            if _login["refused"]:
                raise _login["refused"].with_traceback(None)  # (the kept exception, raised again at every request: without this each raise adds its frames to its traceback, which nothing ever drops; 2+ MB a minute with 8 panels asking, 12/24/2026)
            wait = _login["wait"]
            try:
                if wait.left():
                    raise (wait.error or OSError("no answer")).with_traceback(None)
                _tok["v"], _tok["t"] = get_access_token(), time.time()
                wait.ok()
            except (ApiError, OSError) as e:
                if isinstance(e, ApiError) and (e.definite or e.status == 401):
                    _login["refused"] = LoginRefused(e.status, e.message, e.body)
                    raise _login["refused"] from None
                if not wait.left():
                    wait.failed(e)
                if _tok["v"] is None or age(_tok["t"]) > TOKEN_LIFE - CHECK:
                    raise
        return _tok["v"]


def login_refused():
    return _login["refused"]


def renew(token):
    """A request with `token` got 401: drop it if it is still the cached one (the next
    access_token() gets a new one)."""
    with _tok_lock:
        if _tok["v"] == token:
            _tok["v"], _tok["t"] = None, -1e18


def clear():
    """A refresh: every kept answer asked for again, a refused login tried again."""
    reads.clear()
    with _tok_lock:
        _login["refused"] = None
        _login["wait"].ok()
