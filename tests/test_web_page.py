"""The page in a headless browser (skipped without playwright): its shared parts (ui.js), panels as windows on the grid, and the three list panels drawn from fake data. Nothing here is on the user's screen."""
import time

import pytest

from kurumi_trade import orders
from kurumi_trade.panels import portfolio as P, watchlist as W
from webhelp import browser_page, order, running

pytest.importorskip("playwright.sync_api")

KINDS = ["symbol", "other", "other", "price", "other"]  # the orders list's
START, MAX = [7, 4, 3, 8, 4], [18, 7, 3, 10, 4]


def js(page, expr):
    """A value computed with ui.js (u)."""
    return page.evaluate(f"import('/ui.js').then(u => {expr})")


def wait(cond, s=3.0):
    end = time.time() + s
    while time.time() < end:
        v = cond()
        if v:
            return v
        time.sleep(0.03)
    return cond()


def rows(page, wid):
    return page.evaluate(f"[...document.querySelectorAll('.panel[data-id=\"{wid}\"] .row')].map(r => [...r.children].map(c => c.textContent))")


def box(page, sel):
    return page.evaluate(f"(e => e && (r => [r.left, r.top, r.width, r.height])(e.getBoundingClientRect()))(document.querySelector('{sel}'))")


@pytest.fixture
def served(tmp_path, monkeypatch):
    monkeypatch.setattr(W, "list_fronts", lambda ents, insts: {})
    monkeypatch.setattr(W.Watchlist, "fetch_earnings", lambda self, stocks: None)
    monkeypatch.setattr(W.Watchlist, "fetch_last_trade", lambda self, ents: None)
    monkeypatch.setattr(P.Portfolio, "find_reminders", lambda self: None)
    monkeypatch.setattr(orders, "typed", lambda k, s: orders.Instrument(k, s))
    with running(tmp_path, monkeypatch) as (hub, url):
        yield hub, url


def test_columns_as_the_table_rules(served):
    hub, url = served
    with browser_page(url) as page:
        cols = lambda avail, mins="null": js(page, f"u.columns({START}, {KINDS}, {MAX}, {avail}, 5, {mins})")
        assert cols(31) == [START, 1]
        assert cols(38) == [[8, 4, 3, 9, 4], 2]   # 7 more: gaps +1 (5), price +1, symbol +1
        assert cols(37) == [[7, 4, 3, 9, 4], 2]   # 6 more: the symbol's char is left over
        assert cols(35) == [START, 1]             # the gaps can't all grow, so nothing does
        assert cols(39) == [[8, 5, 3, 9, 4], 2] and cols(44) == [[8, 5, 3, 9, 4], 3]
        full = sum(MAX) + 15
        assert cols(full) == [MAX, 3] and cols(full + 40) == [MAX, 3]
        w, gap = cols(25, "[4, 3, 3, 4, 3]")
        assert gap == 1 and sum(w) <= 20 and all(a >= b for a, b in zip(w, [4, 3, 3, 4, 3]))
        assert js(page, "[u.clip('abcdef', 4), u.clip('abc', 4), u.clip('abcdef', 0)]") == ["abc…", "abc", "…"]
        assert js(page, "u.fit([10, 10], [2, 2], 30)") == [10, 10] and js(page, "u.fit([10, 10, 10], [2, 2, 2], 15)") == [5, 5, 5]
        assert js(page, "u.fit([10, 2], [8, 2], 9)") == [8, 2]  # held at its minimum


def test_message_sections_and_whole_row_scrolling(served):
    hub, url = served
    with browser_page(url) as page:
        sec = lambda h, need, lines: js(page, f"u.sections({h}, {need}, {lines})")
        assert sec(18 * 15 + 9, 7, 6) == [18 * 9, 18 * 6]   # room for all: the section takes its 6 lines, the rest the main's
        assert sec(18 * 11 + 9, 7, 6) == [18 * 7, 18 * 4]   # shorter: the section gives way first
        assert sec(18 * 9 + 9, 7, 6) == [18 * 6, 18 * 3]    # down to 3, then the main section (it scrolls)
        assert sec(300, 2, 0) == [300 - 9 - 54, 54]         # nothing to say: 3 rows at the bottom
        assert sec(2 * 54 + 9 - 2, 9, 8) == [54, 52]        # the least height rounded down: the bottommost gives up the px
        scroll = lambda pos, shown: js(page, f"u.scrollRows({pos}, 18, 180, 90, {shown})")
        assert scroll(-50, 0) == [0, 0] and scroll(500, 0) == [90, 90]  # clamped to the list
        assert scroll(10, 0) == [10, 0] and scroll(17, 0) == [17, 0] and scroll(18, 0) == [18, 18]  # a full row away


