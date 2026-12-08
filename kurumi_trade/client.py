"""Control the running main session from another process (a script, a Claude Code session).

Python:
    from kurumi_trade.client import call
    call("list")                                         # open widgets and their state
    call("open", kind="chart", symbol="AAPL", group=1)   # -> {"ok": True, "id": 3}
    call("set", id=3, symbol="QQQ", period="15m")        # group members follow the symbol
    call("close", id=3)
    call("order", symbol="F", side="buy", quantity=1, type="Limit", price="11.9", tif="Day",
         dry_run=True)                                   # without dry_run: places it for real
    call("order", symbol="F", side="buy", quantity=1, type="Auto Mid",
         tif="GTC Ext Overnight")                        # at the mid, followed on every live quote
    call("cancel", order_id=533881253)                   # or "auto-1" for an auto mid order
    call("orders")                                       # orders placed during this session
    call("show") / call("quit") / call("ping")

CLI (values are parsed as JSON when possible):
    python3 -m kurumi_trade.client list
    python3 -m kurumi_trade.client open kind=chart symbol=AAPL group=1
    python3 -m kurumi_trade.client set id=3 symbol=QQQ
    python3 -m kurumi_trade.client order symbol=F side=buy quantity=1 price=11.9 dry_run=true
"""
import json
import sys

from . import ipc


def call(op, **args):
    """Send one request; raises OSError (e.g. ConnectionRefusedError) if no session is running."""
    return ipc.call(op, **args)


def main(argv):
    if not argv:
        sys.exit(__doc__)
    args = {}
    for a in argv[1:]:
        k, _, v = a.partition("=")
        try:
            args[k] = json.loads(v)
        except ValueError:
            args[k] = v
    try:
        reply = call(argv[0], **args)
    except (FileNotFoundError, ConnectionRefusedError):
        sys.exit("kurumi trade is not running (start it with: python3 -m kurumi_trade)")
    print(json.dumps(reply, indent=1))
    sys.exit(0 if reply.get("ok") else 1)


if __name__ == "__main__":
    main(sys.argv[1:])
