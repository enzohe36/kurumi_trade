# kurumi trade

A personal, terminal-styled trading interface for the tastytrade API.

## Setup

```sh
pip install websockets          # the only runtime dependency
```

Put the API secrets in `api_keys/` (see `api_keys/README.md`).

## Start the server

From the project folder:

```sh
cd path/to/kurumi_trade
python3 -m kurumi_trade                   # http://127.0.0.1:8787/, this machine only
python3 -m kurumi_trade --host 10.0.0.1   # a VPN interface's address
```

- It has no window: open the address in a browser. The page asks once per browser for the login token in `api_keys/web_token.txt` (made at the first start).
- The widgets are panels on a grid in the page. The controller panel's box lists them: click it (or type part of a name), Enter or a click opens one.
- Panels open last time are reopened in the same places, with the same symbols (`data/layout.json`), in every browser that has the page open.
- Starting it again while it runs does nothing: the second one exits.
- Stop it with Ctrl-C in the terminal (or `python3 -m kurumi_trade.client quit`). Auto mid runs stop; the layout and the conditional orders are kept for next time (a conditional order is only watched while the server runs).
- There is no encryption of its own: it is meant to be reached only through a VPN (or on this machine). Never bind it to a public address.

To keep the terminal free, start it in the background:

```sh
python3 -m kurumi_trade > /dev/null 2>&1 &
```

## Control the running server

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