def test_buttons_spacing(served):
    hub, url = served
    with browser_page(url) as page:
        got = page.evaluate("""import('/ui.js').then(u => {
          const b = new u.Buttons(null, [[{id: 'a', text: 'lock'}, {id: 'b', text: 'refresh'}], [{id: 'c', text: '-'}]], () => {});
          const style = () => Object.values(b.b).map(x => [x.el.style.width, x.el.style.marginLeft]);
          const wide = [b.fit(1000), b.wanted, style()];
          const boxed = b.fit(1000, true);
          const tight = [b.fit(150), b.wanted, style()];
          return [wide, boxed, tight, b.least];
        })""")
        (total, wanted, style), boxed, (total2, wanted2, style2), least = got
        # an enclosure each: one width per cluster (its widest text, a char of padding each side), 4 px apart, clusters 8 px apart
        assert wanted and style == [["63px", "0px"], ["63px", "4px"], ["21px", "8px"]] and total == 63 * 2 + 4 + 8 + 21
        assert boxed == total + 4  # after a box: 4 px from it, as any two enclosures
        # cramped, all at once: 2 px of padding, clusters 4 px apart (these can't be cut: no narrower)
        assert not wanted2 and style2 == [["53px", "0px"], ["53px", "4px"], ["11px", "4px"]] and total2 == least == 53 * 2 + 4 + 4 + 11


def test_panels_snap_to_the_grid_and_lock(served):
    hub, url = served
    wid = hub.open("orders", front=True)
    with browser_page(url) as page:
        page.wait_for_selector(f'.panel[data-id="{wid}"] .tbl')
        assert box(page, f'.panel[data-id="{wid}"]') == [245, 0, 245, 420]
        bar = page.locator(f'.panel[data-id="{wid}"] > .bar')
        bar.hover(position={"x": 60, "y": 8})
        page.mouse.down()
        page.mouse.move(245 + 60 + 130, 8 + 100, steps=4)   # dragging is free
        assert box(page, f'.panel[data-id="{wid}"]')[:2] == [375, 100]
        page.mouse.up()                                     # let go: to the nearest grid lines
        assert box(page, f'.panel[data-id="{wid}"]') == [392, 90, 245, 420]
        assert wait(lambda: hub.widgets[wid].state["cell"] == [8, 3, 5, 14])
        page.mouse.move(392 + 245 - 1, 90 + 200)            # the right edge: narrower than its least width never
        page.mouse.down()
        page.mouse.move(392 + 100, 90 + 200, steps=3)
        page.mouse.up()
        assert box(page, f'.panel[data-id="{wid}"]') == [392, 90, 245, 420]
        page.mouse.move(392 + 245 - 1, 90 + 200)
        page.mouse.down()
        page.mouse.move(392 + 245 + 60, 90 + 200, steps=3)  # wider: snapped to 6 cells
        page.mouse.up()
        assert wait(lambda: hub.widgets[wid].state["cell"] == [8, 3, 6, 14])
        page.locator('.panel[data-id="0"] .btn', has_text="lock").click()
        assert wait(lambda: hub.locked) and wait(lambda: page.evaluate("document.body.classList.contains('locked')"))
        assert not page.locator(f'.panel[data-id="{wid}"] .close').is_visible()
        page.locator('.panel[data-id="0"] .btn', has_text="lock").click()
        assert wait(lambda: not hub.locked)
        page.locator(f'.panel[data-id="{wid}"] .close').click()
        assert wait(lambda: wid not in hub.widgets)
        assert page.locator(f'.panel[data-id="{wid}"]').count() == 0
        assert not page.errors


