"""The app's time limits, each defined once. Ages and waits go by the wall clock (time.time()): it goes on while the Mac sleeps, so what was read before a sleep is old after it (time.monotonic() stops)."""
import errno
import random
import socket
import time

PACE = 1.0     # s: live data (quotes; the account while its stream is down) is read this often; also how often anything needed and missing is asked for again
LATE = 2.0     # s: something expected hasn't come: a read counts as unanswered, a silent stream as dropped, data as old (dim, not usable for an order), an order's outcome as unknown
CHECK = 60.0   # s: the account is read this often though it is streamed, the watchlists too; the longest wait between tries
TYPING = 0.2   # s after the last key typed in a box before the app acts on the text by itself (symbol search, the trade form's dry runs); a click or a value that changes by itself has no wait
KEEP = 600.0   # s: everything else (option chains, contracts, hours, symbol details, earnings, holidays, tokens) is used this long before it is asked for again


def age(at, now=None):
    """s since `at` (time.time()); a time ahead of now (the clock was set back) counts as long ago."""
    a = (time.time() if now is None else now) - at
    return a if a >= 0 else float("inf")


class Offline(OSError):
    """The request never left this Mac (no network): tastytrade didn't get it."""


UNREACHED = {errno.ENETUNREACH, errno.ENETDOWN, errno.EHOSTUNREACH, errno.EHOSTDOWN, errno.ECONNREFUSED,
             errno.EADDRNOTAVAIL}


def offline(e):
    """Whether e says there is no network (no address for the name, no way there)."""
    return isinstance(e, (Offline, socket.gaierror)) or isinstance(e, OSError) and e.errno in UNREACHED


class Backoff:
    """When something unanswered may be asked for again: PACE s later, doubling up to CHECK, a little random (tastytrade's rate-limit guide); the first answer resets it. Offline, every PACE s: nothing reaches tastytrade then."""

    def __init__(self):
        self.fails, self.until, self.error = 0, 0.0, None

    def failed(self, e=None):
        self.error = e
        if offline(e):
            wait = PACE
        else:
            wait = min(PACE * 2 ** min(self.fails, 10), CHECK) * random.uniform(0.9, 1.1)
            self.fails += 1
        self.until = time.time() + wait

    def ok(self):
        self.fails, self.until, self.error = 0, 0.0, None

    def left(self):
        """s still to wait (0: ask now)."""
        left = self.until - time.time()
        return left if 0 < left <= 1.2 * CHECK else 0.0  # (more: the clock was set back)


class Trouble:
    """A failure that keeps coming back: only a problem once it has lasted LATE s."""

    def __init__(self):
        self.at = self.error = None

    def set(self, error):
        """The last try's failure (text), or None: it worked."""
        self.at = None if error is None else self.at or time.time()
        self.error = error

    def text(self):
        return self.error if self.at is not None and age(self.at) > LATE else None


class Pulse:
    """Whether a websocket is alive: pinged every PACE s; nothing heard on it, the answers included, for LATE s: it is dead (check() raises). seen: when it was last heard from."""

    def __init__(self, ws):
        self.ws, self.seen, self.sent, self.answer = ws, time.time(), 0.0, None

    async def check(self, heard=False):
        """Call it a few times a second, heard: a message came. Returns whether an answer did."""
        answered = False
        if self.answer is not None and self.answer.done():
            self.answer, answered = None, not self.answer.cancelled() and not self.answer.exception()
        if heard or answered:
            self.seen = time.time()
        if age(self.seen) > LATE:
            raise ConnectionError(f"no answer for {LATE:g} s")
        if self.answer is None and age(self.sent) >= PACE:
            self.sent = time.time()
            self.answer = await self.ws.ping()
        return answered
