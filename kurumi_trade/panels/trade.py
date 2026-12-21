"""Trade panel: place a stock, futures or option order. A vertical form: names left, value boxes right.

- Top row: link group, symbol box (as the chart's); reset at the right: every box cleared (qty empty, day, the session now); the type and the side stay.
- type first: a button per type, abbreviated as the orders list (mid mkt lmt stp stl, orders.TYPE_CODE), the chosen one selected (as the chart's bar size).
- bid, mid, ask (8 chars each in a new panel, QUOTE_CHARS; a wider panel widens the value column 3 chars at a time, a char each, up to QUOTE_MAX: the page's layout, static/panels/trade.js stepWidth; centered in three buttons filling the value column; pushed by the session every second, as auto mid prices from (quotes.Books); mid: the plain mid (Instrument.mid, auto mid's) on the nearest tick), then the price box (named price); clicking one puts it in the price box (the stop box for stop orders), and turns an auto mid or market order into a limit order.
- Boxes the order doesn't use are grayed out and not sent (price: lmt, stl only; stop: stp, stl only; after, if and last: not under stp, stl). Dim text in an empty box is what the order would go out with as it is (hints): price (price_now, sent when nothing is typed) lmt the mid now, exact (11.705 between ticks; sent rounded toward the fill side, side_price), while the quote is under LATE s old, and none for a held order (the mid of another moment: a lmt with a condition or a send time needs its price entered); stl the stop (a limit at the stop); after the time now (ET); nothing where there is no such value (an empty one the order needs is refused). - + on an empty price steps from its dim value. A type picked is taken as meant: the boxes it grays out are emptied (set_type); what was emptied comes back when a later type uses that box again (a misclick undoes), forgotten with the form (new symbol, reset, an orders row). The placing line names the prices sent and where an implied one came from: "limit 4.05 (mid)", "stop limit 3.90 / 3.90 (limit = stop)". Defaults: qty empty (dim: the position while long, else avail; sent as shown), day, the session now (dim; empty when none), the rest empty. The type is the user's: the form switches it only on a bid / mid / ask click (mid / mkt -> lmt).
- pos (shares / contracts held) and avail (shares the buying power pays for at the entered price, the ask for market orders; futures: contracts the derivative buying power covers at one contract's margin, from a dry run; none from an old quote), then the qty box (named qty); clicking one puts it in qty. An empty qty goes out with its dim value (qty_now): pos while long (pos > 0), else avail; none while pos isn't loaded or avail is 0.
- Futures (/MES, /MESZ6) and futures options: prices step by the contract's tick; no session menu (day / good till canceled only; CME trades nearly around the clock).
- Options (.SPY261218C600, ./ESZ6 EW2Z6 261211C6040; usually from the options widget): prices step by the chain's tick tiers; avail: contracts the derivative buying power covers. Equity options: premium x 100 and fees (OPTION_FEE) each, worked out here; futures options: one contract's dry run at the mid (tastytrade adds margin to the premium), scaled to the order's price. Futures' and futures options' dry run goes out as soon as the first quote is in.
- time (in force), sess (session). Sessions the symbol isn't traded in on tastytrade are dim in the session list and can't be picked (orders.sessions: stocks' overnight permission, the option underlying's session rules: XSP / SPX overnight, AAPL extended, most regular only). Not picked, the box shows dim the session open now (session_now, orders.session_at: tastytrade's times), following the clock, when the symbol trades in it and the type can use it (tastytrade takes only limit and stop limit outside regular hours, options only limit: for the rest every other session is dim too, sessions_off); else empty, and an empty session is refused ("session: none"). The session now is the one open when the order goes out: now, or at the after time typed (send_at). Types tastytrade takes in regular hours only (market, stop; options stop limit too: regular_only): only regular can be picked (the rest dim in the list), the box showing it dim while open, empty while closed; one placed while the regular session isn't open then is refused, picked or not (tastytrade would hold it and fill it at the open, wherever that is). A session picked stays until reset / a new symbol. Every row always shows; the ones the order doesn't use (session for futures) are grayed out with their name and not sent. Defaults: auto mid, day, the session now. auto mid (orders.AutoMid, run by the main session) buys / sells qty with a limit order at the plain mid (on the tick, toward the fill side); kept while it is the best price on its side, outbid: cancelled and placed again at the mid of the quote that outbid it, until filled or cancelled; the orders widget shows it as one order.
- The panel keeps its size (resizable); it never grows by itself. Boxes and value buttons shrink with it; a price that doesn't fit is cut with "…" (the button still uses the whole price). Past their full width a wider panel leaves space at the right.
- after (ET, "09:45" or "12/11 09:45"; empty: now), for mid, mkt and lmt: the server holds the order and places it from then on (conditions.py; with a ≥ / ≤ price too: once that is met, watched from then on); so a send time typed makes it a held order, as a condition does: its limit price entered, the session the one open then. stp and stl have none (they rest at tastytrade as they are): grayed and emptied (fit_after); reset with the form. No cancel time (until was removed: a day order's own end depends on its session, so the two could disagree unseen).
- if (a symbol box; empty: its default, shown dim: the traded symbol, an option's underlying) and last: two boxes, ≥ and ≤ fixed in them, a price each: a ≥ or ≤ price filled makes the order conditional, for mid, mkt and lmt (an if symbol picked without a price is refused, not sent at once). The server holds it and places it when that symbol's last price is ≥ / ≤ the price (conditions.py: nothing of it is at tastytrade until then, so it works only while the server runs); buy or sell is the button pressed. One box filled: one order; both: two orders, alike but for the condition (a stop and a take profit in one click: whichever triggers first, and the other is cancelled once the position no longer holds what it closes). Fixed when submitted: quantity (the dim one as shown), open or close, type, price, time (day: until the symbol's trading day ends; gtc), the session picked (none picked: the one open when it triggers; a market order waits for regular hours). A conditional order isn't refused for the session now. The if box is usable under mid, mkt and lmt (emptying it and confirming, Enter or a click outside, clears it, with its prices); stp and stl gray the if and last rows (they rest at tastytrade: the backup that works without the server). Reset with the form. Followed in the status section: waiting, then the order it placed.
- Under buy / sell, in the button: the buying power effect of buying and of selling this order, from a tastytrade dry run each (nothing placed; fees included; opening vs closing by the position), signed (-: buying power used). Priced at: auto mid the mid at that moment rounded toward the fill side (buy up, sell down, as it goes out), limit / stop limit the limit, stop the stop, market the far side at that moment (buying the ask, selling the bid). Dry run only for a new trade (a symbol typed, a row / block / chain / chart trade click) or a changed form value, DRY_WAIT after the last change; prices moving afterwards don't change it. Faded while a change hasn't been dry run yet; "-" for none (a price that isn't a number, selling more than held); a failed dry run goes to the board.
- buy / sell place the order at once, through the main session (op "order"). Below a rule, the status section lists that order's messages, as the controller's problem board ("HH:MM:SS text", the time in the browser's time zone): placing, then one per change (routed, live, fills, filled / cancelled / rejected), warnings and a rejection's reason on their own lines; "no order status" (dim) before the first order. The session refreshes the orders before replying, so a push that came first (filled at once) is checked again once the reply names the order. Selling a long position closes it, selling with none opens a short; buying likewise closes a short.
"""
import json
import math
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
import threading
import time
from datetime import datetime

from .. import market, orders
from ..orders import TIF_LABEL, TYPE_LABEL
from ..api import ApiError, why
from ..timing import LATE, PACE, Backoff, Trouble, age
from .base import Panel
from .symbols import Box