def test_the_controller_opens_a_widget_and_shows_the_board(served):
    hub, url = served
    with browser_page(url) as page:
        assert page.locator('.panel[data-id="0"] .board').inner_text() == "no errors"
        inp = page.locator('.panel[data-id="0"] input')
        inp.click()
        assert page.locator(".drop > div").all_inner_texts()[:3] == ["orders", "portfolio", "watchlist"] or "orders" in page.locator(".drop > div").all_inner_texts()
        inp.type("ord")
        assert page.locator(".drop > div").all_inner_texts() == ["orders"]
        inp.press("Enter")
        assert wait(lambda: any(w.kind == "orders" for w in hub.widgets.values()))
        page.wait_for_selector('.panel:not([data-id="0"]) .tbl')
        hub.unsure["unsure1"] = "sent, outcome unknown: buy 1 F: check orders"
        assert wait(lambda: "outcome unknown" in page.locator('.panel[data-id="0"] .board').inner_text())
        page.locator('.panel[data-id="0"] .board .x').click()
        assert wait(lambda: "unsure1" in hub.dismissed)
        assert not page.errors


def test_orders_rows_the_group_chip_and_a_cancel(served):
    hub, url = served
    wid = hub.open("orders", front=True)
    cancels = []
    hub.cancel = lambda oid: cancels.append(oid) or {"ok": True, "order": {}}
    with browser_page(url) as page:
        page.wait_for_selector(f'.panel[data-id="{wid}"] .empty')
        assert page.locator(f'.panel[data-id="{wid}"] .empty').inner_text() == "no orders"
        hub.push_orders([order(1), order(2, symbol="/ESZ6", status="Filled", fill_price="7000.25", cancellable=False, itype="Future"),
                         order(3, status="In Flight", cancellable=False)])
        assert wait(lambda: len(rows(page, wid)) == 4)
        assert rows(page, wid) == [["symbol", "qty", "", "price", "stat"], ["F", "+1", "lmt", "11.90", "live", "x"],
                                   ["/ESZ6", "+1", "lmt", "7000.25", "fill"], ["F", "+1", "lmt", "11.90", "sent", "x"]]
        x, y, w, h = box(page, f'.panel[data-id="{wid}"] .row:nth-child(2) > span')
        assert (x, w, h) == (245 + 8, 49, 18)   # text 8 px from the panel's edge; the symbol column 7 chars of 7 px
        assert page.locator(f'.panel[data-id="{wid}"] .x.dead').count() == 1  # working, no cancel to be had: grayed out
        page.locator(f'.panel[data-id="{wid}"] .chip').click()
        page.locator(".chipmenu > div").nth(2).click()
        assert wait(lambda: hub.widgets[wid].state.get("group") == 2)
        assert wait(lambda: page.locator(f'.panel[data-id="{wid}"] .chip').inner_text() == "■")
        page.locator(f'.panel[data-id="{wid}"] .x.on').click()
        assert wait(lambda: cancels == [1]), page.locator("#pop").inner_text()
        assert not page.errors


def test_everything_dims_and_nothing_acts_when_the_server_goes_quiet(served):
    hub, url = served
    wid = hub.open("orders", front=True)
    with browser_page(url) as page:
        page.wait_for_selector(f'.panel[data-id="{wid}"] .tbl')
        assert not page.evaluate("document.body.classList.contains('down')")
        hub.stop.set()  # no more beats
        with hub.block:
            for b in list(hub.browsers):
                b.open = False  # (and nothing else gets through)
        assert wait(lambda: page.evaluate("document.body.classList.contains('down')"), 5)
        assert "server: not connected" in page.locator('.panel[data-id="0"] .board').inner_text()
        assert page.evaluate(f"getComputedStyle(document.querySelector('.panel[data-id=\"{wid}\"] > .body')).pointerEvents") == "none"


