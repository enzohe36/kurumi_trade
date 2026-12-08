# kurumi trade

Personal trading interface for the tastytrade API: one main session process controlling widget windows (chart, and later watchlist, option chain, order entry, ...). Python 3.12, stdlib tkinter for UI, `websockets` for the DXLink market-data stream.

## Layout

```
kurumi_trade/           the package
  __main__.py           python3 -m kurumi_trade  -> session.main()
  session.py            main session: widget adder, process supervisor, link groups, layout, control socket
  client.py             control the running session from another process (Python or CLI)
  ipc.py                JSON-lines over a Unix socket
  api.py                REST + OAuth (ApiError on HTTP errors, .reasons(); access_token() cached)
  orders.py             stock, futures + option orders (Instrument): build / preview / place / cancel, position, margin; option chains; OrderFeed, AutoMid
  dxlink.py             DXLink websocket handshake / subscribe / COMPACT decoding
  market.py             symbol resolution, asset kind, tick decimals, futures contracts (memoized), holiday calendar + sessions
  ui.py                 shared terminal style: palette, font, Entry, Dropdown, DropList, drop_list, TextButton, GroupButton, hide_dock_icon
  paths.py              ROOT, KEY_DIR, DATA_DIR, ASSETS_DIR, RUN_DIR, CONTROL_SOCK
  widgets/__init__.py   WIDGETS registry: kind -> default state
  widgets/base.py       widget process runtime: args, Link to the session (requests, pushes), window setup
  widgets/symbolbox.py  symbol entry with search suggestions, shared by widgets
  widgets/chart.py      chart widget
  widgets/trade.py      order entry form, stocks, futures and options (places at once, no confirmation step)
  widgets/orders.py     today's account orders, working first; cancel
  widgets/portfolio.py  balances and open positions with open P/L (REST marks)
  widgets/options.py    option chain of an underlying (stocks, indexes, futures); bid / ask click -> trade window
  widgets/watchlist.py  the account's tastytrade watchlists with quotes; add / delete symbols, new lists
api_keys/               secrets (git-ignored)
assets/                 static files (icon.png; regenerate with scripts/make_icon.py)
data/                   local persistent state (git-ignored): market_calendar.json, layout.json
scripts/                one-off developer utilities
tests/                  pytest, offline only
```

## Commands

- Run: `python3 -m kurumi_trade`; a second launch only brings the running session forward.
- Control the running session:
  - `python3 -m kurumi_trade.client list`
  - `python3 -m kurumi_trade.client open kind=chart symbol=AAPL group=1`
  - `python3 -m kurumi_trade.client set id=3 symbol=QQQ period=15m`
  - `python3 -m kurumi_trade.client close id=3`; also `show`, `quit`, `ping`, `lock locked=true`, `refresh`.
  - Orders: `order symbol=F side=buy quantity=1 type=Limit price=11.9 tif=Day dry_run=true` (without `dry_run` it is placed for real), `cancel order_id=N`, `orders`.
  - In Python: `from kurumi_trade.client import call; call("open", kind="chart", symbol="AAPL")`.
- Chart without a session (development only): `python3 -m kurumi_trade.widgets.chart SPY 1m`
- Tests: `python3 -m pytest -q` (offline: `tests/conftest.py` fails any test that reaches the network). Lint: `python3 -m pyflakes kurumi_trade tests scripts`.

## Working on requests

- No manual line breaks in `CLAUDE.md` and `README.md`: one line per paragraph, bullet or list item, however long, and let the editor wrap it.
- When a request changes functionality meaningfully, first assess whether it makes sense in a trading context and can be built bug free (e.g. could it show something false, act on stale data, or misbehave when the feed drops?). Don't implement blindly: raise problems and propose safeguards before building.

## Architecture rules