EXT_TYPES = ("Limit", "Stop Limit", orders.AUTO_MID)  # types tastytrade takes outside regular hours (dry runs)
OPTION_EXT_TYPES = ("Limit", orders.AUTO_MID)  # options: overnight stop / stop limit refused ("ineligible", dry run XSP)
TYPES = [orders.AUTO_MID, "Market", "Limit", "Stop", "Stop Limit"]  # button order; first = default
STOPS = ("Stop", "Stop Limit")  # resting at tastytrade as they are: no condition, no send time
TIF_CHOICES = [("day", "day"), ("gtc", "good till canceled")]
SESSION_CHOICES = [("regular", "regular"), ("extended", "extended"), ("overnight", "overnight")]  # (none open: the box shows empty, not a choice)
TIF_API = orders.SESSION_TIF  # (tif, session) -> API time-in-force
OPTION_MULT = 100  # equity options: shares per contract (only standard 100-share chains are listed)
OPTION_FEE = Decimal("1.12")  # equity options: fees per contract opened (dry run SPY: commission 1.00, clearing 0.10, regulatory 0.02; the commission's 10-contract cap per leg left out: avail errs low)
TIME_FMT = "%m/%d %H:%M:%S"  # the after box's dim time now (ET), as orders.order_time reads it
DRY_WAIT = 0.5  # s after the last form change before the buying power effect's dry runs
DEFAULT_TIF = ("day", None)  # (time, session picked); None: the session now (session_now)
NO_STATUS = "no order status"  # the status section while no order has been placed from here
QUOTE_CHARS = 8  # bid / mid / ask: a price this long at most in a new panel, cut with "…" past it;
QUOTE_MAX = 10   # a wider panel widens the value column 3 chars at a time, each a char more, up to this (the page: stepWidth)
QTY_CHARS = 5  # pos / avail are sized for quantities up to 5 chars ("pos 10000"), longer ones widen them
TICK = 0.1     # s between looks at what changed (the clock, the quote's age, what the threads brought)
TEXT_MAX = 64  # chars of a typed box that are kept
FIELDS = ("price", "stop", "qty", "after", "gte", "lte")  # the boxes the user types in, as the page names them
DEFAULT_COLS, DEFAULT_ROWS = 5, 14  # a new panel's size in grid cells its least height too (the form and 3 status rows)
# The form's height in the page, px (static/panels/trade.css has the same numbers; tests/test_web_trade.py checks them against the page): its 3 button rows (type, bid / mid / ask, pos / avail) and 8 box rows (price, stop, qty, time, sess, after, if, last), in groups, a name's rows (bid / mid / ask with price, pos / avail with qty): ROW_GAP inside a group, GROUP_GAP between groups (9 of them), then buy / sell (two lines), ROW_GAP more above it.
BTN_PX, BOX_PX, ROW_GAP, GROUP_GAP, SIDE_PX = 18, 20, 1, 5, 34  # (button rows a row of text, a box a row of text in its border, buy / sell just its two lines; the groups GROUP_GAP apart, so the form and exactly 3 status rows fill 14 cells, 420 px, every panel's default height: its status section starts level with the portfolio's reminders)
FORM_PX = 3 * BTN_PX + 8 * BOX_PX + 2 * ROW_GAP + 9 * GROUP_GAP + ROW_GAP + SIDE_PX
# The panel's least height (CLAUDE.md, Messages): the form (the main section, not scrollable: never compressed), the rule and 3 status rows, under the title bar (24 px), the body's padding (2 x 4), the top row (a box's height) and its rule (9); rounded to the nearest whole cells (30 px), not up: what that takes comes off the status section.
GRID_PX = (49, 30)  # a grid cell of the page
LEAST_PX = 24 + 2 * 4 + BOX_PX + 9 + FORM_PX + 9 + 3 * 18
LEAST_ROWS = int(LEAST_PX / GRID_PX[1] + 0.5)


def num(v):
    return v if isinstance(v, (int, float)) and not math.isnan(v) else None


def bp_prices(type, price, stop, mid, far=None, side_mid=None):
    """The prices the buying power effect is estimated at: auto mid its mid now rounded toward the fill side, as it goes out (side_mid: buying up, selling down), market the far side now (far: buying the ask, selling the bid: where it fills), limit / stop limit their limit (empty: limit the mid, stop limit the stop, as they would go out), stop its stop. None while a quote it needs hasn't come; ValueError for a price that isn't a number."""
    if type == "Market":
        return None if far is None else [far]
    if type == orders.AUTO_MID:
        return None if side_mid is None else [side_mid]
    text = stop if type == "Stop" else price
    if not str(text).strip():  # an empty price goes out as price_now: limit the mid, stop limit the stop
        if type == "Limit":
            return None if mid is None else [mid]
        if type == "Stop Limit":
            text = stop
    try:
        return [Decimal(str(text).strip())]
    except InvalidOperation:
        raise ValueError(f"{'stop' if type == 'Stop' else 'price'}: not a number") from None


def bp_change(d):
    """A dry run's buying power change, signed: a debit (buying power used) negative."""
    bpe = d["buying-power-effect"]
    v = Decimal(bpe["change-in-buying-power"])
    return -v if bpe.get("change-in-buying-power-effect") == "Debit" else v


def bp_text(vals):
    """The buying power effect as shown: a dollar amount with cents ("-1234.50", "+12.00"); "-" for none."""
    return f"{vals[0].quantize(Decimal('0.01'), ROUND_HALF_UP):+f}" if vals else "-"


class Field:
    """A box the user types in: its text, and its revision. The page sends every change of the text (typed()), and shows the panel's text in a box the user is typing in only when the revision changed: the panel bumps it whenever it sets the text itself (set(): a stepper, a bid / mid / ask click, a type switch emptying it, a reset, a form filled from an orders row), so what comes back of the user's own typing never overwrites what was typed since. changed(): after every change, from either side."""

    def __init__(self, text="", changed=None):
        self.text, self.rev, self.changed = str(text), 0, changed

    def get(self):
        return self.text

    def set(self, text):
        """The panel's own change: the page takes it, also into a box being typed in."""
        self.text = str(text)
        self.rev += 1
        self.changed and self.changed()

    def typed(self, text):
        """The user's change, as the page sent it: the box there already shows it."""
        self.text = str(text)
        self.changed and self.changed()