def test_portfolio_sections_and_watchlist_rows(served):
    hub, url = served
    hub.account.lists = {"items": [{"name": "main", "watchlist-entries": [{"symbol": s, "instrument-type": "Equity"} for s in ("SPY", "QQQ", "F")]},
                                   {"name": "other", "watchlist-entries": []}], "sent": time.time()}
    wl, pf = hub.open("watchlist", front=True), hub.open("portfolio", front=True)
    assert wait(lambda: wl in hub.panels and pf in hub.panels and hub.panels[pf].parts.get("cols"))
    hub.push("account", {"op": "account", "ok": True, "balances": {"net-liquidating-value": "12345.67", "equity-buying-power": "2345.60"},
                         "positions": [{"symbol": "F", "instrument-type": "Equity", "quantity": "100", "quantity-direction": "Long", "average-open-price": "11.5", "multiplier": "1"}]})
    hub.quotes = {"SPY": {"last": "700.12", "prev-close": "695", "mark": "700.1"}, "F": {"last": "11.9", "prev-close": "12", "mark": "11.91"}}
    with browser_page(url) as page:
        assert wait(lambda: len(rows(page, wl)) == 4 and rows(page, wl)[1][1] == "700.12" and len(rows(page, pf)) >= 2 and rows(page, pf)[1][3] == "11.91")
        assert rows(page, wl) == [["symbol", "last", "%", "date"], ["SPY", "700.12", "+0.74%", "", "x"], ["QQQ", "-", "-", "", "x"], ["F", "11.90", "-0.83%", "", "x"]]
        assert page.evaluate(f"[...document.querySelectorAll('.panel[data-id=\"{wl}\"] .row:nth-child(2) > span')].map(c => c.className)")[2] == "up r"
        assert rows(page, pf)[:2] == [["symbol", "qty", "avg", "mark", "p/l"], ["F", "100", "11.50", "11.91", "+41.00"]]
        assert page.locator(f'.panel[data-id="{pf}"] .top .txt').inner_text() == "net 12345.67      bp 2345.60"
        heights = page.evaluate(f"[...document.querySelectorAll('.panel[data-id=\"{pf}\"] .sec')].map(s => s.getBoundingClientRect().height)")
        assert heights[1] == 54 and heights[0] == 420 - 24 - 4 - 20 - 9 - 4 - 9 - 54  # 3 rows of reminders at the bottom, the rest the positions'
        assert page.locator(f'.panel[data-id="{pf}"] .sec').nth(1).inner_text() == "no reminders"
        # taller than 14 cells, a new one: the positions stay as they are, the reminders take the rest (as trade's status)
        sizes = lambda: page.evaluate(f"[...document.querySelectorAll('.panel[data-id=\"{pf}\"] .sec')].map(s => s.getBoundingClientRect().height)")
        at = hub.widgets[pf].state["cell"][:2]
        hub.set_cell(pf, [*at, 6, 16])
        assert wait(lambda: sizes() == [heights[0], 54 + 60])
        hub.set_cell(pf, [*at, 6, 19])
        assert wait(lambda: sizes() == [heights[0], 54 + 150])
        # the least height: 6 cells hold 3 rows of positions and 3 of reminders
        hub.set_cell(pf, [*hub.widgets[pf].state["cell"][:2], 6, 6])
        assert wait(lambda: page.evaluate(f"[...document.querySelectorAll('.panel[data-id=\"{pf}\"] .sec')].map(s => s.getBoundingClientRect().height)") == [56, 54])
        # the list box, the symbol box grown into what is left, an x click deletes
        deleted = []
        hub.panels[wl].delete = lambda sym: deleted.append(sym)
        page.locator(f'.panel[data-id="{wl}"] .row:nth-child(3) .x').click()
        assert wait(lambda: deleted == ["QQQ"])
        d, s = box(page, f'.panel[data-id="{wl}"] .w-list'), box(page, f'.panel[data-id="{wl}"] .w-watch')
        px = hub.widgets[wl].state["cell"][0] * 49
        assert d[2] == 93 and s[0] == d[0] + d[2] + 4 and s[0] + s[2] == px + 245 - 8 and s[2] == 107  # (enclosures 4 px apart, 8 px from the panel's edge; the symbol box: 13 chars)
        assert not page.errors


