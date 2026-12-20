"""Trading hours for bar filling (charts and mini charts): where a bar without trades is filled flat and where the line joins; outside them a gap. Everything about them is in this module and nowhere else: the hours (HOURS), the conditions a date is told by (tags), and the stored symbols that tastytrade's data can't place (INDEX_TYPE, FUTURE_TYPE, SECTOR_TYPE). Nothing of the network here: market.Calendar turns a date into blocks with it, market.hours_of / orders.option_hours pick a symbol's row.

Goals, in order: never underfill (a real trade is always drawn, filled or not); one row per product type, each cell covering the widest hours any product of the type trades in on that kind of day, so slight overfilling is accepted (halts, a quiet product's empty hours).

To change something: an hour is a cell of HOURS; a new condition ("the day before a closed day") is a tag in `tags`, used by whichever cells need it; a symbol in the wrong row is an entry of the stored symbols. tests/test_hours.py has one real date per exception.

Checked 12/2026 against the feed (1h bars since 03/2026, 15m and 5m since 09/2026, 1m indexes over 20 days, ~1640 symbols) and the exchanges' schedules (CME's hours for 12/2025-05/2028, Cboe, NYSE, Nasdaq). What it leaves: the notes at the end of this file.
"""
from datetime import timedelta
from functools import lru_cache

# The hours, New York time: row (product type) -> day tag -> blocks "open-close open-close". A block whose close isn't later than its open starts the evening before ("20:00-20:00": from 20:00 the day before; "18:00-17:00"). "none": no hours. A row uses the first of the date's tags (tags, most specific first) it has a cell for; none of them: no hours that day.
HOURS = {
    "stock": {"trading": "20:00-20:00", "half": "20:00-17:00", "weekend": "20:00-20:00"},  # (weekend: the overnight venues' session, Fri 20:00 to Mon 04:00, since 12/11/2026)
    "opt_1600": {"trading": "9:30-16:00", "half": "9:30-13:00"},
    "opt_1615": {"trading": "9:30-16:15", "half": "9:30-13:15"},
    "opt_extended": {"trading": "7:30-9:25 9:30-16:15", "half": "7:30-9:25 9:30-13:15"},
    "opt_overnight": {"trading": "20:15-9:25 9:30-17:00", "half": "20:15-9:25 9:30-13:15", "holiday": "20:15-11:30",
                      "holiday:good_friday": "none"},
    "stock_index": {"trading": "9:30-16:05", "half": "9:30-13:05"},  # (the close settles until 16:05: the stocks' official closing prices come in)
    "vol_index": {"trading": "3:15-9:25 9:30-16:15", "half": "3:15-9:25 9:30-13:15", "holiday": "3:15-11:30",
                  "holiday:good_friday": "none"},
    "vol_index_day": {"trading": "9:30-16:15", "half": "9:30-13:15"},
    "cur_index": {"trading": "8:00-17:15", "half": "8:00-14:15"},
    "fut_eqrates": {"trading": "18:00-17:00", "half": "18:00-13:15", "holiday": "18:00-13:00",
                    "holiday:good_friday": "18:00-11:15"},  # (equity index futures stop at 9:15 then, rates at 11:15: the later one)
    "fut_vix": {"trading": "18:00-17:00", "half": "18:00-13:15", "holiday": "18:00-11:30", "holiday:good_friday": "18:00-9:15"},
    "fut_energy_metals": {"trading": "18:00-17:00", "half": "18:00-14:45", "half:before_closed": "18:00-13:45",
                          "holiday": "18:00-14:30", "holiday:friday": "18:00-13:00", "holiday:good_friday": "none"},
    "fut_fx": {"trading": "18:00-17:00", "half": "18:00-14:45", "half:before_closed": "18:00-13:45",
               "holiday": "18:00-17:00", "holiday:friday": "18:00-13:00", "holiday:good_friday": "18:00-11:15"},
    "fut_grains": {"trading": "20:00-8:45 9:30-14:20", "half": "20:00-8:45 9:30-13:05",
                   "trading:after_major": "9:30-14:20", "half:after_major": "9:30-13:05"},  # (no night session after those holidays)
    "fut_livestock": {"trading": "9:30-14:05", "half": "9:30-13:15"},
    "fut_247": {"any": "0:00-17:00 17:02-24:00", "sat": "0:00-3:00 5:00-24:00", "sun": "0:00-24:00"},  # (CME's 24/7 futures: a 2-minute break Mon-Fri, maintenance Sat 3:00-5:00; holidays as any day)
    "crypto": {"any": "0:00-24:00"},
}

# Which symbol gets which row. An option's: orders.option_hours (tastytrade's session rules for its underlying, its stop time, its underlying's class); a futures option's: its future's.
DEFAULT_HOURS = {"equity": "stock", "option": "opt_1615", "index": "stock_index", "future": "fut_eqrates", "crypto": "crypto"}
INDEX_TYPE = {"VIX": "vol_index", "RVX": "vol_index_day",  # an index has no hours in tastytrade's data: every other one is a stock index
              "XDB": "cur_index", "XDC": "cur_index", "XDE": "cur_index", "XDN": "cur_index"}
