# kurumi trade

A personal, terminal-styled trading interface for the tastytrade API.

## Setup

```sh
pip install websockets          # runtime dependency (tkinter ships with Python)
```

Put the API secrets in `api_keys/` (see `api_keys/README.md`).

## Launch the main session

From the project folder:

```sh
cd path/to/kurumi_trade
python3 -m kurumi_trade
```

- A small window with a search box opens, with the kurumi trade icon in the dock. Click the box (or type part of a name) to list the widgets: chart, trade, orders. Enter or a click opens one; each widget is its own window.
- Windows open last time are reopened in the same places, with the same symbols.
- Launching again while it runs just brings the running session to the front.
- Quit with Cmd-Q, by closing the small window, or with Ctrl-C in the terminal. This closes every chart and deletes the session's temporary data; the window layout is kept for next time.

To keep the terminal free, launch it in the background:

```sh
python3 -m kurumi_trade > /dev/null 2>&1 &
```

## Control a running session

```sh
python3 -m kurumi_trade.client list
python3 -m kurumi_trade.client open kind=chart symbol=AAPL group=1
python3 -m kurumi_trade.client quit
```

Orders (equities):

```sh
python3 -m kurumi_trade.client order symbol=F side=buy quantity=1 type=Limit price=11.9 tif=Day dry_run=true
python3 -m kurumi_trade.client cancel order_id=533881253
python3 -m kurumi_trade.client orders
```

Without `dry_run=true` the order is placed for real. The trade widget's buy / sell also place at once, without a confirmation step.

Architecture and conventions are in `CLAUDE.md`.

## Credits

The app icon is a quick minimalist scribble of Kurumi from *FX戦士くるみちゃん*, drawn by OpenAI `gpt-image-2` from the official character art (fan art, personal use). The generated square picture is `assets/icon_source.png`; `python3 scripts/make_icon.py assets/icon_source.png` turns it into `assets/icon.png`.
