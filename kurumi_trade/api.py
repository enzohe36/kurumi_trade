"""tastytrade REST API: OAuth2 refresh-token auth and JSON requests (stdlib only).

Secrets: api_keys/tastytrade_client_secret.txt and api_keys/tastytrade_refresh_token.txt
(or env TT_CLIENT_SECRET / TT_REFRESH_TOKEN). TT_SANDBOX=1 uses the cert environment.
"""
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from .paths import KEY_DIR

BASE = "https://api.cert.tastyworks.com" if os.getenv("TT_SANDBOX") else "https://api.tastyworks.com"
UA = "kurumi-trade/0.1"


class ApiError(RuntimeError):
    def __init__(self, status, message, body=""):
        super().__init__(f"HTTP {status}: {message}")
        self.status, self.body = status, body

    def reasons(self):
        """The API's own error messages ("errors"[].message, else "error".message), or str(self)."""
        try:
            err = json.loads(self.body)["error"]
        except (ValueError, KeyError, TypeError):
            return str(self)
        msgs = [e.get("message") or e.get("code") for e in err.get("errors", [])]
        return "; ".join(m for m in msgs if m) or err.get("message") or str(self)


def read_secret(name, env=None):
    if env and (v := os.getenv(env)):
        return v.strip()
    p = KEY_DIR / name
    if p.exists():
        return p.read_text().strip()
    raise FileNotFoundError(f"missing {p}" + (f" (or env {env})" if env else ""))


def request(method, path, token=None, form=None, body=None):
    headers = {"User-Agent": UA, "Accept": "application/json"}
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
        with urllib.request.urlopen(req, timeout=15) as r:
            raw = r.read()
            return json.loads(raw) if raw.strip() else {}  # e.g. a DELETE answered with no body
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")  # error pages can come gzipped
        raise ApiError(e.code, f"{method} {path}: {body[:500]}", body) from None


def get_access_token():
    return request("POST", "/oauth/token", form={
        "grant_type": "refresh_token",
        "refresh_token": read_secret("tastytrade_refresh_token.txt", "TT_REFRESH_TOKEN"),
        "client_secret": read_secret("tastytrade_client_secret.txt", "TT_CLIENT_SECRET"),
    })["access_token"]


_tok = {"t": -1e9, "v": None}
_tok_lock = threading.Lock()


def access_token():
    """Cached access token, renewed every 10 minutes (they expire after ~15)."""
    with _tok_lock:
        if time.monotonic() - _tok["t"] > 600:
            _tok["v"], _tok["t"] = get_access_token(), time.monotonic()
        return _tok["v"]
