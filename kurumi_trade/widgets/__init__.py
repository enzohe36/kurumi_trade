"""Widget kinds the main session can open: kind -> default state.
Each kind is a module kurumi_trade/widgets/<kind>.py with a main()."""
WIDGETS = {  # alphabetical: the controller's widget list order
    "chart": {"symbol": "SPY", "group": None},
    "options": {"symbol": "SPY", "group": None, "expiration": None},
    "orders": {},
    "portfolio": {"group": None},
    "trade": {"symbol": "SPY", "group": None},
    "watchlist": {"group": None, "list": None},
}
