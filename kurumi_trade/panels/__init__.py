"""Panels: the web app's widgets. Each kind is a module kurumi_trade/panels/<kind>.py with a class PANEL (base.Panel): the widget's logic, run in the server (web/server.py); the browser only draws what it sends (web/static/panels/<kind>.js) and sends back clicks and keys."""
import importlib

WIDGETS = {  # kind -> default state; alphabetical: the controller's widget list order
    "chart": {"symbol": "SPY", "group": None},
    "minicharts": {"group": None, "list": None},
    "options": {"symbol": "SPY", "group": None, "expiration": None},
    "orders": {"group": None},
    "portfolio": {"group": None},
    "trade": {"symbol": "SPY", "group": None},
    "watchlist": {"group": None, "list": None},
}


def load(kind):
    """The panel class of a widget kind."""
    if kind not in WIDGETS:
        raise ValueError(f"unknown widget kind {kind!r}; one of {sorted(WIDGETS)}")
    return importlib.import_module(f"{__name__}.{kind}").PANEL


def kinds():
    """Every kind that can be opened, in the controller's list order: {kind: {"cells": default size, "least": least size}} in grid cells."""
    out = {}
    for k in WIDGETS:
        try:
            p = load(k)
        except ImportError:
            continue
        out[k] = {"cells": list(p.CELLS), "least": list(p.LEAST)}
    return out
