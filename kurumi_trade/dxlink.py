"""DXLink market-data websocket: connection handshake and COMPACT event decoding."""
import asyncio
import json
from contextlib import asynccontextmanager

import websockets

from .api import access_token, reads, request
from .timing import CHECK, LATE

TOKEN = "/api-quote-tokens"  # (the token is good for 24 h)


class FeedError(RuntimeError):
    pass


async def send(ws, msg):
    await ws.send(json.dumps(msg))


def parse(raw):
    m = json.loads(raw)
    if m.get("type") == "ERROR":
        raise FeedError(f"{m.get('error')}: {m.get('message')}")
    return m


async def wait_for(ws, pred):
    while not pred(parse(await asyncio.wait_for(ws.recv(), LATE))):
        pass


@asynccontextmanager
async def connect(fields):
    """Open an authorized FEED channel (channel 1). fields: {"Candle": [field, ...], ...}. The
    server closes it when no KEEPALIVE of ours comes for CHECK s (keepalive()); whether it is alive
    is told by websocket pings (timing.Pulse: the server's own KEEPALIVEs come every CHECK / 2 s)."""
    qt = (await asyncio.to_thread(lambda: request("GET", TOKEN, access_token())))["data"]
    async with websockets.connect(qt["dxlink-url"], max_size=None, ping_interval=None, open_timeout=LATE,
                                  close_timeout=LATE) as ws:
        try:
            await send(ws, {"type": "SETUP", "channel": 0, "version": "0.1-DXF-JS/0.3.0",
                            "keepaliveTimeout": CHECK, "acceptKeepaliveTimeout": CHECK})
            await wait_for(ws, lambda m: m.get("type") == "AUTH_STATE")
            await send(ws, {"type": "AUTH", "channel": 0, "token": qt["token"]})
            await wait_for(ws, lambda m: m.get("state") == "AUTHORIZED")
        except Exception:
            reads.forget(TOKEN)  # (it may be the token)
            raise
        await send(ws, {"type": "CHANNEL_REQUEST", "channel": 1, "service": "FEED",
                        "parameters": {"contract": "AUTO"}})
        await wait_for(ws, lambda m: m.get("type") == "CHANNEL_OPENED")
        await send(ws, {"type": "FEED_SETUP", "channel": 1, "acceptAggregationPeriod": 0.1,
                        "acceptDataFormat": "COMPACT", "acceptEventFields": fields})
        yield ws


async def subscribe(ws, add, reset=True):
    await send(ws, {"type": "FEED_SUBSCRIPTION", "channel": 1, "reset": reset, "add": add})


async def unsubscribe(ws, remove):
    await send(ws, {"type": "FEED_SUBSCRIPTION", "channel": 1, "remove": remove})


async def keepalive(ws):
    await send(ws, {"type": "KEEPALIVE", "channel": 0})


def decode(data, fields):
    """COMPACT FEED_DATA payload [type, [v1, v2, ..., v1, v2, ...], ...] -> event dicts."""
    for i in range(0, len(data), 2):
        names = fields[data[i]]
        flat, n = data[i + 1], len(names)
        for j in range(0, len(flat), n):
            yield dict(zip(names, flat[j:j + n]))