FUTURE_TYPE = {"VX": "fut_vix", "VXM": "fut_vix",          # sector Equity Index, but they stop at 11:30 on holidays
               "LE": "fut_livestock", "HE": "fut_livestock",  # sector Agriculture, as the grains
               "1OZ": "fut_247", "SIC": "fut_247"}           # sector Metals, which keeps ordinary hours
SECTOR_TYPE = {"Equity Index": "fut_eqrates", "Interest Rates": "fut_eqrates", "Energy": "fut_energy_metals",
               "Metals": "fut_energy_metals", "FX": "fut_fx", "Agriculture": "fut_grains", "Cryptocurrencies": "fut_247"}  # tastytrade's market-sector; any other: DEFAULT_HOURS


def tags(d, base):
    """The tags of date d, most specific first, "any" last. base(date): its date type from tastytrade's two calendars, "trading" | "half" | "holiday" | "closed" (market.Calendar.day_type: holiday, a stock market holiday on which futures trade a short session; closed, nothing trades), asked for d and its neighbours.

    - sat, sun, then weekend: the day of the week (no date type on those).
    - holiday:good_friday: a holiday on a Friday in March or April. tastytrade's calendar has Good Friday as a holiday, not a closed day, only in the years CME opens for the jobs report (2026; next about 2034).
    - holiday:friday: a holiday on a Friday (Juneteenth, July 3): no session follows that evening, so everything stops by 13:00.
    - half:before_closed: a half day whose next day is closed (12/24): energy, metals and FX close an hour earlier than on the other half day.
    - trading:after_major, half:after_major: the day before was a closed day (Christmas, New Year's), a holiday followed by a half day (Thanksgiving) or a holiday in July (Independence Day): the grains have no night session then, as they do after the Monday holidays.
    """
    wd = d.weekday()
    if wd >= 5:
        return ["sat" if wd == 5 else "sun", "weekend", "any"]
    b, out = base(d), []
    if b == "holiday" and wd == 4:
        out += ["holiday:good_friday"] if d.month in (3, 4) else []
        out.append("holiday:friday")
    if b == "half" and base(d + timedelta(days=1)) == "closed":
        out.append("half:before_closed")
    if b in ("trading", "half"):
        p = d - timedelta(days=1)
        before = base(p) if p.weekday() < 5 else None
        if before == "closed" or (before == "holiday" and (b == "half" or p.month == 7)):
            out.append(b + ":after_major")
    return out + [b, "any"]


@lru_cache(maxsize=None)
def parse(cell):
    """A cell's blocks: ((open, close), ...) in minutes from the date's midnight, New York wall clock; an open on the evening before is negative."""
    out = []
    for part in ("" if cell == "none" else cell).split():
        (oh, om), (ch, cm) = (map(int, x.split(":")) for x in part.split("-"))
        o, c = oh * 60 + om, ch * 60 + cm
        out.append((o - 1440 if o >= c else o, c))
    return tuple(out)


def blocks(row, day_tags):
    """The blocks (parse) of a row on a date with these tags."""
    cells = HOURS[row]
    return parse(next((cells[t] for t in day_tags if t in cells), "none"))


# What the table leaves (12/2026). A trade outside the hours is drawn anyway, with nothing filled around it; an index value there only when it isn't the last one again (market.Calendar.resent).
# Underfilling: the stock weekend session before a Monday holiday (the table stops Sunday 20:00; how long the venue runs then isn't published: see 01/18/2027); tastytrade's calendar marks 7/2/2027 and 12/23/2027 as half days (the exchanges don't), and CME's provisional 2027 hours have rates until 14:30 on 7/5/2027: check those dates as they come.
# Overfilling: livestock half days 10 min (13:05 on three of four, 13:15 on 12/24/2025); equity index futures 2 h on a Good Friday with a session (they share the rates' row); the 24/7 futures' bars from before they went 24/7 (crypto 05/29, 1OZ 07/24, SIC 09/11/2026) and CME's longer Saturday maintenance (seven Saturdays in 2026); the stock weekend after a Friday holiday (filled from Friday 20:00; unpublished: see 12/25/2026); the grains' night after Juneteenth on a Monday to Thursday (assumed open, as after the Monday holidays: see 06/19/2028); NDX and XND 4 minutes a day (final at 16:00, the other stock indexes settle until 16:05).
# Not checked by trades: the 16:00 close of the PHLX index options (tastytrade's stop times; XAU, OSX, UTY, HGX, BKX, XDB, XDC, XDE, XDN); the July part of after_major (CME's provisional 07/05/2027 and CBOT's older notices).