def test_a_dropdown_drops_down_in_full_and_stays_on_the_page(served):
    hub, url = served
    wid = hub.open("orders", front=True)
    hub.set_cell(wid, [6, 2, 5, 8])  # 245 x 240 px at (294, 60)
    with browser_page(url) as page:
        page.wait_for_selector(f'.panel[data-id="{wid}"] .box')

        def drop(texts):
            return page.evaluate("""async ([wid, texts]) => {
                const u = await import('/ui.js'), p = document.querySelector(`.panel[data-id="${wid}"]`), a = p.querySelector('.box');
                const d = u.dropList(a, texts, () => {}), r = d.el.getBoundingClientRect(), b = p.getBoundingClientRect(), ar = a.getBoundingClientRect();
                d.close();
                return { left: r.left - b.left, top: r.top - ar.bottom, w: r.width, h: r.height, box: ar.left - b.left, pageRight: r.right, pageBottom: r.bottom };
            }""", [wid, texts])
        d = drop(["abc", "de"])  # as wide as its box at least, its left edge on the box's, right under it
        assert d["left"] == d["box"] and d["top"] == 2 and d["h"] == 2 * 18 + 2 and d["w"] == 149
        d = drop(["x" * 30] * 3)  # wider than the box, in full, past the panel's edge: its left on the box's (from the box's right edge less of it would be inside the panel)
        assert d["w"] == 32 * 7 + 2 and d["left"] == d["box"] and d["h"] == 3 * 18 + 2
        side = page.evaluate("""async wid => {  // a box at the panel's right edge: from its right edge, all of the list is inside
            const u = await import('/ui.js'), p = document.querySelector(`.panel[data-id="${wid}"]`), a = document.createElement('div');
            a.style.cssText = 'position: absolute; right: 4px; top: 60px; width: 60px; height: 24px';
            p.append(a);
            const d = u.dropList(a, ['x'.repeat(30)], () => {}), r = d.el.getBoundingClientRect(), ar = a.getBoundingClientRect();
            d.close(); a.remove();
            return [r.right - ar.right, r.width];
        }""", wid)
        assert side == [0, 32 * 7 + 2]
        d = drop(["x" * 60] * 3)  # wider than the panel: in full, from the box's left edge (as much inside either way)
        assert d["left"] == d["box"] and d["w"] == 62 * 7 + 2
        d = drop(["row"] * 60)  # longer than the page under the box: whole rows down to its bottom edge, the rest scrolls
        vh = page.evaluate("document.documentElement.clientHeight")
        assert d["top"] == 2 and (d["h"] - 2) % 18 == 0 and 4 <= vh - d["pageBottom"] < 4 + 18
        hub.set_cell(wid, [26, 2, 5, 8])  # at the page's right edge (1470 px): moved left to stay on it
        assert wait(lambda: drop(["x" * 60] * 3)["pageRight"] == page.evaluate("document.documentElement.clientWidth") - 4)


def test_text_selected_in_a_box_is_highlighted(served):
    hub, url = served
    wid = hub.open("orders", front=True)
    with browser_page(url) as page:
        inp = page.locator(f'.panel[data-id="{wid}"] .box input')
        inp.click()
        page.wait_for_timeout(50)  # (the box selects its text once focused: typing before that would be typed over)
        inp.type("AAPL")
        got = page.evaluate("""wid => { const i = document.querySelector(`.panel[data-id="${wid}"] .box input`); i.select();
            const s = getComputedStyle(i, '::selection'); return [i.selectionEnd - i.selectionStart, getComputedStyle(i).userSelect, s.backgroundColor, s.color]; }""", wid)
        assert got == [4, "text", "rgba(79, 79, 79, 0.99)", "rgb(255, 255, 255)"]


def test_the_page_scrolls_only_when_a_panel_lies_past_its_edge(served):
    hub, url = served
    wid = hub.open("orders", front=True)
    with browser_page(url) as page:
        page.wait_for_selector(f'.panel[data-id="{wid}"]')
        room = lambda: page.evaluate("[document.body.scrollWidth - document.body.clientWidth, document.body.scrollHeight - document.body.clientHeight, document.documentElement.scrollHeight - document.documentElement.clientHeight]")
        assert room() == [0, 0, 0]
        page.locator('.panel[data-id="0"] input').click()  # an open list hangs over nothing either
        assert room() == [0, 0, 0]
        page.mouse.wheel(0, 300)
        assert page.evaluate("[scrollY, document.body.scrollTop]") == [0, 0]
        hub.set_cell(wid, [6, 20, 5, 15])  # down past the bottom edge (800 px): now it scrolls, that far
        assert wait(lambda: room() == [0, 35 * 30 - 800, 0])