class Trade(Panel):
    WANT = ("orders", "account")
    CELLS = (DEFAULT_COLS, DEFAULT_ROWS)
    LEAST = (DEFAULT_COLS, LEAST_ROWS)

    def setup(self):
        st = self.state
        self.ready = False          # the form is set up: drawn after everything that happens (dispatch)
        self.net = {"sym": None, "ok_at": 0.0, "err": None}  # Instrument whose quote is kept in self.quote (session pushes)
        self.quote = {}             # {"bidPrice", "askPrice", "bidSize", "askSize"} of net["sym"] (a size None: missing)
        self.quote_old = False      # the quote is over LATE s old: bid / mid / ask dim, not usable (tick)
        self.symbol = None          # order symbol of self.inst
        self.inst = None            # orders.Instrument once resolved
        self.margin = None          # futures / futures options: (buying power one contract uses, at price)
        self.margin_busy = False    # a margin dry run is out (one at a time)
        self.margin_wait = Backoff()  # a failed one isn't tried again before
        self.margin_no = False      # tastytrade refused the margin dry run (a contract that is closing only: nothing can be opened): no margin, no avail, not asked again
        self.pos = None             # (signed shares, average open price) once loaded
        self.bp = None              # buying power for this kind of order (Decimal) once loaded
        self.last_oids = []         # orders placed from here (conditional ones: both), followed on the status line
        self.reset_next = False     # the pending symbol came from a chart's trade button
        self.form_next = st.get("form")  # values to fill in once the symbol shows (portfolio / orders row)
        self.bp_err = Trouble()     # the margin dry run failing (health)
        self.hours_err = Trouble()  # the session hours failing to load (health)
        self.account = None         # the session's last {"op": "account"}: positions, balances
        self.busy = False
        self.bpe = {}               # side -> [buying power changes] of the last dry runs (bp row)
        self.bpe_wait = Backoff()   # dry runs without an answer aren't tried again before
        self.bpe_due = None         # time.time() of the last trade / form change not yet dry run
        self.bpe_gen = 0            # form changes so far: an older dry run's result is dropped
        self.bpe_err = Trouble()    # the dry runs failing (health)
        self.bpe_pos = False        # the position loaded since (tick: estimate again)
        self.bpe_done = None        # (gen, inst, effects, error) from a dry-run thread, for tick
        self.open_gen = 0           # symbols opened so far: a lookup for an older one is dropped
        self.box = Box(self, "box", st.get("symbol"), self.open_symbol)  # every symbol search box's width (not the chart's)
        # order type first: a button per type (abbreviated, as the orders list), the chosen one selected
        self.type = st.get("type") if st.get("type") in TYPES else TYPES[0]
        # price: bid / mid / ask (click to use), then the price box; stop box for stop orders. A value changed: estimate again
        self.price, self.stop = Field(changed=self.bp_stale), Field(changed=self.bp_stale)
        # qty: pos / avail (click to use), then the qty box
        self.qty = Field(str(st.get("quantity") or ""), self.qty_changed)
        self.qty_seen = None  # the quantity an order would go out with, as last estimated (tick)
        tif = next((k for k, v in TIF_API.items() if v == st.get("tif")), DEFAULT_TIF)[0]
        sess = None  # (a session picked isn't restored: the one now applies)
        self.tif, self.session = tif, sess  # session: the user's pick, None: the session now
        self.sess_shown = None  # what the session box shows (show_session)
        self.hours_busy = False
        self.allowed = None  # the sessions the symbol trades in (orders.sessions), None: unknown
        self.tif_set = tif != DEFAULT_TIF[0]  # the time was entered (picked, an orders row): else the default, dim
        # after: the server places the order only from this time (ET) on; empty: now (mid, mkt, lmt)
        self.after_at = Field()
        # condition (optional; mid, mkt, lmt): the server holds the order until another symbol's last price is ≥ / ≤ a value, then places it (conditions.py). Empty if: no condition.
        self.cond = None           # (symbol, instrument-type) of the trigger, once resolved
        self.cond_resolved = None  # (raw, (symbol, type) or None, error) from a resolve thread
        self.cond_box = Box(self, "if", "", self.pick_cond, hint="", size="long", clearable=True)  # (its dim default: the traded symbol, show_symbol)
        self.cleared = {}  # box -> the value a type switch emptied (set_type brings it back)
        self.cond_gen = 0  # if symbols picked so far: a lookup for an older pick is dropped
        # last: the trigger's last price ≥ / ≤ a value, a box each (fixed ≥ / ≤ inside). One filled: a conditional order; both: two
        self.gte_price, self.lte_price = Field(changed=self.bp_stale), Field(changed=self.bp_stale)
        self.rows_on = {}
        # the order status section: the last order's messages, as the controller's problem board
        self.msgs = []          # [(time, text, tag)] of the last order placed from here
        self.order_keys = {}    # order id -> its last shown (status, filled, error)
        self.orders_seen = []   # the last orders push (the reply to a place can come after it)
        self.resolved = None    # (symbol, error) from a resolve thread, picked up in tick()
        self.title(st.get("symbol") or "trade")
        self.put("conf", {"types": [[t, orders.TYPE_CODE[t]] for t in TYPES], "tifs": TIF_CHOICES,
                          "sessions": SESSION_CHOICES, "cmp": orders.CMP, "quote_chars": QUOTE_CHARS,
                          "quote_max": QUOTE_MAX, "qty_chars": QTY_CHARS, "form_px": FORM_PX,
                          "cell_px": GRID_PX[0]})
        self.show_msgs()
        self.set_type(self.type)
        self.ready = True
        self.open_symbol(st.get("symbol") or "SPY")
        self.load_hours()
        self.after(TICK, self.tick)
        self.draw()

    def dispatch(self, m):
        """Everything that happens (an event of the page, a message of the session) is drawn at once."""
        super().dispatch(m)
        if not self.closed and getattr(self, "ready", False):
            self.draw()

    def field(self, name):
        return {"price": self.price, "stop": self.stop, "qty": self.qty, "after": self.after_at,
                "gte": self.gte_price, "lte": self.lte_price}[name]

    def qty_changed(self):
        self.bp_stale()
        self.link.report(quantity=self.qty.get())

    # ---- quote ----
    def watch(self, sym):
        self.net["sym"] = sym
        self.net["ok_at"], self.net["err"] = time.time(), None  # a new symbol's first quote is due
        self.quote.clear()
        self.link.send({"op": "quote", "symbol": sym.symbol})  # the session pushes it (push_quotes)

    def on_quote(self, m):
        """A quote the session pushed ({"op": "quote", "symbol", "bid", "ask", "bid_size", "ask_size"} or "error")."""
        net = self.net
        if not net["sym"] or m.get("symbol") != net["sym"].symbol:
            return  # (an older symbol's, sent before the switch)
        if m.get("error"):
            net["err"] = m["error"]  # keep the last quote (health shows it)
            return
        self.quote.update(bidPrice=float(m["bid"]), askPrice=float(m["ask"]), bidSize=m.get("bid_size"),
                          askSize=m.get("ask_size"))
        net["ok_at"], net["err"] = time.time(), None

    # ---- symbol ----
    def open_symbol(self, raw):
        self.open_gen = gen = self.open_gen + 1

        def work():
            try:
                inst = self.until_answered(lambda: orders.instrument(raw), lambda: gen == self.open_gen,
                                           "symbol", f"opening {raw}")
                if inst is None:  # (another one picked meanwhile)
                    return
                inst.sessions = orders.sessions(inst)  # (looked up here, off the panel's thread)
                try:
                    orders.load_hours()  # (the stock session times: the session now)
                except (ApiError, OSError, KeyError):  # (load_hours goes on asking)
                    pass
                if gen == self.open_gen:
                    self.resolved = (inst, None)
            except (LookupError, ApiError, KeyError) as e:
                if gen == self.open_gen:
                    self.resolved = (None, why(e) if isinstance(e, ApiError) else str(e))  # (the box names the symbol)
        threading.Thread(target=work, daemon=True).start()

    def reset_inputs(self, keep_type=False):
        """A new symbol starts from the defaults: qty empty (qty_now), auto mid, day, the session now (a size or type chosen for the last symbol may be wrong for this one). keep_type: the reset button, which empties the form and leaves the type the user's."""
        self.qty.set("")
        self.tif, self.session = DEFAULT_TIF
        self.tif_set = False
        self.show_session()
        self.clear_cond()  # (a condition set for the last symbol never carries over)
        self.after_at.set("")  # (nor does a send time)
        self.set_type(self.type if keep_type else TYPES[0])
        self.cleared = {}  # (the last form's values never come back)
        self.link.report(quantity="", tif=self.api_tif(), session=self.session)

    def reset_form(self, keep_type=False):
        """Every box cleared (reset_inputs: qty empty, day, the session now), price and stop empty (their hints show the live mid / last), and the type mid, unless keep_type (the reset button: the type stays). The side stays the user's."""
        self.reset_inputs(keep_type)
        self.price.set(""), self.stop.set("")
        self.show_rows()

    def apply_form(self, f):
        """Fill the form from f (a portfolio row: quantity; an orders row: the order's quantity, type, time in force, price, stop), after the symbol's reset. The side stays the user's."""
        self.cleared = {}  # (nothing of the form before comes back)
        if f.get("quantity") is not None:
            self.qty.set(f"{Decimal(str(f['quantity'])).normalize():f}")
        if f.get("type") in TYPES:
            self.set_type(f["type"])
        tif = next((k for k, v in TIF_API.items() if v == f.get("tif")), None)  # IOC etc: default kept
        if tif:
            self.tif, self.session = tif  # (the order's session, as picked)
            self.tif_set = True
            self.set_tif()
        if "session_pick" in f:  # (a conditional order's: the session picked, None: the one open when it triggers)
            self.session = f["session_pick"] if f["session_pick"] not in self.sessions_off() else None
            self.set_tif()
        if f.get("price") and self.type in ("Limit", "Stop Limit"):
            self.price.set(str(f["price"]))
        if f.get("stop") and self.type in STOPS:
            self.stop.set(str(f["stop"]))
        c = f.get("condition")  # (a conditional order's, or of one tastytrade holds)
        if c and c.get("action", "route") == "route" and self.type not in STOPS:
            self.cond = (c["symbol"], c.get("instrument-type"))
            self.cond_box.show(orders.short_symbol(c["symbol"]))
            (self.gte_price if c["comparator"] == "gte" else self.lte_price).set(str(c["threshold"]))
        a = f.get("after")  # a send time still ahead
        if a and self.after_on() and datetime.fromisoformat(str(a).replace("Z", "+00:00")).timestamp() > time.time():
            self.after_at.set(orders.time_text(a))
        self.cleared = {}  # (the order's own values only)
        self.show_rows()

    # ---- condition ----
    def pick_cond(self, raw):
        """A trigger symbol picked in the if box ("": no condition: its ≥ / ≤ prices go too)."""
        self.cond_gen += 1
        gen = self.cond_gen
        if not raw:
            self.clear_cond()
            self.show_rows()
            return

        def work():
            try:
                got = (raw, self.until_answered(lambda: orders.trigger(raw), lambda: gen == self.cond_gen,
                                                "condition", f"opening {raw}"), None)
            except (LookupError, ApiError, KeyError) as e:
                got = (raw, None, why(e) if isinstance(e, ApiError) else str(e))
            if gen == self.cond_gen and (got[1] or got[2]):  # (not cleared or replaced meanwhile)
                self.cond_resolved = got
        threading.Thread(target=work, daemon=True).start()

    def cond_default(self):
        """The if box's default, shown dim in it: the traded symbol, an option's underlying."""
        inst = self.inst
        return None if inst is None else (getattr(inst, "underlying", None) if inst.option else None) or inst.symbol

    def cond_symbol(self):
        """The symbol a condition is on: the one picked in the if box, else its default."""
        return self.cond[0] if self.cond else self.cond_default()

    def cond_prices(self):
        """The filled ≥ / ≤ boxes: {"gte": "700", "lte": "600"} (none under stp / stl). One filled makes the order conditional."""
        if self.type in STOPS or not self.cond_symbol():
            return {}
        return {k: v for k, v in (("gte", self.gte_price.get().strip()), ("lte", self.lte_price.get().strip())) if v}

    def held(self):
        """Whether the form makes a held order (the server keeps it until its send time has come and its condition is met), under mid, mkt or lmt: a ≥ or ≤ price filled, a send time typed; or an if symbol picked, which then needs a price (place() sends it to be refused, rather than at once: a forgotten price mustn't turn a stop into an order now)."""
        if self.type in STOPS:
            return False
        return bool(self.cond_prices()) or self.cond is not None or bool(self.after_at.get().strip())

    def after_on(self):
        """Whether the order can have a send time: mid, mkt and lmt (the server sends them; stp and stl rest at tastytrade as they are)."""
        return self.type not in STOPS

    def fit_after(self):
        """The after box while the order can't have a send time (stp, stl): emptied (nothing grayed holds a value), and back when it can again."""
        on, text = self.after_on(), self.after_at.get()
        if not on and text:
            if text.strip():
                self.cleared["after"] = text
            self.after_at.set("")
        elif on and not text.strip() and "after" in self.cleared:
            self.after_at.set(self.cleared.pop("after"))

    def clear_cond(self):
        self.cond_gen += 1  # (a lookup still running is dropped)
        self.cond, self.cond_resolved = None, None
        self.cond_box.show("")
        self.gte_price.set("")
        self.lte_price.set("")

    def show_symbol(self, inst):
        switching = self.inst is not None  # the first symbol keeps its saved state
        self.inst, self.symbol, self.pos, self.margin = inst, inst.symbol, None, None
        self.margin_no, self.margin_wait = False, Backoff()
        self.bp_err.set(None)  # (the last symbol's margin problem isn't this one's: /MBTF7's stayed on the board under GOOGL)
        self.bpe = {}  # (the last symbol's effect isn't this one's)
        self.allowed = getattr(inst, "sessions", None)
        if self.session and self.allowed and self.session not in self.allowed:
            self.session = None  # (a choice this symbol can't use: the session now)
        if switching:
            self.reset_inputs()
        self.title(getattr(inst, "words", None) or inst.display)  # just the symbol (an option or a futures contract in words)
        self.box.show(inst.display)
        self.cond_box.conf["hint"] = orders.short_symbol(self.cond_default())  # (dim: the condition's symbol unless another is picked)
        self.cond_box.send()
        self.price.set(""), self.stop.set("")  # a price typed for the last symbol is wrong here
        self.cleared = {}
        self.watch(inst)
        self.load_account()
        self.show_rows()
        self.load_hours(again=False)
        self.link.report(symbol=inst.link)  # the group follows (charts, options)

    def on_account(self, m):
        """The session's positions and balances (None: not loaded yet)."""
        self.account = m
        self.load_account()

    def load_account(self):
        """The symbol's position and the buying power, from what the session last sent."""
        m, inst = self.account, self.inst
        if inst is None or not m:
            return
        if m["positions"] is not None and (p := orders.held(m["positions"], inst)) != self.pos:
            self.pos = p
            self.bpe_pos = True  # opening vs closing may differ now: estimate again (tick)
        if m["balances"] is not None:
            self.bp = orders.buying_power(inst, m["balances"])

    def load_hours(self, again=True):
        """Keep the session hours the session now is told by current (the main session asks tastytrade only once they are old); again: every PACE s."""
        inst = self.inst
        if again:
            self.after(PACE, self.load_hours)
        if self.hours_busy:
            return
        self.hours_busy = True

        def work():
            try:
                if inst is not None:  # (options: today's session times)
                    allowed = orders.sessions(inst)
                    if allowed and inst is self.inst:
                        self.allowed = allowed
                orders.load_hours()
                self.hours_err.set(None)
            except (ApiError, OSError, KeyError, InvalidOperation, ValueError) as e:
                self.hours_err.set(why(e))
            finally:
                self.hours_busy = False
        threading.Thread(target=work, daemon=True).start()

    def load_margin(self):
        """Futures and futures options: the buying power one contract uses, from a dry run of one at the mid (tastytrade's margin, not derivable from the price: a long /MES option used 22.71 for a 17.50 premium), once per symbol, as soon as the first quote is in (tick). Equity options need none: premium x 100 and fees (available)."""
        inst = self.inst
        if (inst is None or inst.type not in ("Future", "Future Option") or self.margin is not None
                or self.margin_busy or self.margin_no or self.margin_wait.left()
                or not (mid := self.quote_price("mid"))):
            return
        self.margin_busy = True

        def work():
            try:
                p = inst.to_tick(mid)
                m = (orders.margin(inst, "buy", p), p)
                if inst is self.inst:
                    self.margin_wait.ok()
                    self.bp_err.set(None)
            except (ApiError, OSError, KeyError, InvalidOperation, ValueError) as e:
                m = None
                if inst is not self.inst:  # (another symbol since: not its problem)
                    pass
                elif isinstance(e, ApiError) and e.definite:  # tastytrade's "no" (closing only): an answer, not a problem; not asked again
                    self.margin_no = True
                    self.bp_err.set(None)
                else:
                    self.bp_err.set(why(e))
                    self.margin_wait.failed(e)  # (tried again then)
            if inst is self.inst and m is not None:
                self.margin = m
            self.margin_busy = False
        threading.Thread(target=work, daemon=True).start()

    # ---- inputs ----
    def quote_price(self, k):
        b, a = num(self.quote.get("bidPrice")), num(self.quote.get("askPrice"))
        if k == "mid":  # the plain mid, exact (between ticks when the spread is an odd number of ticks): shown as is; an order rounds it toward its fill side when it goes out (side_price)
            return (Decimal(str(b)) + Decimal(str(a))) / 2 if b and a else None
        return b if k == "bid" else a

    def instr(self):
        return self.inst or orders.Instrument("Equity", "")

    def tick_size(self, p):
        return self.instr().tick_at(p)

    def exact_text(self, v):
        """A price in full: the tick's decimals at least, more when it lies between ticks (an exact mid: 11.705)."""
        d = Decimal(str(v))
        return f"{d:.{max(self.instr().decimals(d), -d.normalize().as_tuple().exponent)}f}"

    def side_price(self, v, side):
        """A limit price as it goes out: on the tick, rounded toward the fill side when it lies between ticks (buying up, selling down: an exact mid, as auto mid's)."""
        d = Decimal(str(v))
        return self.instr().mid(d, d, side)

    def to_tick(self, v):
        """A quote price as a valid order price (nearest tick, halves up)."""
        return self.instr().to_tick(v)

    def use_price(self, k):
        """bid / mid / ask clicked: the price box takes it (limit, stop limit); never the stop, which is the user's own (a stop order: nothing); auto mid and market have no price: they become limit orders (the one type switch the form makes)."""
        v = self.quote_price(k)
        if v is None or self.type == "Stop":
            return
        if self.type in (orders.AUTO_MID, "Market"):
            self.set_type("Limit")
        self.price.set(self.exact_text(v))  # the mid exact, as shown: rounded toward the fill side when sent

    def step_price(self, var, d):
        """- + on the price or stop box: a tick down / up from its value; empty, from the value it shows dim (the price: the mid now), so its first click already moves it; a price between ticks (an exact mid) steps to the tick on that side; an empty stop (nothing shown) takes the mid on the nearest tick."""
        try:
            p = Decimal(var.get())
        except InvalidOperation:
            dim = self.price_now() if var is self.price else ""
            if dim:
                p = Decimal(dim)
            else:  # nothing shown dim (a stop, a conditional order's price, an old quote): the mid itself
                m = self.quote_price("mid")
                if m is None or self.quote_old:
                    return
                p, d = self.to_tick(m), 0
        if d and self.to_tick(p) != p:  # between ticks: to the tick on that side
            var.set(f"{max(self.tick_size(p), self.side_price(p, 'buy' if d > 0 else 'sell')):f}")
            return
        var.set(f"{max(self.tick_size(p), p + d * self.tick_size(p)):f}")

    def price_now(self):
        """The limit price the order goes out at (what an empty price box shows dim): the box, or empty: limit the mid now, exact (rounded toward the fill side when sent: side_price), while the quote is under LATE s old, and none with a condition (it goes out later: the mid now isn't its price); stop limit the stop (a limit at the stop: the mid now would be on the wrong side of the market once it triggers). "": refused, "price: none entered"."""
        v = self.price.get().strip()
        if v:
            return v
        if self.type == "Stop Limit":
            return self.stop.get().strip()
        if self.type != "Limit" or self.held():
            return ""
        m = self.quote_price("mid")
        fresh = age(self.net["ok_at"]) <= LATE
        return "" if m is None or not fresh or self.quote_old else self.exact_text(m)

    def qty_now(self):
        """The quantity the order goes out with (what an empty qty box shows dim): the box, or empty: the position while long (pos > 0), else avail; "" (refused, "quantity: none entered") while the position isn't loaded yet (it could be either) or avail is unknown or 0."""
        v = self.qty.get().strip()
        if v:
            return v
        if self.pos is None:
            return ""
        if self.pos[0] > 0:
            return f"{self.pos[0].normalize():f}"
        n = self.available()
        return str(n) if n else ""

    def step_qty(self, d):
        try:
            q = int(Decimal(self.qty_now() or 0))  # (empty: from its dim value)
        except (InvalidOperation, ValueError):
            q = 0
        self.qty.set(str(max(1, q + d)))

    def set_type(self, t):
        """A type picked (by the user, or the form's own switch): taken as meant, so the boxes the new type doesn't use are emptied (a market order keeps no price, stp and stl no condition): nothing grayed out holds a value. What it empties is kept (cleared) and comes back when a later type uses that box again, into an empty box, so a misclick undoes; forgotten with the form (a new symbol, reset, an orders row)."""
        self.type = t
        stop = t in STOPS
        boxes = {"price": (self.price, t not in ("Limit", "Stop Limit")),
                 "stop": (self.stop, not stop),
                 "gte": (self.gte_price, stop), "lte": (self.lte_price, stop)}
        if stop and self.cond:
            self.cleared["cond"] = self.cond
        for k, (var, off) in boxes.items():
            if off and var.get().strip():
                self.cleared[k] = var.get()
        if stop:
            self.clear_cond()
        if self.session and self.session in self.sessions_off():  # (a session picked that this type can't use)
            self.cleared["session"] = self.session
            self.session = None
        elif self.session is None and self.cleared.get("session") not in (None, *self.sessions_off()):
            self.session = self.cleared.pop("session")
        self.show_session()
        for k, (var, off) in boxes.items():
            if off:
                if var.get():  # (a box already empty isn't written to: nothing for the page to take)
                    var.set("")
            elif k in self.cleared and not var.get().strip():
                var.set(self.cleared.pop(k))
        if not stop and "cond" in self.cleared and self.cond is None:
            self.cond = self.cleared.pop("cond")
            self.cond_box.show(orders.short_symbol(self.cond[0]))
            for k in ("gte", "lte"):
                if k in self.cleared:
                    (self.gte_price if k == "gte" else self.lte_price).set(self.cleared.pop(k))
        self.bp_stale()
        self.show_rows()
        self.link.report(type=t, tif=self.api_tif(), session=self.session)  # (the session now depends on the type)

    def ext_types(self):
        """The order types tastytrade takes outside regular hours for this symbol."""
        return OPTION_EXT_TYPES if self.instr().type == "Equity Option" else EXT_TYPES

    def fut(self):
        """Futures and futures options: no session (day / good till canceled; CME trades nearly around the clock)."""
        return self.instr().type not in ("Equity", "Equity Option")

    def regular_only(self):
        """A stock / option order tastytrade takes in regular hours only: market, stop (options stop limit too). Only regular can be picked; the box stays available (the order uses a session)."""
        return not self.fut() and self.type not in self.ext_types()

    def sessions_off(self):
        """Sessions that can't be picked now: those the symbol doesn't trade in, and for the regular-only orders every one but regular (tastytrade refuses them)."""
        off = [] if self.allowed is None else [s for s in orders.SESSIONS if s not in self.allowed]
        if self.regular_only():
            off += [s for s in orders.SESSIONS if s != "regular" and s not in off]
        return off

    def send_at(self):
        """When the order goes out (epoch s): the after time typed, when it is a valid time ahead (where the order can have one: after_on); else None, now. The session is the one open then."""
        if not self.after_on():
            return None
        try:
            t = orders.order_time(self.after_at.get())
        except ValueError:
            return None
        return t.timestamp() if t else None

    def show_rows(self):
        """Every row stays; the ones the order doesn't use are grayed out (name, box, - +) and ignored by place(): price / stop by type; after unless mkt or lmt without a condition; if and last under stp and stl (last also while there is no if symbol); session for stocks and equity options only (futures trade nearly around the clock; their orders are day or good till canceled). (rows_on: the page grays them.)"""
        t, fut = self.type, self.fut()  # futures: no session
        self.fit_after()
        self.show_session()
        stop = t in STOPS  # (resting at tastytrade as they are)
        self.rows_on = {"type": True, "after": self.after_on(), "price": t in ("Limit", "Stop Limit"),
                        "stop": stop, "session": not fut, "if": not stop,
                        "last": not stop}

    def hints(self):
        """Dim text in an empty box: the value the order would go out with as it is, nothing where there is none (a grayed box: none). Price: the mid now (price_now; none while the quote is old, or with a condition); after: the time now (ET), as an empty after sends it now; qty: qty_now."""
        return {"price": self.price_now() if self.type in ("Limit", "Stop Limit") else "",
                "after": datetime.now(market.NY).strftime(TIME_FMT) if self.after_on() else "",
                "qty": "" if self.qty.get().strip() else self.qty_now()}

    def cells(self):
        """Text of the bid / mid / ask / pos / avail cells: bid and ask their price on the tick, the mid exact, pos / avail with their name. In full: the page cuts them to their buttons."""
        vals = {k: "-" if (v := self.quote_price(k)) is None else self.exact_text(v) if k == "mid"
                else f"{self.to_tick(v):.{self.instr().decimals(v)}f}" for k in ("bid", "mid", "ask")}
        n = self.available()
        vals["pos"] = "pos " + ("-" if self.pos is None else f"{self.pos[0].normalize():f}")
        vals["avail"] = "avail " + ("-" if n is None else str(n))
        return vals

    def draw(self):
        """The form as it is now, for the page: the rows the order uses (the others grayed out), the boxes' texts with their revisions and dim values, the cells, the buy / sell effects."""
        self.show_rows()
        on, hints = self.rows_on, self.hints()
        row = {"price": "price", "stop": "stop", "qty": None, "after": "after", "gte": "last", "lte": "last"}
        old = self.bpe_due is not None
        bp = {side: bp_text(self.bpe.get(side)) for side in ("buy", "sell")}
        self.put("form", {
            "type": self.type,
            "rows": on, "cells": self.cells(), "old": bool(self.quote_old),
            "f": {k: {"text": self.field(k).get(), "rev": self.field(k).rev, "hint": hints.get(k, ""),
                      "on": row[k] is None or on[row[k]]} for k in FIELDS},
            "tif": {"value": self.tif, "demo": not self.tif_set},
            "sess": {"value": self.sess_shown or "", "demo": self.sess_shown != self.session, "off": self.sessions_off()},
            # each side's effect under its button's name, dim while it is old (a change not yet dry run) or missing
            "bp": {side: {"text": t, "dim": old or t == "-"} for side, t in bp.items()},
            "busy": bool(self.busy or not self.symbol)})

    def use_qty(self, n):
        if n:
            self.qty.set(f"{n.normalize():f}" if isinstance(n, Decimal) else str(n))

    def pick_tif(self, v):
        """The time picked in its box: entered, no longer the dim default."""
        self.tif_set = True
        self.set_tif(tif=v)

    def set_tif(self, tif=None, session=False):
        """tif / session picked (session: a value, None: the session now; False: unchanged)."""
        self.tif = tif or self.tif
        if session is not False:
            self.session = session
        self.show_session()
        self.bp_stale()
        self.link.report(tif=self.api_tif(), session=self.session)
        self.show_rows()

    def session_now(self):
        """The session the order goes in: the one picked, or else the session open now (orders.session_at, tastytrade's times) when the symbol trades in it and the order type can use it (outside regular hours tastytrade takes only limit and stop limit, options only limit); "" (none: refused, "session: none") when it can't, or the times aren't loaded."""
        if self.fut():  # (no session: the row grayed, empty)
            return ""
        if self.session is not None and self.session not in self.sessions_off():
            return self.session
        cur = orders.session_at(self.instr(), self.allowed, self.send_at()) if self.inst else None
        return cur if cur and cur not in self.sessions_off() else ""

    def show_session(self):
        """The session box: the session the order goes in, dim while it is the session now (not picked); follows the clock (tick)."""
        v = self.session_now()
        if v != self.sess_shown:
            self.sess_shown = v
            self.link.report(tif=self.api_tif())

    def api_tif(self):
        """The order's API time in force; None for a stock / option without a session."""
        if self.instr().type not in ("Equity", "Equity Option"):  # futures, futures options
            return "GTC" if self.tif == "gtc" else "Day"
        s = self.session_now()
        return TIF_API[(self.tif, s)] if s else None

    def available(self):
        """Whole shares the buying power pays for at the order's price (futures: contracts its margin allows; options: contracts at one contract's cost scaled to the order's price), or None."""
        kind = self.instr().type
        if kind == "Future":
            return None if self.bp is None or not self.margin else max(0, int(self.bp / self.margin[0]))
        k = self.type
        src = self.stop.get() if k == "Stop" else self.price_now() if k in ("Limit", "Stop Limit") else None
        live = None if self.quote_old else self.quote_price("mid" if self.type == orders.AUTO_MID else "ask")
        try:
            p = Decimal(src) if src is not None else Decimal(str(live))
        except (InvalidOperation, ValueError):
            return None
        if self.bp is None or p <= 0:
            return None
        if kind == "Equity Option":  # premium and fees per contract
            return max(0, int(self.bp / (p * OPTION_MULT + OPTION_FEE)))
        if kind != "Equity":  # futures options: one contract's dry run, scaled to this price
            if not self.margin or self.margin[0] <= 0 or self.margin[1] <= 0:
                return None
            return max(0, int(self.bp / (self.margin[0] * p / self.margin[1])))
        return max(0, int(self.bp / p))

    # ---- buying power effect ----
    def bp_stale(self):
        """A trade came in or a form value changed: the shown effect is old (dim) until the dry runs for the form as it is now (bp_run, DRY_WAIT after the last change)."""
        self.bpe_gen += 1
        self.bpe_due = time.time()

    def bp_run(self):
        """Dry run buying and selling the form's order (tick: once DRY_WAIT has passed since the last change), at the prices bp_prices names. Prices moving afterwards don't rerun it: only a new trade or a form change does. Waits for the symbol, and the quote auto mid / market need."""
        if self.bpe_due is None or age(self.bpe_due) < DRY_WAIT or self.inst is None or self.bpe_wait.left():
            return
        inst, gen = self.inst, self.bpe_gen
        try:
            q = self.qty_seen = self.qty_now()
            dec = lambda v: None if v is None else Decimal(str(v))
            m = dec(self.quote_price("mid"))
            b, a = self.quote_price("bid"), self.quote_price("ask")
            side_mid = lambda side: self.instr().mid(b, a, side) if b and a else None  # (auto mid's price)
            prices = {side: bp_prices(self.type, self.price.get(), self.stop.get(), m, dec(self.quote_price(far)),
                                      side_mid(side))
                      for side, far in (("buy", "ask"), ("sell", "bid"))}
        except ValueError:
            prices = {"buy": [], "sell": []}
        if None in prices.values():
            return  # the quote isn't in yet
        self.bpe_due = None
        held = self.pos[0] if self.pos else 0
        make = lambda side, p: orders.build(inst, side, q, "Limit", "Day", self.side_price(p, side), held=held)
        dry = orders.preview

        def work():
            out, err, again = {}, None, False
            for side in ("buy", "sell"):
                vals = []
                for p in prices[side]:
                    try:
                        body = make(side, p)
                    except (ValueError, InvalidOperation):
                        vals = []  # the form's own problem (qty, more than held): no estimate
                        break
                    try:
                        d = dry(body)
                    except ApiError as e:  # rejected dry runs still carry the effect
                        try:
                            d = json.loads(e.body)["data"]
                            d["buying-power-effect"]
                        except (ValueError, KeyError, TypeError):
                            if not e.definite:  # no answer: a problem, asked again
                                err, again = why(e), True
                                self.bpe_wait.failed(e)
                            vals = []  # (tastytrade's "no" without an effect, a contract that is closing only: an answer, not a problem: no estimate, "-")
                            break
                    except OSError as e:
                        err, again = why(e), True
                        self.bpe_wait.failed(e)
                        vals = []
                        break
                    try:
                        vals.append(bp_change(d))
                    except (KeyError, InvalidOperation, TypeError):
                        vals = []
                        break
                out[side] = vals
            if err is None:
                self.bpe_wait.ok()
            self.bpe_done = (gen, inst, out, err, again)  # shown by tick (the panel's state only on its own thread)
        threading.Thread(target=work, daemon=True).start()

    # ---- orders ----
    def place(self, side):
        if self.busy or not self.symbol:
            return
        kind, conds, held = self.type, self.cond_prices(), self.held()
        if not held:  # (a held order goes out when its time has come and its condition is met, in the session open then)
            if self.regular_only() and orders.session_at(self.instr(), self.allowed, self.send_at()) != "regular":
                # (tastytrade would hold it for the open and fill it there, wherever that is)
                when = "at the after time" if self.send_at() else "now"
                self.say(f"refused: regular session closed {when} ({orders.TYPE_CODE.get(self.type, self.type)}: regular hours only; lmt works)", "dn")
                return
            if self.api_tif() is None:
                self.say("refused: session: none (the symbol doesn't trade now for this order: pick one)", "dn")
                return
        qty = self.qty_now()  # (empty: the dim value, pos or avail as shown)
        req = {"op": "order", "symbol": self.symbol, "side": side, "quantity": qty, "type": kind,
               "tif": ("GTC" if self.tif == "gtc" else "Day") if held else self.api_tif()}
        shown = None  # a limit price between ticks as shown / typed (an exact mid), sent on the tick
        if kind in ("Limit", "Stop Limit"):
            req["price"] = self.price_now()  # (empty: the mid now, shown dim; a conditional order: none, refused)
            try:
                p = Decimal(req["price"])
            except InvalidOperation:
                p = None
            if p is not None and p > 0 and self.to_tick(p) != p:  # toward the fill side
                shown, req["price"] = req["price"], f"{self.side_price(p, side):f}"
        if kind in STOPS:
            req["stop"] = self.stop.get()
        cond = ""
        if held:
            if self.session and not self.fut():
                req["session"] = self.session  # (picked; none: the one open when it goes out)
            if self.after_at.get().strip():
                req["after"] = self.after_at.get().strip()
                cond += f" after {req['after']}"
            if conds or self.cond:
                req["if_symbol"] = sym = self.cond_symbol()
                for c in conds:
                    req[f"if_{c}"] = conds[c]
                if not conds:
                    req.update(if_cmp="gte", if_price="")  # (refused: no price)
                cond += " " + " / ".join(orders.condition_text({"symbol": sym, "comparator": c, "threshold": v})
                                         for c, v in conds.items())
        self.busy = True
        self.last_oids, self.order_keys, self.msgs = [], {}, []  # the messages: this order's from now on
        src = "" if self.qty.get().strip() or not qty else " (pos)" if self.pos and self.pos[0] > 0 else " (avail)"
        self.say(f"placing {side} {qty or 'none'}{src} {orders.short_symbol(self.symbol)} {self.prices_text(kind, req, shown)}{cond.rstrip()}", "dim")
        self.link.request(req, self.placed)

    def prices_text(self, kind, req, shown=None):
        """The order's type and the prices it goes out with, for the placing line; one the box didn't hold (the dim value) says where it came from: "limit 4.05 (mid)", "stop limit 3.90 / 3.90 (limit = stop)"; one between ticks (shown: an exact mid) sent on the tick toward the fill side says so: "limit 11.71 (mid 11.705)", "limit 11.71 (11.705 to the tick)"."""
        p, stop = req.get("price") or "none", req.get("stop") or "none"
        implied = not self.price.get().strip() and req.get("price")
        if kind == "Limit":
            if shown:
                return f"limit {p} ({'mid ' if implied else ''}{shown}{'' if implied else ' to the tick'})"
            return f"limit {p}" + (" (mid)" if implied else "")
        if kind == "Stop Limit" and shown:
            return f"stop limit {stop} / {p} ({shown} to the tick)"
        if kind == "Stop Limit":
            return f"stop limit {stop} / {p}" + (" (limit = stop)" if implied else "")
        if kind == "Stop":
            return f"stop market {stop}"
        if kind == orders.AUTO_MID:
            return "auto mid"
        return TYPE_LABEL[kind]

    def placed(self, r):
        self.busy = False
        if not r.get("ok"):
            # refused: no order to follow. (Following the last one, its next feed update, e.g. "cancelled", replaced this reason.)
            self.last_oids = []
            self.say(f"refused: {r.get('error', 'failed')}", "dn")
            return
        if "conditional" in r:  # held by the server: followed as rows of the orders pushes, then the order each places
            self.last_oids = [o["order_id"] for o in r["conditional"]]
            for o in r["conditional"]:
                self.show_order(o)
        elif "auto" in r:  # auto mid: followed through the orders pushes
            self.last_oids = [r["auto"]["order_id"]]
            self.show_order(r["auto"])
        else:
            self.last_oids = [r["order"]["id"]]
            self.show_order(orders.summary(r["order"]), [w.get("message") for w in r.get("warnings", [])])
        # the session refreshes the orders before it replies: their push (e.g. filled at once) may have come first, and the feed only pushes changes, so look there too
        self.on_orders(self.orders_seen)

    def show_order(self, o, warnings=()):
        """A message per change of the followed order: the first names the order, the next ones its new status (routed, live, filled 1 @ 11.95, cancelled, rejected, ...), each with the time it was seen; warnings and the reason of a rejection as messages of their own."""
        key = (o["status"], o["filled"], o.get("error"))
        old = self.order_keys.get(o["order_id"])
        if key == old:
            return
        first, self.order_keys[o["order_id"]] = old is None, key
        st = "waiting" if str(o["order_id"]).startswith("if-") and o["status"] == "Contingent" else o["status"].lower()
        if o["fill_price"] and o["filled"] not in ("0", ""):
            part = o["status"] != "Filled" and o["filled"] != str(o["quantity"])
            st += f" {o['filled']}{'/' + str(o['quantity']) if part else ''} @ {o['fill_price']}"
        if first:
            what = f"{o['action'].lower()} {o['quantity']} {o['symbol']} {TYPE_LABEL[o['type']]}"
            what += "".join(f" {v}" for v in (o["stop"], o["price"]) if v)
            what += f" {TIF_LABEL[o['tif']]}" + (f" after {orders.time_text(o['after'])}" if o.get("after") else "")
            what += f" {orders.condition_text(o['condition'])}" if o.get("condition") else ""
            st = f"{what}: {st}"
        tag = "dn" if o["status"] == "Rejected" else "hi" if o["status"] == "Filled" else "fg"
        self.say(st, tag)
        for w in warnings:
            if w:
                self.say(w, "fg")
        if o.get("error"):
            self.say(o["error"], "dn")

    def say(self, text, tag):
        """Add a message (now) to the status section."""
        self.msgs.append((round(time.time(), 3), text, tag))
        self.show_msgs()

    def show_msgs(self):
        """The status section: a line per message, its time as epoch seconds (the page writes HH:MM:SS in its own time zone); the placeholder while there is none."""
        self.put("msgs", {"lines": [{"t": t, "text": text, "fg": tag} for t, text, tag in self.msgs], "empty": NO_STATUS})

    def on_orders(self, items):
        self.orders_seen = items
        for o in items:
            if o["order_id"] in self.last_oids or (o.get("origin") and o["origin"] in self.last_oids):  # (also the order a conditional one placed)
                self.show_order(o)

    # ---- the page's events ----
    def ev_type(self, m):
        """A type button."""
        if m.get("t") in TYPES:
            self.set_type(m["t"])

    def ev_use(self, m):
        """bid / mid / ask clicked (off while the quote is old), pos / avail clicked."""
        k = m.get("k")
        if k in ("bid", "mid", "ask"):
            if not self.quote_old:
                self.use_price(k)
        elif k == "pos":
            self.use_qty(self.pos and abs(self.pos[0]))
        elif k == "avail":
            self.use_qty(self.available())

    def ev_step(self, m):
        """- + of the price, stop or qty box (a grayed box's are off)."""
        f, d = m.get("f"), 1 if m.get("d", 0) > 0 else -1
        if f == "qty":
            self.step_qty(d)
        elif f in ("price", "stop") and self.rows_on.get(f):
            self.step_price(self.field(f), d)

    def ev_input(self, m):
        """A box's text as the user changed it (typed, pasted, cut). A grayed box takes none."""
        f = m.get("f")
        if f not in FIELDS or not isinstance(m.get("text"), str):
            return
        row = {"gte": "last", "lte": "last"}.get(f, f)
        if f == "qty" or self.rows_on.get(row):
            self.field(f).typed(m["text"][:TEXT_MAX])

    def ev_tif(self, m):
        if m.get("v") in dict(TIF_CHOICES):
            self.pick_tif(m["v"])

    def ev_sess(self, m):
        """A session picked in its box: one the symbol and the order type can use."""
        v = m.get("v")
        if v in orders.SESSIONS and v not in self.sessions_off() and self.rows_on.get("session"):
            self.set_tif(session=v)

    def ev_reset(self, m):
        self.reset_form(keep_type=True)

    def ev_place(self, m):
        """buy / sell clicked: placed at once. Not from a page that was behind when it was clicked (what it showed, the prices and the form, may have been old)."""
        side = m.get("side")
        if side not in ("buy", "sell") or self.busy or not self.symbol:
            return
        if m.get("late"):
            return self.flash(f"{side}: not sent, this page was behind; try again", at="side")
        self.place(side)

    # ---- session ----
    def on_session(self, m):
        op = m.get("op")
        if op == "orders":
            self.on_orders(m["orders"])
        elif op == "account":
            self.on_account(m)
        elif op == "quote":
            self.on_quote(m)
        elif op == "set":
            if m.get("symbol"):
                self.reset_next = bool(m.get("reset"))  # a chart's trade button: a fresh form
                self.form_next = m.get("form")           # a portfolio / orders row: filled in
                self.box.pending(m["symbol"])
                self.open_symbol(m["symbol"])

    def tick(self):
        self.after(TICK, self.tick)
        self.load_margin()  # (futures: once the first quote is in)
        self.show_session()  # (the session now follows the clock)
        if self.qty_seen is not None and self.qty_now() != self.qty_seen:
            self.qty_seen = None
            self.bp_stale()  # the implied quantity moved (pos loaded, avail with the price): estimate again
        net = self.net
        old = net["sym"] and age(net["ok_at"]) > LATE
        self.link.health("quote", f"quote: {net['err'] or 'no update'}" if old else None)
        self.quote_old = bool(old)  # old quotes: bid / mid / ask dim, not usable (the board says why)
        for key, what, t in (("bp", "buying power", self.bp_err), ("hours", "session hours", self.hours_err),
                             ("bpe", "buying power effect", self.bpe_err)):
            self.link.health(key, f"{what}: {t.text()}" if t.text() else None)
        if self.cond_resolved:
            (_, cond, err), self.cond_resolved = self.cond_resolved, None
            if err:
                self.cond_box.failed(err)
            else:
                self.cond = cond
                self.cond_box.show(orders.short_symbol(cond[0]))
                self.bp_stale()  # (a limit's dim price goes with it)
                self.show_rows()
        if self.resolved:
            (sym, err), self.resolved = self.resolved, None
            if err:
                self.box.failed(err)  # under the box; the status section is for orders
            elif sym.symbol != self.symbol:
                self.show_symbol(sym)  # a new symbol resets the form anyway
            else:
                self.box.show(sym.display)
                if self.reset_next:  # same symbol, from a chart's trade button: reset all the same
                    self.reset_form()
            if self.form_next and not err:
                self.apply_form(self.form_next)
                self.link.report(form=None)  # applied once; not part of the saved layout
            self.reset_next, self.form_next = False, None
            if not err:
                self.bp_stale()  # a new trade (the same symbol again too): estimate again
        if self.bpe_pos:
            self.bpe_pos = False
            self.bp_stale()
        if self.bpe_done:
            (gen, inst, out, err, again), self.bpe_done = self.bpe_done, None
            if gen == self.bpe_gen and inst is self.inst:  # (not for an older form or symbol)
                self.bpe = out
                self.bpe_err.set(err)
                if again and self.bpe_due is None:  # no answer: asked again
                    self.bpe_due = time.time()
        self.bp_run()
        self.draw()


PANEL = Trade
