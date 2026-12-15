"""DXLink market-data websocket: connection handshake and COMPACT event decoding."""
import asyncio
import json
from contextlib import asynccontextmanager

import websockets

from .api import request


class FeedError(RuntimeError):
    pass


async def send(ws, msg):
    await ws.send(json.dumps(msg))


async def recv(ws, timeout):
    m = json.loads(await asyncio.wait_for(ws.recv(), timeout))
    if m.get("type") == "ERROR":
        raise FeedError(f"{m.get('error')}: {m.get('message')}")
    return m


async def wait_for(ws, pred, timeout=15):
    while not pred(await recv(ws, timeout)):
        pass


@asynccontextmanager
async def connect(access, fields, keepalive=60):
    """Open an authorized FEED channel (channel 1). fields: {"Candle": [field, ...], ...}.
    keepalive: the SETUP keepalive timeout (s), both ways: the server sends a KEEPALIVE every
    keepalive / 2 s (measured: 5 -> every 2 s, 60 -> every 30 s) and closes the connection when
    ours don't come within it, so the caller sends one more often than that.
    Quotes come on a 0.5 s grid (measured on /ES: gaps 0.5 / 1.0 s within 3 ms), conflated at
    tastytrade's end: contract STREAM with no aggregation gives the same."""
    qt = request("GET", "/api-quote-tokens", access)["data"]
    async with websockets.connect(qt["dxlink-url"], max_size=None) as ws:
        await send(ws, {"type": "SETUP", "channel": 0, "version": "0.1-DXF-JS/0.3.0",
                        "keepaliveTimeout": keepalive, "acceptKeepaliveTimeout": keepalive})
        await wait_for(ws, lambda m: m.get("type") == "AUTH_STATE")
        await send(ws, {"type": "AUTH", "channel": 0, "token": qt["token"]})
        await wait_for(ws, lambda m: m.get("state") == "AUTHORIZED")
        await send(ws, {"type": "CHANNEL_REQUEST", "channel": 1, "service": "FEED",
                        "parameters": {"contract": "AUTO"}})
        await wait_for(ws, lambda m: m.get("type") == "CHANNEL_OPENED")
        await send(ws, {"type": "FEED_SETUP", "channel": 1, "acceptAggregationPeriod": 0.1,
                        "acceptDataFormat": "COMPACT", "acceptEventFields": fields})
        yield ws


async def subscribe(ws, add, reset=True):
    await send(ws, {"type": "FEED_SUBSCRIPTION", "channel": 1, "reset": reset, "add": add})


async def keepalive(ws):
    await send(ws, {"type": "KEEPALIVE", "channel": 0})


def decode(data, fields):
    """COMPACT FEED_DATA payload [type, [v1, v2, ..., v1, v2, ...], ...] -> event dicts."""
    for i in range(0, len(data), 2):
        names = fields[data[i]]
        flat, n = data[i + 1], len(names)
        for j in range(0, len(flat), n):
            yield dict(zip(names, flat[j:j + n]))