def test_a_selection_stays_in_the_message_section_it_started_in(served):
    """Dragged on from the controller's board over another window: that window's message section and its boxes aren't selected too."""
    hub, url = served
    wid = hub.open("orders")
    hub.set_cell(wid, [8, 0, 5, 14])
    hub.unsure["u"] = "sent, outcome unknown: buy 1 F: check orders"
    with browser_page(url) as page:
        a = '.panel[data-id="0"] .board'
        assert wait(lambda: page.locator(a).count() and "check orders" in page.locator(a).inner_text())
        # (another message section, as trade's status: a board of its own, to the right; and a box with text in it)
        page.evaluate("""() => { const d = document.createElement('div'); d.className = 'board'; d.id = 'other'; d.textContent = 'no order status';
                                 d.style.cssText = 'position: fixed; inset: auto; left: 700px; top: 200px; width: 200px; height: 18px;'; document.body.append(d); }""")
        inp = page.locator(f'.panel[data-id="{wid}"] .box input')
        inp.evaluate("e => { e.value = 'SPY'; }")
        ax, ay, _, _ = box(page, a)
        page.mouse.move(ax + 6, ay + 9)
        page.mouse.down()
        page.mouse.move(ax + 200, ay + 9, steps=8)
        # while it is being made (and until the next press): nothing else can be selected, so a drag on over other windows takes nothing of theirs
        assert page.evaluate("[getComputedStyle(document.querySelector('#other')).userSelect, getComputedStyle(document.querySelector('.panel[data-id=\"%d\"] .box input')).userSelect]" % wid) == ["none", "none"]
        assert page.evaluate(f"getComputedStyle(document.querySelector('{a}')).userSelect") == "text"
        page.mouse.up()
        assert "sent, outcome" in page.evaluate("getSelection().toString()")
        assert page.evaluate("[getComputedStyle(document.querySelector('#other')).userSelect, getComputedStyle(document.querySelector('.panel[data-id=\"%d\"] .box input')).userSelect]" % wid) == ["none", "none"]
        page.mouse.move(706, 209)  # the next press, in the other one: its own text, selectable again
        page.mouse.down()
        page.mouse.move(890, 209, steps=8)
        page.mouse.up()
        assert page.evaluate("getSelection().toString().trim()") == "no order status"
        inp.click()  # anywhere else: everything as before
        assert page.evaluate("document.body.classList.contains('picking')") is False and inp.evaluate("e => getComputedStyle(e).userSelect") == "text"


def test_a_changed_page_file_reloads_the_open_pages(served, monkeypatch, tmp_path):
    """Page files copied over a running server (no restart): once the copy is done (two looks a second apart the same), every open page loads itself again."""
    import shutil
    from kurumi_trade.web import server
    hub, url = served
    static = tmp_path / "static"
    shutil.copytree(server.STATIC, static)
    monkeypatch.setattr(server, "STATIC", static)
    hub.static_seen = hub.static_new = server.static_mark()

    def mine(page):
        try:
            return page.evaluate("[window.mine, !!document.querySelector('.panel')]")
        except Exception:  # (loading itself again just now)
            return None
    with browser_page(url) as page:
        page.evaluate("window.mine = 1")
        time.sleep(2.5)  # the server looks every second
        assert mine(page) == [1, True]  # nothing changed: nothing happens
        hub.check_static()
        (static / "app.css").write_text((static / "app.css").read_text() + "\n/* changed */\n")
        assert hub.check_static() is None and hub.static_seen != server.static_mark()  # seen changed: not told yet (the copy may still be going on)
        assert wait(lambda: mine(page) == [None, True], 5)  # the same at the next look: the page loads itself again
        assert "/* changed */" in page.evaluate("fetch('/app.css').then(r => r.text())")


def test_the_grid_has_its_coordinates_while_unlocked(served):
    hub, url = served
    with browser_page(url) as page:  # 1470 x 800: 30 columns, 27 rows (the last ones cut)
        got = page.evaluate("[...document.querySelectorAll('#coords > span')].map(s => [s.textContent, s.offsetLeft, s.offsetTop])")
        assert len(got) == 30 * 27 and got[:2] == [["1,1", 4, 2], ["2,1", 53, 2]] and got[30] == ["1,2", 4, 32] and got[-1] == ["30,27", 29 * 49 + 4, 26 * 30 + 2]
        hub.set_locked(True)
        assert wait(lambda: page.evaluate("getComputedStyle(document.getElementById('coords')).display") == "none")


