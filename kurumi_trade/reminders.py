"""Reminders for open positions, shown in the portfolio's reminders section: what a position needs done soon.

- A futures contract: "roll: <next> more traded" once the next listed contract that isn't closing only (next_contract) traded more on the previous trade date (the daily bars' volume, prev_day; today's volume resets at each open and swaps back and forth); "closing only" once tastytrade's listing says so, "closing only MM/DD" from CLOSE_DAYS trading days before its closing-only-date (CME trading days: weekdays but CME holidays, trading_days). A click sends the next contract.
- An option: "last trading day" on its last trading day (tastytrade's stops-trading-at, ET: AM-settled index options stop the day before expiration, SPX 12/18 on 12/17; last_day). A click sends the option.
"""
import urllib.parse
from datetime import date, datetime, timedelta, timezone

from .api import access_token, request
from .market import NY

CLOSE_DAYS = 5  # trading days before the closing-only date the reminder starts
FUTURES_DAY_H = 6  # a futures trade date starts at 18:00 ET the evening before: now + 6 h is in it
_last_day = {}  # option symbol -> its last trading date (YYYY-MM-DD, ET): never changes, kept until a refresh


def clear():
    """Forget the kept dates (a refresh: everything is read again)."""
    _last_day.clear()


def trade_date(now_s):
    """The futures trade date at time now_s (s): from 18:00 ET it is the next day's."""
    return (datetime.fromtimestamp(now_s, NY) + timedelta(hours=FUTURES_DAY_H)).date()


def trading_days(cal, a, b):
    """CME trading days after date a up to and including b (0 when b <= a). cal: a futures market.Calendar."""
    n, d = 0, a + timedelta(days=1)
    while d <= b:
        n += cal.day_type(d) not in (None, "closed")
        d += timedelta(days=1)
    return n


def next_contract(item, items):
    """The listed contract after item (a later expiration, nearest first) that isn't closing only; None if none."""
    later = [f for f in items if f["expiration-date"] > item["expiration-date"] and not f.get("is-closing-only")]
    return min(later, key=lambda f: f["expiration-date"], default=None)


def bar_date(t):
    """A daily bar's trade date: the feed stamps it 00:00 UTC of that date."""
    return datetime.fromtimestamp(t / 1000, timezone.utc).date()


def prev_day(bar_sets, today):
    """The latest trade date before today any of the bar sets ({t: volume}) has a bar on, or None."""
    days = [bar_date(t) for bars in bar_sets for t in bars if bar_date(t) < today]
    return max(days, default=None)


def day_volume(bars, day):
    return sum(v for t, v in bars.items() if bar_date(t) == day)


def mmdd(iso):
    """A date as the app writes one, with its year: MM/DD/YYYY."""
    return f"{iso[5:7]}/{iso[8:10]}/{iso[:4]}"


def future_lines(item, items, bars, cal, today):
    """A futures position's reminders, [(date to sort by, text, symbol a click sends)]. item: its contract (market.futures_contracts item), items: its product's listed contracts, bars: streamer symbol -> {t: volume} of daily bars whose history has all come (missing: not known yet, no roll reminder from it), today: the trade date (trade_date)."""
    out, cod = [], item.get("closing-only-date") or item["expiration-date"]
    nxt = next_contract(item, items)
    send = nxt["symbol"] if nxt else item["symbol"]
    if nxt:
        a, b = bars.get(item["streamer-symbol"]), bars.get(nxt["streamer-symbol"])
        if a is not None and b is not None:
            d = prev_day([a, b], today)
            if d and day_volume(b, d) > day_volume(a, d):
                out.append((cod, f"roll: {nxt['symbol']} more traded", send))
    if item.get("is-closing-only"):
        out.append((cod, "closing only", send))
    elif trading_days(cal, today, date.fromisoformat(cod)) <= CLOSE_DAYS:
        out.append((cod, f"closing only {mmdd(cod)}", send))
    return out


def option_line(symbol, last, today):
    """An option position's reminder on its last trading day (last: YYYY-MM-DD, today: the ET date), else None."""
    if last and last[:10] == today.isoformat():
        return last[:10], "last trading day", symbol
    return None


def last_day(kind, symbol):
    """An option's last trading date (YYYY-MM-DD, ET): stops-trading-at (AM-settled index options stop the day before expiration), else expires-at, else its expiration date. One request per option, once: kept for the process (it never changes). Errors raise (asked again next time)."""
    if symbol not in _last_day:
        path = "/instruments/" + ("equity-options/" if kind == "Equity Option" else "future-options/")
        d = request("GET", path + urllib.parse.quote(symbol, safe=""), access_token())["data"]
        t = d.get("stops-trading-at") or d.get("expires-at")
        _last_day[symbol] = (datetime.fromisoformat(t.replace("Z", "+00:00")).astimezone(NY).date().isoformat()
                             if t else d.get("expiration-date"))
    return _last_day[symbol]
