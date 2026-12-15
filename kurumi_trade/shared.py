"""GET results shared by the widget processes of one session, so two windows that need the same
data (the watchlist and the mini charts on one list, the portfolio's and the trade window's
balances) don't each fetch it.

A result is kept in the session temp dir (`shared/`, one file per path, owner-only) with the time
its request was sent. `get(path, max_age)` returns it while it is younger than max_age, else
fetches (holding the file's lock: another process asking meanwhile waits and takes that answer
rather than sending its own). Failures aren't kept: the next caller tries again. Without a
session dir (standalone, tests) every call fetches."""
import fcntl
import hashlib
import json
import os
import time

from .api import access_token, request
from .paths import session_dir


def get(path, max_age, since=None, fetch=None):
    """(data, sent_at): the GET answer for path, fetched at most max_age s ago and, with since
    (a time.time()), not before since (something changed then: a fresh answer). fetch() does the
    request (default: GET path)."""
    fetch = fetch or (lambda: request("GET", path, access_token()))
    d = session_dir()
    fd = None
    if d is not None:
        try:
            (d / "shared").mkdir(mode=0o700, exist_ok=True)
            fd = os.open(d / "shared" / (hashlib.sha1(path.encode()).hexdigest() + ".json"),
                         os.O_RDWR | os.O_CREAT, 0o600)
        except OSError:  # the session dir is gone (the session ended)
            fd = None
    if fd is None:
        t = time.time()
        return fetch(), t
    with os.fdopen(fd, "r+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            kept = json.loads(f.read() or "null")
        except ValueError:
            kept = None
        now = time.time()
        if (isinstance(kept, dict) and kept.get("path") == path and 0 <= now - kept["t"] < max_age
                and (since is None or kept["t"] >= since)):
            return kept["data"], kept["t"]
        data = fetch()
        f.seek(0)
        f.truncate()
        f.write(json.dumps({"path": path, "t": now, "data": data}))
        return data, now