def test_symbol_search_lists_a_table_of_set_columns(served, monkeypatch):
    """Symbol 7 at least (never cut), description 22 (the longest option in words; a longer name cut with "…"), kind 6, 2 chars apart: one width for every list but those with options, whose symbols widen it."""
    from kurumi_trade.panels import symbols

    def line(sym, desc, kind, ws=7):
        return f"{sym:<{ws}}  {desc:<22}  {kind:<6}"
    width = lambda ws: (ws + 2 + 22 + 2 + 6 + 2) * 7 + 2  # (a char before and after the text, the list's border)
    shown = lambda page: page.evaluate("[...document.querySelectorAll('.drop > div')].map(d => d.textContent)")
    long = "Apple Inc. - Common Stock, a long description that is cut"
    monkeypatch.setattr(symbols, "search", lambda q: [{"symbol": "AAPL", "description": long, "kind": "stock"},
                                                       {"symbol": "/NDOWH7", "description": "/NDOW 03/19", "kind": "future"}])
    hub, url = served
    wid = hub.open("orders", front=True)
    with browser_page(url) as page:
        for col in (6, 25):  # in the middle of the page, and against its right edge (30 columns): the same list, moved left to stay on the page
            hub.set_cell(wid, [col, 2, 5, 8])
            assert wait(lambda: box(page, f'.panel[data-id="{wid}"]')[0] == col * 49)
            inp = page.locator(f'.panel[data-id="{wid}"] .box input')
            inp.click()
            page.wait_for_timeout(50)
            inp.fill("")
            inp.type("aap")
            page.wait_for_selector(".drop")
            x, y, w, hh = box(page, ".drop")
            assert shown(page) == [line("AAPL", long[:21] + "…", "stock"), line("/NDOWH7", "/NDOW 03/19", "future")]  # the name cut to the column, the longest futures contract in full
            assert w == width(7) == 289 and page.locator(".drop span").count() == 0
            assert x == (col * 49 + 33 if col == 6 else 1470 - 4 - w)
            inp.press("Escape")
            page.locator(f'.panel[data-id="{wid}"] > .bar').click()
        monkeypatch.setattr(symbols, "search", lambda q: [{"symbol": "F", "description": "Ford", "kind": "stock"}])  # a short row: as wide as any
        inp.click()
        page.wait_for_timeout(50)
        inp.fill("")
        inp.type("f")
        assert wait(lambda: shown(page) == [line("F", "Ford", "stock")]) and box(page, ".drop")[2] == width(7)
        # options: the symbol as wide as the longest of them (a futures option's too); the longest in words fills the description
        monkeypatch.setattr(symbols, "search", lambda q: [{"symbol": ".SPY261221C727", "description": "SPY 12/21 call 727", "kind": "option"}])
        inp.fill("")
        inp.type(".spy")
        assert wait(lambda: shown(page) == [line(".SPY261221C727", "SPY 12/21 call 727", "option", 14)]) and box(page, ".drop")[2] == width(14)
        monkeypatch.setattr(symbols, "search", lambda q: [{"symbol": ".MELI261224C1447.5", "description": "MELI 12/24 call 1447.5", "kind": "option"},
                                                           {"symbol": "./ESZ6 EW2Z6 261211C6040", "description": "/ESZ6 12/11 call 6040", "kind": "option"}])
        inp.fill("")
        inp.type(".meli")
        want = [line(".MELI261224C1447.5", "MELI 12/24 call 1447.5", "option", 24), line("./ESZ6 EW2Z6 261211C6040", "/ESZ6 12/11 call 6040", "option", 24)]
        assert wait(lambda: shown(page) == want) and box(page, ".drop")[2] == width(24)


def test_enter_takes_what_was_typed_while_the_suggestions_are_an_earlier_texts(served, monkeypatch):
    """RVX typed over the list for "RV" and Enter at once: RVX, not that list's top row (RVMD)."""
    from kurumi_trade.panels import symbols
    slow, asked = {"s": 0.0}, []

    def search(q):
        time.sleep(slow["s"])
        asked.append(q)
        return [{"symbol": "RVMD", "description": "Revolution Medicines", "kind": "stock"}] if q.upper() == "RV" else [{"symbol": "RVX", "description": "RVX", "kind": "index"}]
    monkeypatch.setattr(symbols, "search", search)
    hub, url = served
    wid = hub.open("orders", front=True)
    with browser_page(url) as page:
        inp = page.locator(f'.panel[data-id="{wid}"] .box input')
        inp.click()
        page.wait_for_timeout(50)  # (a focused box selects its text a moment later: a key typed before that is typed over)
        inp.fill("")
        inp.type("rv")
        assert wait(lambda: [t.split() for t in page.locator(".drop > div").all_inner_texts()] == [["RVMD", "Revolution", "Medicines", "stock"]]), (asked, page.locator(".drop > div").all_inner_texts())
        slow["s"] = 1.0  # the next search answers late
        inp.type("x")
        inp.press("Enter")
        assert inp.input_value() == "RVX"  # (the orders filter: what was picked stands in its box)
        slow["s"] = 0.0  # the list for the text in the box: its top row, as before
        inp.click()
        inp.fill("")
        inp.type("rv")
        assert wait(lambda: [t.split() for t in page.locator(".drop > div").all_inner_texts()] == [["RVMD", "Revolution", "Medicines", "stock"]])
        inp.press("Enter")
        assert inp.input_value() == "RVMD"


