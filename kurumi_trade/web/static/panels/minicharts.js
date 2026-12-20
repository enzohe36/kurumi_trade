// Mini charts: the list box; a block per symbol of the list (symbol, last and % at the left of a line of its 5m bars over the last 6 h, with its band), as many per row as fit, scrolled a row of blocks at a time; a block acts as a watchlist row (panels/minicharts.py: it decides everything drawn, in data coordinates; here they are mapped to the block's size).
import { View } from '../view.js';
import { h, clip, carry, scrollRows, Dropdown, CW, RH, PAD } from '../ui.js';

const color = name => getComputedStyle(document.documentElement).getPropertyValue('--' + name).trim();

export default class MiniCharts extends View {
  static css = true;

  constructor(win) {
    super(win);
    this.dd = new Dropdown(this.left, 'w-list', v => this.send('list', { name: v }), 'watchlist');
    this.el = h('div', 'mc');
    this.main.append(this.el);
    this.note = h('div', 'tbl');     // the placeholder in place of the blocks
    this.word = h('div', 'empty');
    this.note.append(this.word);
    this.view = null; this.list = undefined;
    this.b = {}; this.l = {};        // symbol -> its `b:` part (texts, the line's color, last point and scale), its `l:` part (the window, the line, the cone)
    this.blocks = new Map();         // symbol -> its block on screen
    this.pos = 0; this.top = 0; this.due = false;
    this.el.addEventListener('wheel', e => { if (!e.deltaY) return; e.preventDefault(); this.pos += e.deltaY; this.draw(); }, { passive: false });
  }

  part(name, v) {
    if (name === 'lists') {
      if (v.list !== this.list) { this.list = v.list; this.pos = this.top = 0; }
      this.dd.set({ choices: v.names.map(n => [n, n]), value: v.list });
    } else if (name === 'view') this.view = v;
    else if (name.startsWith('b:') || name.startsWith('l:')) {
      const of = name[0] === 'b' ? this.b : this.l, sym = name.slice(2);
      if (v == null) delete of[sym]; else of[sym] = v;
    } else return;
    if (this.due) return;  // (a quote read changes many parts: one draw for all of them)
    this.due = true;
    requestAnimationFrame(() => { this.due = false; this.draw(); });
  }

  resize() { this.draw(); }

  // (blocks per row, chart width) for a main section w wide
  layout(w) {
    const v = this.view, avail = w - 2 * PAD, side = (v.gap + v.chars) * CW, gap = v.between * CW;
    const n = Math.max(1, Math.floor((avail + gap) / (v.min + side + gap)));
    return [n, Math.max(1, (avail - (n - 1) * gap) / n - side)];
  }

  draw() {
    const v = this.view, w = this.main.clientWidth, hh = this.main.clientHeight;
    if (!v || !w) return;
    if (v.word) {
      for (const blk of this.blocks.values()) blk.el.remove();
      this.blocks.clear();
      this.pos = this.top = 0;
      this.word.textContent = v.word;
      this.el.append(this.note);
      return;
    }
    this.note.remove();
    const [n, cw] = this.layout(w), bh = v.lines * RH, rowH = bh + Math.floor(RH / 2);  // a row of blocks and the space under it
    [this.pos, this.top] = scrollRows(this.pos, rowH, Math.ceil(v.order.length / n) * rowH, hh, this.top);
    const side = (v.gap + v.chars) * CW, blockW = cw + side, pad = CW / 2;  // (the hover background reaches a little past the block)
    const shown = new Set();
    v.order.forEach((sym, k) => {
      const y = Math.floor(k / n) * rowH - this.top, b = this.b[sym];
      if (!b || y + bh < 0 || y > hh) return;
      shown.add(sym);
      const x = PAD + (k % n) * (blockW + v.between * CW);
      let blk = this.blocks.get(sym);
      if (!blk) this.blocks.set(sym, blk = this.block(sym));
      const s = blk.el.style;
      s.left = x - pad + 'px'; s.top = y + 'px'; s.width = blockW + 2 * pad + 'px'; s.height = bh + 'px';
      blk.text.style.width = v.chars * CW + 'px';
      const root = b.c[1] !== '';  // a root: /NNQ, then Z6 dim
      blk.name.textContent = root ? b.c[0] : clip(b.c[0], v.chars);
      blk.tail.textContent = b.c[1];
      blk.last.textContent = clip(b.c[2], v.chars); blk.last.className = 'r ' + b.fg[0];
      blk.pct.textContent = clip(b.c[3], v.chars); blk.pct.className = 'r ' + b.fg[1];
      this.paint(blk, b, this.l[sym], pad + side, cw, bh);
    });
    for (const [sym, blk] of this.blocks) if (!shown.has(sym)) { blk.el.remove(); this.blocks.delete(sym); }
  }

