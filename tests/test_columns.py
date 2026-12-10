from kurumi_trade import ui

KINDS = ["symbol", "other", "other", "price", "other"]  # the orders list's
START = [7, 4, 3, 8, 4]
MAX = [18, 7, 3, 10, 4]


def test_start_fits_exactly():
    assert ui.columns(START, KINDS, MAX, 26 + 5, 5) == (START, 1)


def test_levels_in_order_each_paid_in_full():
    # 7 more: gaps +1 (5), price +1 (1), symbol +1 (1)
    assert ui.columns(START, KINDS, MAX, 31 + 7, 5) == ([8, 4, 3, 9, 4], 2)
    # 6 more: gaps (5), price (1); the symbol's char is left over
    assert ui.columns(START, KINDS, MAX, 31 + 6, 5) == ([7, 4, 3, 9, 4], 2)
    # 4 more: the gaps can't all grow, so nothing does (no skipping to a cheaper level)
    assert ui.columns(START, KINDS, MAX, 31 + 4, 5) == (START, 1)


def test_others_then_next_cycle():
    # cycle 1: gaps 5, price 1, symbol 1, others 1 (qty; type and stat at their max) = 8
    assert ui.columns(START, KINDS, MAX, 31 + 8, 5) == ([8, 5, 3, 9, 4], 2)
    # cycle 2 adds gaps 5 more
    assert ui.columns(START, KINDS, MAX, 31 + 13, 5) == ([8, 5, 3, 9, 4], 3)


def test_everything_at_max_then_left_over():
    full = sum(MAX) + 5 * ui.GAP_MAX
    assert ui.columns(START, KINDS, MAX, full, 5) == (MAX, ui.GAP_MAX)
    assert ui.columns(START, KINDS, MAX, full + 40, 5) == (MAX, ui.GAP_MAX)


def test_narrower_than_start_shrinks_to_mins():
    w, gap = ui.columns(START, KINDS, MAX, 25, 5, mins=[4, 3, 3, 4, 3])
    assert gap == 1 and sum(w) <= 20 and all(a >= b for a, b in zip(w, [4, 3, 3, 4, 3]))