def test_an_option_being_typed_lists_the_options_it_could_become(monkeypatch):
    from datetime import datetime, timezone
    from decimal import Decimal
    from kurumi_trade.panels import symbols

    def occ(root, d, cp, k):
        return f"{root:<6}{d}{cp}{int(k * 1000):08d}"

    def exp(d, root, ks):
        return {"date": f"20{d[:2]}-{d[2:4]}-{d[4:]}", "root": root, "underlying": "SPX", "underlying_type": "Index", "stops": None, "settlement": "PM",
                "strikes": [{"strike": Decimal(k), "call": occ(root, d, "C", k), "put": occ(root, d, "P", k)} for k in ks]}

    chains = {"SPX": {"expirations": [exp("261217", "SPXW", [7200]), exp("261218", "SPXW", [7000, 7100, 7200, 7300]), exp("261221", "SPX", [7000, 7200, 7400])]}}
    now = datetime(2026, 12, 18, 15, 0, tzinfo=timezone.utc)  # 10:00 ET on 12/18: the 12/17 options, still listed, have expired
    real = symbols.options
    monkeypatch.setattr(symbols, "options", lambda q, **k: real(q, **{"now": now, **k}))

    def chain(u):
        if u not in chains:
            raise LookupError(u)
        return chains[u]

    monkeypatch.setattr(symbols.orders, "chain", chain)
    monkeypatch.setattr(symbols.orders, "last_price", lambda sym, kind: Decimal("7190"))
    syms = lambda q, **k: [it["symbol"] for it in symbols.search(q, **k)] if not k else [it["symbol"] for it in symbols.options(q, **k)]
    # the root alone: the nearest expiration of that root, at the money first, the call then the put
    assert syms(".spxw", limit=4) == [".SPXW261218C7200", ".SPXW261218P7200", ".SPXW261218C7100", ".SPXW261218P7100"]
    assert syms(".SPX26", limit=3) == [".SPX261221C7200", ".SPX261221P7200", ".SPX261221C7000"]  # (.SPXW... doesn't start with it)
    assert syms(".SPXW261218P7") == [".SPXW261218P7200", ".SPXW261218P7100", ".SPXW261218P7300", ".SPXW261218P7000"]  # the side and the strike typed so far
    assert syms(".SPXW261218C73") == [".SPXW261218C7300"]
    assert symbols.search(".SPXW261218C73") == [{"symbol": ".SPXW261218C7300", "description": "SPXW 12/18 call 7300", "kind": "option"}]
    assert syms(".ZZZ") == [] and syms(".SPXW27") == []  # no chain; none listed
    monkeypatch.setattr(symbols.orders, "last_price", lambda sym, kind: None)  # no last price (an index overnight): from the middle strike
    assert syms(".SPX2612", limit=2) == [".SPX261221C7200", ".SPX261221P7200"]


def test_the_page_loads_itself_again_when_the_server_was_restarted(served, monkeypatch):
    from kurumi_trade.web import server
    hub, url = served
    with browser_page(url) as page:
        page.evaluate("window.mark = 1")  # (gone when the page loads again)
        drop = lambda: [b.close() for b in list(hub.browsers)]
        drop()                            # the connection lost, the same server back: the page goes on
        assert wait(lambda: len(hub.browsers) == 1, 5) and page.evaluate("window.mark") == 1
        monkeypatch.setattr(server, "RUN", server.RUN + "x")  # another run of the server
        drop()

        def loaded_again():
            try:
                return page.evaluate("window.mark === undefined && !!document.querySelector('.panel')")
            except Exception:  # (while it navigates)
                return False
        assert wait(loaded_again, 8)