  block(sym) {
    const el = h('div', 'mc-b'), text = h('div', 'mc-t'), first = h('div');
    const blk = { el, text, name: h('span', 'fg'), tail: h('span', 'dim'), last: h('div', 'r'), pct: h('div', 'r'), cv: h('canvas'), word: h('div', 'mc-w'), on: false, drawn: [] };
    first.append(blk.name, blk.tail);
    text.append(first, blk.last, blk.pct);
    el.append(text, blk.cv, blk.word);
    el.dataset.k = sym;
    el.addEventListener('pointerdown', e => carry(e, this.b[sym]?.s, () => this.send('row', { k: sym }), { onDrop: (s, to) => this.drop(s, to) }));
    const hover = on => { blk.on = on; this.blocks.get(sym) === blk && this.draw(); };  // (a gray line brightens with the texts)
    el.addEventListener('pointerenter', () => hover(true));
    el.addEventListener('pointerleave', () => hover(false));
    this.el.append(el);
    return blk;
  }

  // The chart of a block, at x in it, cw x bh px: the band (its two lines, the gaps' edges) under the line; time from the window's start to its now across the width, the scale's low to high from 2 px above the bottom to 2 px under the top; no line: the word in its place, centered.
  paint(blk, b, l, x, cw, bh) {
    const dpr = window.devicePixelRatio || 1, cv = blk.cv;
    const was = blk.drawn, now = [b, l, x, cw, bh, dpr, blk.on];
    if (now.every((v, i) => v === was[i])) return;
    blk.drawn = now;
    cv.style.left = x + 'px'; cv.style.width = cw + 'px'; cv.style.height = bh + 'px';
    const W = Math.max(1, Math.round(cw * dpr)), H = Math.max(1, Math.round(bh * dpr));
    if (cv.width !== W || cv.height !== H) { cv.width = W; cv.height = H; }
    const g = cv.getContext('2d');
    g.setTransform(1, 0, 0, 1, 0, 0);
    g.clearRect(0, 0, W, H);
    const s = blk.word.style;
    s.left = x + 'px'; s.width = cw + 'px'; s.lineHeight = bh + 'px';
    blk.word.textContent = b.word || '';
    if (!b.line || !l) return;
    g.setTransform(W / cw, 0, 0, H / bh, 0, 0);
    const span = l.now - l.start, top = 2, bot = bh - 2;
    const sy = H / bh, row = y => (Math.floor(y * sy) + 0.5) / sy;  // on the middle of a pixel row: a flat stretch is one sharp row, not two half-lit ones
    const px = t => Math.min(cw, t / span * cw), py = p => row(b.hi === b.lo ? bh / 2 : bot - (p - b.lo) / (b.hi - b.lo) * (bot - top));
    g.lineWidth = 1; g.lineJoin = 'round';
    const stroke = (pts, fg) => {  // pts: [x, y, ...]
      if (pts.length < 4) return;
      g.beginPath();
      g.moveTo(pts[0], pts[1]);
      for (let i = 2; i < pts.length; i += 2) g.lineTo(pts[i], pts[i + 1]);
      g.strokeStyle = fg;
      g.stroke();
    };
    // the band: its two lines over each stretch of trading hours; nothing through a gap, a vertical line where one starts and where it ends
    const col = xx => (Math.min(Math.floor(xx * W / cw), W - 1) + 0.5) * cw / W;  // (on the middle of a pixel column)
    for (const t of l.cone ? l.cone.marks : []) stroke([col(px(t)), 0, col(px(t)), bh], color('edge'));  // (the color of a panel's edge: quieter than the band's lines)
    for (const seg of l.cone ? l.cone.segs : []) for (const i of [1, 2]) {
      const pts = [];
      for (let k = 0; k < seg.length; k += 3) pts.push(px(seg[k]), py(seg[k + i]));
      stroke(pts, color('dim'));
    }
    const fg = color(b.line === 'fg' && blk.on ? 'hi' : b.line);
    l.segs.forEach((seg, k) => {
      const pts = [];
      for (let i = 0; i < seg.length; i += 2) pts.push(px(seg[i]), py(seg[i + 1]));
      if (k === l.segs.length - 1) pts.push(px(b.end[0] - l.start), py(b.end[1]));  // the last point: what a trade moves
      stroke(pts, fg);
    });
  }
}