Main session
- Exactly one main session (one dock icon). It controls all subprocesses. Its only window is the widget adder.
- It owns the session temp dir `RUN_DIR/session-<pid>` (env `TT_SESSION_DIR` in children). Temp data there is shared across subprocesses, e.g. `candles/<symbol>_<period>.csv` is read and appended by every chart on that series (appends use `fcntl.flock`). The dir is deleted when the session ends. Stale dirs from crashed sessions are removed at the next start.
- Only live subprocesses hold data in memory. A closed widget's process exits, which frees it.
- It can be controlled externally through `CONTROL_SOCK` (`client.py`). New capabilities (e.g. order submission) are added as ops in `Session.handle`, so scripts and Claude Code sessions can drive the running session.

Widgets and services
- Widget: a window with one function, run as its own process (`python -m kurumi_trade.widgets.<kind> --id N --state JSON`). Closing the window ends the process.
- Widget processes hide their dock icon (`ui.hide_dock_icon`).
- A widget reports state changes with `link.report(...)`: symbol, period, group, geometry, and anything else needed to restore it. It applies `set` / `close` messages from the session.
- A widget exits when the session closes.
- To add a widget:
  1. Add the module in `widgets/`, using `widgets/base.py`.
  2. Add an entry to `WIDGETS`.
  3. The adder search list and layout restore follow automatically.
