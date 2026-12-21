// Trade: the order form (panels/trade.py). Names left, value boxes right; under a rule the status section, the last order's messages. The panel keeps the form (what each type grays out and empties, the dim values, the effects in buy / sell) and places the orders; this draws it from its parts and sends every change: a button clicked, a box's text as it is typed.
import { View } from '../view.js';
import { h, clip, entry, setEnabled, Dropdown, Buttons, note, CW } from '../ui.js';

const GAP = 1;            // px between the buttons of a value row (bid / mid / ask, pos / avail): hover areas, as trade.css
const SEEN_GAP = 4;       // px between visible things sharing a row (two boxes, buy / sell), as trade.css
const NAME = 6 * CW;      // the name column: the longest name ("price") and a char to the boxes
const INSET = 8;          // the form's text from the panel's edge each side (the body's padding and the form's)
const COLS = 5;           // a new panel's width in cells: the least
const LONG = 25 * CW + 4; // the long box (app.css .w-long): the value boxes' full width

function clock(t) {
  const d = new Date(t * 1000), p = n => String(n).padStart(2, '0');
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

export default class Trade extends View {
  static css = true;

  constructor(win) {
    super(win);
    this.body.classList.add('trade');
    this.box('box');
    this.setButtons([[{ id: 'reset', text: 'reset', shrink: 3 }]], () => this.send('reset', {}));
    this.conf = null; this.f = null; this.rows = {}; this.fields = {}; this.cellsEl = {}; this.typeEl = {};
    this.quoteChars = 8; this.pad = 0;
    const split = h('div', 'split');
    this.form = h('div', 'tform');
    this.statusSec = h('div', 'tstatus');
    this.status = h('div', 'board');
    this.statusSec.append(this.status);
    split.append(this.form, h('div', 'rule2'), this.statusSec);
    this.form.addEventListener('mousedown', e => { if (e.target.closest('.btn, .side')) e.preventDefault(); });  // a button click leaves the keyboard where it is (a box being typed in)
    this.main.append(split);

    const row = (name, text) => {
      const r = h('div', 'trow'), lab = h('div', 'tname', text), cell = h('div', 'tcell');
      r.dataset.row = name;
      r.append(lab, cell);
      this.form.append(r);
      this.rows[name] = { r, lab, cell };
      queueMicrotask(() => this.cellRo.observe(cell));
      return cell;
    };
    // a row of buttons of one text each, together as wide as the boxes, one width, GAP apart, text centered
    const valueButtons = (cell, keys, onClick) => keys.map(k => {
      const b = h('div', 'btn', k);
      b.dataset.k = k;
      b.addEventListener('click', () => { if (!b.classList.contains('off')) onClick(k); });
      cell.append(b);
      return b;
    });
    // a box the user types in: every change of its text goes to the panel; Enter: done with the box. steps: - + inside it at its right end
    const valueBox = (cell, f, steps = false) => {
      const e = entry(cell, 'fill');
      e.input.dataset.f = f;
      e.input.addEventListener('input', () => this.send('input', { f, text: e.input.value }));
      e.input.addEventListener('keydown', ev => { if (ev.key === 'Enter') { ev.preventDefault(); e.input.blur(); } });
      if (steps) {
        const s = h('div', 'steps');
        e.steps = [['-', -1], ['+', 1]].map(([t, d]) => {
          const b = h('div', 'btn', t);
          b.dataset.step = `${f}${t}`;
          b.addEventListener('click', () => { if (!b.classList.contains('off')) this.send('step', { f, d }); });
          s.append(b);
          return b;
        });
        e.box.append(s);
      }
      this.fields[f] = e;
      return e;
    };

    this.typeCell = row('type', 'type');  // (its buttons: the conf part)
    this.cellRo = new ResizeObserver(() => this.even());  // (a cell's width changes with the panel's and with the value column's steps: its buttons' shares follow)
    for (const b of valueButtons(row('quote', ''), ['bid', 'mid', 'ask'], k => this.send('use', { k }))) this.cellsEl[b.dataset.k] = b;
    valueBox(row('price', 'price'), 'price', true);
    valueBox(row('stop', 'stop'), 'stop', true);
    for (const b of valueButtons(row('shares', ''), ['pos', 'avail'], k => this.send('use', { k }))) this.cellsEl[b.dataset.k] = b;
    valueBox(row('qty', 'qty'), 'qty', true);
    // a pick goes to the panel, and the box shows what the panel says (it may refuse)
    this.tif = new Dropdown(row('tif', 'time'), 'fill', v => { this.send('tif', { v }); this.draw(); });
    this.sess = new Dropdown(row('session', 'sess'), 'fill', v => { this.send('sess', { v }); this.draw(); });
    valueBox(row('after', 'after'), 'after');
    this.cond = this.box('if', { parent: row('if', 'if') });
    const last = row('last', 'last');
    for (const cmp of ['gte', 'lte']) {  // ≥ / ≤ fixed inside its box, before the price
      const e = valueBox(last, cmp);
      e.prefix = h('div', 'pre');
      e.prefix.addEventListener('pointerdown', ev => { if (!e.input.disabled) { ev.preventDefault(); e.input.focus(); } });
      e.box.prepend(e.prefix);
    }
    // buy / sell: filled, together as wide as the boxes above, each with its buying power effect under its name
    this.sides = {};
    this.sideCell = row('sides', '');
    this.rows.sides.r.classList.add('sides');
    for (const side of ['buy', 'sell']) {
      const b = h('div', 'side ' + side), sub = h('div', 'sub', '-');
      b.dataset.side = side;
      b.append(h('div', null, side), sub);
      b.addEventListener('click', () => { if (!b.classList.contains('off')) this.send('place', { side }); });
      this.sideCell.append(b);
      this.sides[side] = { b, sub };
    }
  }

  // a refused buy / sell click: under the buttons
  onEmit(m) {
    if (m.name === 'note' && m.at === 'side') note(this.sideCell, m.text);
    else super.onEmit(m);
  }

  part(name, v) {
    if (name === 'conf') {
      this.conf = v;
      this.typeCell.textContent = '';
      this.typeEl = {};
      for (const [t, code] of v.types) {
        const b = h('div', 'btn', code);
        b.dataset.type = code;
        b.addEventListener('click', () => { if (!b.classList.contains('off')) this.send('type', { t }); });
        this.typeCell.append(b);
        this.typeEl[t] = b;
      }
      this.tif.set({ choices: v.tifs });
      this.sess.set({ choices: v.sessions });
      for (const cmp of ['gte', 'lte']) this.fields[cmp].prefix.textContent = v.cmp[cmp];
      this.resize();
    } else if (name === 'form') { this.f = v; this.resize(); } else if (name === 'msgs') this.drawMsgs(v);
  }

  // The form from its part. A box the user is typing in keeps its text, unless the panel itself changed it (its revision moved: a stepper, a bid / mid / ask click, a type switch emptying it, a reset, an orders row).
  draw() {
    const F = this.f;
    if (!F || !this.conf) return;
    for (const [t, b] of Object.entries(this.typeEl)) {
      b.classList.toggle('sel', F.type === t);
      b.classList.toggle('off', F.type == null);
    }
    for (const [name, on] of Object.entries(F.rows)) this.rows[name]?.lab.classList.toggle('off', !on);
    for (const k of ['bid', 'mid', 'ask']) this.cellsEl[k].classList.toggle('off', F.old);
    for (const [f, e] of Object.entries(this.fields)) {
      const v = F.f[f];
      if ((document.activeElement !== e.input || v.rev !== e.rev) && e.input.value !== v.text) e.input.value = v.text;
      e.rev = v.rev;
      if (e.input.placeholder !== v.hint) e.input.placeholder = v.hint;
      if (e.input.disabled === v.on) setEnabled(e, v.on);
      for (const b of e.steps || []) b.classList.toggle('off', !v.on);
    }
    if (this.cond.input.disabled === F.rows.if) setEnabled(this.cond, F.rows.if);  // (stp, stl: no condition)
    this.tif.set({ value: F.tif.value, demo: F.tif.demo });
    this.sess.set({ value: F.sess.value, demo: F.sess.demo, off: F.sess.off, enabled: F.rows.session });
    for (const [side, s] of Object.entries(this.sides)) {
      s.b.classList.toggle('off', F.busy);
      s.sub.classList.toggle('dim', F.bp[side].dim);
    }
    this.fitCells();
  }

  // Width (px) of a value row whose closest texts are `space` chars apart: one button width per row (the top row's button rule), gap px between the buttons.
  static rowWidth(chars, space, gap = GAP) {
    return chars.length * Buttons.clusterWidth(chars, gap, space * CW) + (chars.length - 1) * gap;
  }

  // The value column for the panel's width: its width in a least wide panel, and 3 chars more (bid / mid / ask a char each) per 3 chars of panel width past it, up to quote_max chars each; past that (and between steps) the extra is empty space at the right. Never narrower than the other value rows in full (the long box; pos / avail and buy / sell 2 chars between texts: a long quantity).
  stepWidth() {
    const c = this.conf, F = this.f, w = this.body.clientWidth;
    if (!c || !F || !w) return;
    const base = 2 * INSET + NAME;  // the panel less the value column
    const col0 = COLS * c.cell_px - base;
    const k = Math.max(0, Math.min(c.quote_max - c.quote_chars, Math.floor((w - base - col0 + 0.01) / (3 * CW))));
    const full = Math.max(LONG, Trade.rowWidth([Math.max(F.cells.pos.length, 4 + c.qty_chars), Math.max(F.cells.avail.length, 6 + c.qty_chars)], 2), Trade.rowWidth([3, 4], 2, SEEN_GAP));
    const cap = base + Math.max(col0 + 3 * CW * k, full);
    const pad = Math.max(0, Math.round(w - cap));
    this.quoteChars = c.quote_chars + k;
    if (pad !== this.pad) {
      this.pad = pad;
      for (const el of [this.top, this.top.nextElementSibling, this.main]) el.style.marginRight = pad + 'px';
      this.fitTop();
    }
  }

  // The bid / mid / ask and pos / avail texts, centered in their buttons; one that doesn't fit is cut with "…". bid / mid / ask: quoteChars each at most; pos / avail: also kept at least 1 char from the neighboring text. buy / sell's effects: at least PAD_MIN in.
  fitCells() {
    const F = this.f;
    for (const keys of [['bid', 'mid', 'ask'], ['pos', 'avail']]) {
      keys.forEach((k, i) => {
        const b = this.cellsEl[k], w = b.clientWidth;
        let text = keys.length === 3 ? clip(F.cells[k], this.quoteChars) : F.cells[k];
        if (w > 1) {
          let n = Math.floor((w + 0.01) / CW);
          if (keys.length === 2) for (const j of [i - 1, i + 1]) if (j >= 0 && j < keys.length) n = Math.min(n, Math.floor(2 * (w + GAP - CW) / CW) - F.cells[keys[j]].length);
          text = clip(text, Math.max(1, n));
        }
        if (b.textContent !== text) b.textContent = text;
      });
    }
    for (const [side, s] of Object.entries(this.sides)) {
      const w = s.b.clientWidth, text = w > 1 ? clip(F.bp[side].text, Math.max(1, Math.floor((w - 2 * Buttons.PAD_MIN) / CW))) : F.bp[side].text;
      if (s.sub.textContent !== text) s.sub.textContent = text;
    }
  }

  // A value cell's buttons (or its two boxes, or buy / sell) share its width in whole px: equal, the px left over one each to the first ones.
  even() {
    for (const { cell } of Object.values(this.rows)) {
      const kids = [...cell.children];
      if (kids.length < 2) continue;
      const gaps = kids.slice(1).reduce((a, k) => a + (k.classList.contains('btn') ? GAP : SEEN_GAP), 0);
      const room = cell.clientWidth - gaps, base = Math.floor(room / kids.length), over = room - base * kids.length;
      kids.forEach((k, i) => { k.style.flex = `0 0 ${base + (i < over ? 1 : 0)}px`; });
    }
  }

  resize() {
    this.stepWidth();
    this.even();
    this.draw();
  }

  // The last order's messages, as the controller's board: "HH:MM:SS text" lines (a wrapped line continues under the text), the newest in view; text to select and copy.
  drawMsgs(v) {
    const el = this.status;
    el.textContent = '';
    if (!v.lines.length) el.append(h('div', 'dim', v.empty));
    for (const l of v.lines) el.append(h('div', 'line ' + l.fg, `${clock(l.t)} ${l.text}`));
    el.scrollTop = el.scrollHeight;
  }
}