- Service: a process that runs for the whole session, independent of windows (e.g. a future order monitor). Register it in `session.SERVICES`; the session restarts it if it exits.
- Health: widgets report what isn't working with `link.health(key, text or None)` (stale data, feed errors) and send a heartbeat from their window loop (`setup_window`). The session adds "not started" / "not responding" and the order feed's errors, and the controller (adder) shows the active problems, once they've lasted `GRACE_S`, as copy-ready lines (select, Cmd-C). New widgets should report their data problems the same way. Op `problems` lists them.
- Messages: each kind has one place and one look.
  - Problem (lasting, the app's fault: feed down, data not updating, a failed load, symbol search down, a widget not responding): its text only on the controller board, through `link.health`, once it has lasted `GRACE_S`, until it clears. Never as text in a widget.
  - The data a problem touches: marked in the widget without words. Old values turn dim (`ui.DIM`), and whatever would act on them is disabled (trade's bid / mid / ask, the options bid / ask). A chart whose feed isn't live draws its price and OHLCV dim.
  - An order or cancel request without a definitive answer (network error, timeout, HTTP 5xx: the broker may have acted): on the board at once, until the orders have loaded `UNSURE_S` after it (`Session.unanswered`).
  - A failed action the user just took (a symbol that can't be opened, a watchlist edit, a refused request): red, dropped under the control used (`ui.drop_note`; `SymbolBox.failed(reason)`), until the next click or key. No top-row notes, no timers.
  - Order lifecycle (placing, routed, fills, filled / cancelled / rejected and why): the trade status section ("HH:MM:SS text", as the board) and the orders list. Not errors.
  - Progress (connecting, loading, opening): a dim word where the data will be (the chart's header); details of what went wrong go to the board.
  - Empty: dim "no …" where the rows would be ("no orders", "no positions", "no errors", "no order status").
  - Information (the options spot price, "+N adjusted hidden"): plain or dim text, top row left.
- A widget the user just opened (adder, a click that opens a trade window, op `open`) starts with `--front`: once its window is on screen it comes in front of every window, the controller included (`ui.come_forward`), and asks the session (op `activate`) to activate it: since macOS 14 a process can't take activation for itself, the active app has to hand it over (`ui.activate_pid`). For 1.5 s, while it stays focused, it puts itself in front again and then sends `raise_all` (other session windows could still end up over it on macOS 14). Restored and refreshed widgets don't, so a restart doesn't shuffle windows.
- Raise together: activating any session window (click, Cmd-Tab or dock on the session) brings every other session window forward, directly below it, without activating them (`raise_all` -> `raise` messages, `ui.raise_windows`). Widgets must handle `{"op": "raise"}`.
- Link groups (session `on_state`, `link_symbol`): a widget is in one of the three colored groups (the □/■ chip, `ui.GROUP_COLORS`) or ungrouped (the orders widget, without a chip, always is).
  - Grouped: the latest symbol choice syncs the group, in every direction: a symbol picked in a symbol box (chart, trade, options), a watchlist or portfolio row, an option chain call / put (one button per side, as a watchlist row; no separate bid / ask clicks). Charts, options and trade windows take it (trade windows: form reset to the defaults, auto mid); watchlists and portfolios have nothing to show. A widget joining a group adopts its symbol.
  - Ungrouped widgets don't take or give symbols through grouping; a watchlist row's ■ squares send it to that colored group.
  - Exceptions, the trade windows:
    - A portfolio, watchlist, option chain or orders row also goes to every ungrouped trade window (`free`), whatever the clicked widget's group: default form, except an orders row, which fills in that order's settings (the side stays the user's).
    - A chart's `trade` button goes to its group's trade windows (form reset); ungrouped, or none in the group: to every ungrouped trade window, default form.
    - With no ungrouped trade window to take it, a new ungrouped one opens to the right of the requesting window, top aligned, against the screen's right / bottom edge where it doesn't fit (`beside`; not while locked). Nothing else opens windows by itself.
  - Options travel in their `orders.Instrument.link` form (equity options: `.SPY261218C700`; futures options: the order symbol), which every widget can open again, so nothing bounces; an option from the group opens its chain there, selected.
- Watchlist futures go in as their root (/NNQZ6 -> /NNQ, as tastytrade's own lists): the row follows the front contract (`orders.fronts`, one request for the whole list; tastytrade's active month, looked up again every `orders.FRONT_TTL` s so a roll shows; `orders.instrument` keeps a root's contract for the whole session), shows /NNQ with the month dim (Z6), and a click sends the contract. Watchlist columns: symbol, last, chg, % (chg and % colored); the portfolio colors only p/l and %. `chg` is written to the tick decimals at the *price*, not at its own size (`fmt(..., at=last)`): a 0.42 move on a $223 stock is cents, not the 0.0001 ticks a stock under $1 trades in. The symbol column ends in an earnings mark (no header, 1 char): a highlighted E while the regular session now open (or else the next) is the stock's last before its earnings report, the session to act in before the release (`market.earnings_session`, tastytrade market-metrics; AMC on D: D; BMO on D: the trading day before; unknown time: either), from the close before it until its close. A failed earnings fetch dims the marks and goes to the board. Rows reorder by press, hold (`HOLD_MS`) and drag (clicks act on release); the drop is written to the account's list at once, re-read first so edits made elsewhere are kept.
- Orders go through the session (op `order` / `cancel`), whoever places them: the trade widget, a script or a Claude Code session. While a widget wants them (`Link(wid, want=["orders"])`), the session's `OrderFeed` polls the account's orders of today (`/orders/live`: working, or changed today, from any origin) and pushes `{"op": "orders"}` on every change. A widget request gets its reply through `link.request(msg, callback)`.
- Loading: a widget shows a list of symbols, so nothing may cost a request *per symbol*.
  - The account already says what each symbol is (a watchlist entry's / position's `instrument-type`), so use `orders.typed(kind, symbol)`, not `orders.instrument(symbol)`: a stock then needs no request at all (every stock's tick follows the same rule, cents and 0.0001 below $1, so the Instrument is the one `instrument()` would return). `instrument()` is for a bare symbol that still has to be classified (what the user typed).
  - Futures: `orders.fronts(roots)` for a list of roots (one request for all of them), `front()` only for one. `market.futures_contracts` fetches the codes it doesn't know in one request and keeps each for `FUTURES_TTL` (< `orders.FRONT_TTL`, so a roll still shows), and `market.futures_contract` returns the whole contract item: take the streamer symbol *and* the tick size off it rather than asking twice for the same listing.
  - Draw as soon as the rows are complete, before the extras: the watchlist sets `dirty` after the quotes land and fetches the earnings marks after, so the list doesn't wait on them.
  - Batch what the API batches: quotes (`market-data/by-type`), earnings (`market-metrics`), futures product codes - all take many symbols per request.
- Sessions come from tastytrade, never from the feed (a live quote doesn't mean tradable: SOFI quotes overnight but can't trade then): `orders.sessions(inst)`: stocks' overnight-trading-permitted, equity options' underlying aggregated-trading-sessions rules (XSP / SPX overnight, AAPL extended, most regular only), futures regular (Day / GTC). The trade window's session `auto` (default) takes the widest for limit orders / auto mid, regular for market / stop orders, shown as just "auto"; sessions the symbol can't use are dim, not pickable (`Dropdown.set_off`); `orders.build` refuses them. Charts of options use the option's own hours (`orders.session_hours`, `Calendar(..., hours)`: XSP D-1 20:15 -> D 17:00), so overnight minutes get fill bars.
- Auto mid (`type="Auto Mid"`, `orders.AutoMid`) runs in the main session: a limit order at the mid on the tick (buy up, sell down) of a book without any order of ours, checked on every live quote update (`quotes.QuoteFeed`, DXLink in the session; a REST quote each second when not live). Kept (partial fills included) while nobody is better on its own side and the mid of the far side now and its own side as it was before the order still rounds to its price; else cancelled, and once that's confirmed priced again from the book without it (a quote still showing the cancelled price waits for the next, up to `FRESH_WAIT`). The order is in the book it would be priced from (it chased itself to the far side), and tastytrade has neither pegged orders nor market depth, so the real mid without it is only read with it out. No replace, no rest setting. Every session, no IOC; a cancel that isn't confirmed stops the run. Its API orders are merged into one row `auto-N` (rejected ones too; `AutoMid.placing` closes the race with the feed); `cancel order_id=auto-N` stops it. Quitting the session stops it too.
- The layout (open widgets, their state and geometry, adder position, lock) is saved to `data/layout.json` on every change and on quit, and restored at start.
- Grid: windows snap to a 30x30 grid of the usable screen (`ui.GridSnap`, set up by `setup_window`): when a move / resize ends their edges go to the nearest grid lines. Dragging itself is free (no macOS resize increments: they made left-edge drags oscillate). The adder snaps and resizes the same way; its content never resizes it (the widget list drops down over the problems board, the board scrolls). Bind `<Configure>` with `add="+"` on a window that has a GridSnap, or the snap stops (this was the adder's bug). Snapping waits until the drag ends (no button held, no live resize, no Configure for 300 ms). After the first snap a widget window no longer follows its content's size (`pack_propagate` off): content changing size mid-drag made Tk reset the frame and run the right edge away. Don't call `minsize` / `geometry` from `<Configure>` handlers (only when the value changes): on macOS each call resets the frame from the pre-drag origin, so a left-edge drag runs the right edge away (this was the chart's bug). While unlocked, the grid is drawn on the desktop (`session.GridBackdrop`: borderless, see-through, click-through, behind every app window).
- Refresh (adder `refresh` button, op `refresh`): every widget process closes and starts again with the same id, state and geometry, after the session temp dir and the session's caches (instruments, option chains, session rules, front contracts, listed futures) are cleared. Works while locked; auto-mid runs and the order feed go on.
- Layout lock (adder `lock` button, op `lock locked=true|false`): widgets can't be added, closed or resized, and link groups can't change (no close button or resize handle: `ui.lock_windows`, applied by `Link` on `{"op": "lock"}`, `GroupButton.locked`); the open / close ops and group changes are refused. Moving still works.

## Style (all widgets)

- Minimal, terminal-like and consistent:
  - Black background (`ui.BG`) and a monospace font (`ui.pick_font`).
  - Flat text buttons; a selected (persistently on) button, e.g. the bar size or lock, is highlighted gray like selected text (`ui.SEL_BG`, as the options spot button).
  - Highlights look like terminal text selection (`ui.SEL_BG`).
  - Box borders: boxes you can change (`ui.Entry`, `ui.Dropdown`) use the active search-box color `ui.BOX_ON`; inactive (disabled, `ui.set_enabled`) boxes use dim `ui.BOX_OFF`.
  - No bold text.
- Top rows: the group chip, boxes and plain text (e.g. the options spot price, "stale") on the left; buttons on the right, in clusters (`ui.ButtonRow`): one button width per cluster, 1-2 chars between button texts within a cluster (by the room there is), 3 between clusters. Boxes come in two widths (`symbolbox.box_widths`): long = the chart's symbol box (`FULL_SYMBOL_CHARS`, a futures option in full): chart and trade symbol boxes, trade's value boxes, the watchlist symbol box, the options symbol and expiration boxes (its list shows labels in full); short = what the watchlist's default top row leaves next to the chip and a long box: the watchlist list box.
- Every dropdown list opens through `ui.drop_list` (Dropdown, symbol search, the controller's widget list): a new list each time it opens or its rows change, never re-filled while open. A click anywhere else in the window closes it without picking (`on_outside`; symbol search: as Escape). The pointer leaving the list leaves no row selected (the arrow keys select again; Enter then acts as with no list: symbol search opens what was typed, the controller its top match).
- Symbol boxes follow tastytrade's search: Enter opens the exact match, else the top suggestion. An exact stock / index the search leaves out is added first (`symbolbox.exact_first`: CL is Colgate, above /CL).
- Every box with a dropdown arrow uses `ui.DropArrow`: ▾ closed, ▴ open; a click toggles the list.
- Every vertically scrolling list of rows (dropdowns, orders, portfolio, watchlist, options) scrolls through `ui.scroll_rows`: finger position clamped to the list, drawn in whole rows, the drawn row moving only once the position is a full row away (a trackpad bounce made rows flicker).
- Don't change the mouse cursor.
- No explanatory text the design already conveys. For example, the zoom buttons are `-` `+` with no "zoom" label.
- Be straightforward. Nothing hidden that misrepresents what is shown. For example, never subsample or merge bars unless asked; flat fill bars stand only for minutes without trades inside a session. They extend to the current minute only while the session is open, the symbol has traded in it, and the feed is live, and only up to the feed's last message (`Series.fill_to`). Sessions: options from tastytrade, futures from `market.FUTURE_HOURS` (exchange schedules by product; unknown products: no fill bars, and the board says so), stocks market hours (not tastytrade's tradability). Halts seen live (DXLink Profile HALTED) stay gaps. When unsure, a gap.

Chart specifics to keep:
- Space between bars, and centered 1pt sticks.
- Filled candles; semi-transparent volume. Green: close above open, red: below, neutral gray (`ui.FG`): equal; the last-price line and label take the live bar's color.
- A → button at the right end of the time axis returns to the latest bars (follow live); dim while already there.
- Extended hours shaded gray.
- Date labels at each new day, boxed like selected text.
- Trackpad scrolling at system speed.
- Price decimals follow the instrument's tick size.
- Zoom: a new chart starts at 4 px per bar (the smallest slot with candle bodies); the closest zoom is 12 px (9 px bodies). Every chart loads at 1m (new, restored, refreshed); a bar size picked lives only while the chart runs, not in the layout.

## Safety

- Never place a real order without the user's explicit confirmation in the conversation; use `/orders/dry-run` for testing.
- Secrets live only in `api_keys/` (or env vars). Never print, log or commit them, or the user's personal details.

## Testing GUI changes

- Don't take screen captures: they can include other apps' windows. Verify by reading Tk state, e.g. canvas items: `cv.find_all()`, `cv.itemcget(i, "text")`, `cv.bbox(i)`.
- Keep the user's trackpad away from test windows: unbind `<MouseWheel>` and `<Shift-MouseWheel>`. Geometry like `+3000+3000` doesn't hide them: macOS moves the window back to the screen's corner. Keep live GUI runs short.
- Never `focus_force()` a hidden test window: it takes the keyboard and the user's typing goes into it. Fake focus (patch `focus_get`, `event_generate("<FocusIn>")`).
- Tests that run a session write `data/layout.json`. Back it up first and restore it afterwards.
- Before starting a test session, check that none is running (`client ping`). If the user's session is running, a second launch exits and every client command (including `quit`) goes to the user's session. Don't test against it; ask first.
