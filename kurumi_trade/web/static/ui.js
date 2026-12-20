// Shared parts of the page: columns, lists, boxes, buttons, dropdowns, notes, dragging a symbol. One look and one behavior for every panel (CLAUDE.md, Style).

export const RH = 18;          // px: a list row
export const PAD = 4;          // px left and right of a list's text inside the panel body (text 8 px from the panel's edge)
export const GAP_MAX = 3, LEVELS = ['gap', 'price', 'symbol', 'other'];
export const CW = 7;           // px: a char. The font's own width (7.2 px or so, by font) is evened out to this by letter spacing (measure), so text lines up on whole px, the same in every browser

export function measure() {
  const m = h('span', null, '0'.repeat(100));
  m.id = 'measure';
  document.body.append(m);
  m.style.letterSpacing = '0px';
  const own = m.getBoundingClientRect().width / 100;
  m.remove();
  document.documentElement.style.setProperty('--ls', (CW - own) + 'px');
}

export function h(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}

export const pop = () => document.getElementById('pop');

export function clip(text, width) {
  text = String(text ?? '');
  return text.length <= width ? text : text.slice(0, Math.max(0, width - 1)) + '…';
}

// Column widths (chars) within avail: the full widths if they fit, else all scaled by one factor, none below its minimum.
export function fit(natural, mins, avail) {
  mins = natural.map((n, i) => Math.min(n, mins[i]));
  const sum = a => a.reduce((x, y) => x + y, 0);
  if (sum(natural) <= avail) return [...natural];
  const atMin = new Set();
  let free, f;
  for (;;) {
    free = natural.map((_, i) => i).filter(i => !atMin.has(i));
    const room = avail - sum([...atMin].map(i => mins[i]));
    f = free.length ? Math.max(0, room / sum(free.map(i => natural[i]))) : 0;
    const low = free.filter(i => natural[i] * f < mins[i]);
    if (!low.length) break;
    low.forEach(i => atMin.add(i));
  }
  const w = natural.map((n, i) => atMin.has(i) ? mins[i] : Math.floor(n * f));
  const spare = avail - sum(w);
  free.sort((a, b) => (natural[b] * f % 1) - (natural[a] * f % 1)).slice(0, Math.max(0, spare)).forEach(i => w[i]++);
  return w;
}

// [widths, gap]: from start (gap 1), a char per level (all gaps, all price columns, the symbol, all others; columns at their max left out), cycling; a level that doesn't fit in full stops it. Narrower than start: the columns shrink toward mins, gap 1.
export function columns(start, kinds, maxes, avail, gaps, mins) {
  const w = [...start];
  let gap = 1, extra = avail - w.reduce((a, b) => a + b, 0) - gaps * gap;
  if (extra < 0) return [fit(start, mins || start, avail - gaps), 1];
  for (;;) {
    let grew = false;
    for (const level of LEVELS) {
      let idx = [], grow;
      if (level === 'gap') grow = gap < GAP_MAX ? gaps : 0;
      else {
        idx = kinds.map((k, i) => i).filter(i => kinds[i] === level && w[i] < maxes[i]);
        grow = idx.length;
      }
      if (!grow) continue;
      if (grow > extra) return [w, gap];
      extra -= grow;
      grew = true;
      if (level === 'gap') gap++;
      else idx.forEach(i => w[i]++);
    }
    if (!grew) return [w, gap];
  }
}

// Vertical scrolling of every list of rows: pos follows the fingers, clamped to the list; drawn in whole rows, the drawn offset moving only once pos is a full row away (a trackpad's bounce flipped a row back and forth). Returns [pos, shown].
export function scrollRows(pos, rh, content, view, shown = 0) {
  if (!rh) return [0, 0];
  const last = content > view ? Math.ceil((content - view) / rh) * rh : 0;
  pos = Math.max(0, Math.min(pos, last));
  shown = Math.max(0, Math.min(shown, last));
  if (Math.abs(pos - shown) >= rh || pos === 0 || pos === last) shown = Math.floor(pos / rh + 0.5) * rh;
  return [pos, shown];
}

// ---- popups: dropdown lists and notes (one layer over the panels) ----
let openNote = null;

// A failed action's message (red), dropped just below anchor (the control used) or over its top (over: a list's own area), to the panel's right margin, wrapped. Until the next click or key.
export function note(anchor, text, over = false) {
  closeNote();
  const r = anchor.getBoundingClientRect(), p = (anchor.closest('.panel') || document.body).getBoundingClientRect();
  const n = h('div', 'note', text);
  n.style.left = r.left + 'px';
  n.style.top = (over ? r.top : r.bottom + 2) + 'px';
  n.style.width = Math.max(60, p.right - r.left - 5) + 'px';
  pop().append(n);
  openNote = n;
  const armed = performance.now();
  const close = e => { if (performance.now() - armed > 50) closeNote(); };
  n.off = () => { removeEventListener('pointerdown', close, true); removeEventListener('keydown', close, true); };
  addEventListener('pointerdown', close, true);
  addEventListener('keydown', close, true);
  return n;
}

export function closeNote() {
  if (openNote) { openNote.off(); openNote.remove(); openNote = null; }
}

// A search suggestion's columns, in chars: each at least what a stock, an index and a futures contract need, so their lists are all one width, and wider only for the rest. Symbol: SUGG_SYMBOL at least (the longest futures contract, "/NDOWH7"), as wide as the longest beyond that and never cut (it is what is picked): options, 14 to 18, a futures option 24. Description, fixed: the longest the app writes itself, a futures contract with its note, "/NDOW 03/19/2027 closing only" (an option in words: 27); tastytrade's names have no bound (median 37 chars), so they are cut with "…" there (mostly their " - Common Stock"). (Also tried: 16 at least, the contract without its note, wider only for the app's own text, names cut at the width it has.) Kind, fixed: "future". SUGG_GAP chars apart.
const SUGG_SYMBOL = 7, SUGG_DESC = 29, SUGG_KIND = 6, SUGG_GAP = 2;

// The one dropdown list: texts under anchor; the selected row as selected text. A click anywhere else closes it without picking (onOutside). The pointer leaving it leaves no row selected.
export function dropList(anchor, texts, onPick, { sel = null, off = [], width = null, onOutside = null } = {}) {
  const r = anchor.getBoundingClientRect(), el = h('div', 'drop');
  const d = { el, sel: null, navigated: false, n: texts.length, off: new Set(off) };
  texts.forEach((t, k) => {
    const row = h('div', d.off.has(k) ? 'off' : null, t);
    row.addEventListener('pointermove', () => d.select(k));
    row.addEventListener('pointerdown', e => { e.preventDefault(); e.stopPropagation(); });
    row.addEventListener('click', e => { e.stopPropagation(); if (!d.off.has(k)) onPick(k); });
    el.append(row);
  });
  d.select = (k, nav = false) => {
    if (k != null && d.off.has(k)) return;
    if (d.sel != null) el.children[d.sel].classList.remove('sel');
    d.sel = k;
    if (nav) d.navigated = true;
    if (k != null) { el.children[k].classList.add('sel'); if (nav) el.children[k].scrollIntoView({ block: 'nearest' }); }
  };
  d.move = dir => {
    let k = d.sel == null ? (dir > 0 ? -1 : d.n) : d.sel;
    for (let i = 0; i < d.n; i++) {
      k = (k + dir + d.n) % d.n;
      if (!d.off.has(k)) return d.select(k, true);
    }
  };
  el.addEventListener('pointerleave', () => { d.select(null); d.navigated = false; });
  const outside = e => { if (!el.contains(e.target) && !anchor.contains(e.target)) onOutside && onOutside(e); };
  d.close = () => { removeEventListener('pointerdown', outside, true); el.remove(); };
  if (onOutside) addEventListener('pointerdown', outside, true);
  pop().append(el);
  // Always down, 2 px under its box, in full: every row, as wide as the longest (its box's width at least). Its left edge on the box's, or its right edge on the box's right: whichever keeps more of it inside its panel (the same: left). Then kept on the page: moved sideways to end EDGE px inside the page's edge (wider than the page: from its left edge, the rows cut), and no lower than the page's bottom: as many whole rows as fit there, three at least while it has them (a list of one visible row can't be read), the rest a scroll away.
  const EDGE = 4, panel = anchor.closest('.panel'), b = panel ? panel.getBoundingClientRect() : r;
  const pw = document.documentElement.clientWidth, ph = document.documentElement.clientHeight;
  const w = Math.min(Math.max(Math.ceil(el.offsetWidth), width || 0, r.width), pw - 2 * EDGE);
  const inside = x => Math.max(0, Math.min(x + w, b.right) - Math.max(x, b.left));
  const x = inside(r.right - w) > inside(r.left) ? r.right - w : r.left;
  const rows = Math.max(Math.min(texts.length, 3), Math.min(texts.length, Math.floor((ph - EDGE - (r.bottom + 2) - 2) / RH)));
  el.style.maxHeight = rows * RH + 2 + 'px';
  el.style.width = w + 'px';
  el.style.left = Math.max(EDGE, Math.min(x, pw - EDGE - w)) + 'px';
  el.style.top = r.bottom + 2 + 'px';
  if (sel != null) d.select(sel);
  return d;
}

// ---- top rows ----
export const GROUPS = [null, 1, 2, 3];

// The link-group chip: hollow when unlinked, filled in the group's color; a click opens the groups. Not while the layout is locked.
export class Chip {
  constructor(parent, onPick) {
    this.el = h('div', 'chip g0', '□');
    this.group = null;
    this.menu = null;
    this.el.addEventListener('click', () => {
      if (this.menu) return this.close();
      if (document.body.classList.contains('locked')) return;
      const r = this.el.getBoundingClientRect(), m = this.menu = h('div', 'chipmenu');
      for (const g of GROUPS) {
        const row = h('div', `g${g || 0}` + (g === this.group ? ' on' : ''), g ? '■' : '□');
        row.addEventListener('click', () => { this.close(); onPick(g); });
        m.append(row);
      }
      m.style.left = r.left + 'px';
      m.style.top = r.bottom + 2 + 'px';
      pop().append(m);
      this.out = e => { if (!m.contains(e.target) && !this.el.contains(e.target)) this.close(); };
      this.esc = e => { if (e.key === 'Escape') this.close(); };
      addEventListener('pointerdown', this.out, true);
      addEventListener('keydown', this.esc, true);
    });
    parent.append(this.el);
  }

  set(group) {
    this.group = group || null;
    this.el.className = `chip g${group || 0}`;
    this.el.textContent = group ? '■' : '□';
  }

  close() {
    if (!this.menu) return;
    removeEventListener('pointerdown', this.out, true);
    removeEventListener('keydown', this.esc, true);
    this.menu.remove();
    this.menu = null;
  }
}

// A text box in the shared style: a border, one char before the text; dim text while empty (hint).
export function entry(parent, cls, hint) {
  const box = h('div', 'box ' + (cls || '')), input = h('input');
  input.spellcheck = false;
  input.autocomplete = 'off';
  input.setAttribute('autocapitalize', 'off');
  if (hint) input.placeholder = hint;
  box.append(input);
  box.addEventListener('pointerdown', e => { if (e.target === box && !input.disabled) { e.preventDefault(); input.focus(); } });
  parent && parent.append(box);
  return { box, input };
}

export function setEnabled(e, on) {
  e.input.disabled = !on;
  e.box.classList.toggle('off', !on);
}

// A symbol search box (panels/symbols.py Box: the panel searches and resolves; this draws). Enter opens a row picked with arrows / the pointer, else an exact match of the typed text, else the typed text when it is a specific symbol, else the top row.
export class SymbolBox {
  constructor(view, name, parent) {
    this.view = view; this.name = name;
    const { box, input } = entry(parent, 'w-default', 'symbol');
    this.box = box; this.input = input;
    this.symbol = ''; this.picked = null; this.clearable = false;
    this.results = []; this.list = null; this.seq = 0; this.job = null;
    input.addEventListener('focus', () => { this.put(this.picked || this.symbol); setTimeout(() => document.activeElement === input && input.select(), 0); });
    input.addEventListener('blur', () => setTimeout(() => this.onLeave(), 200));
    input.addEventListener('input', () => this.onType());
    input.addEventListener('keydown', e => {
      if (e.key === 'Enter') { e.preventDefault(); this.pick(); }
      else if (e.key === 'Escape') { this.close(); this.put(this.symbol); input.blur(); }
      else if (e.key === 'ArrowDown') { e.preventDefault(); this.list && this.list.move(1); }
      else if (e.key === 'ArrowUp') { e.preventDefault(); this.list && this.list.move(-1); }
    });
  }

  focused() { return document.activeElement === this.input; }

  put(text) { this.input.value = text || ''; }

  part(v) {
    if ((v.symbol || '') !== this.symbol) closeNote();  // (it was about the pick this replaces)
    this.symbol = v.symbol || ''; this.picked = v.picked || null; this.clearable = !!v.clearable;
    this.input.placeholder = v.hint || '';
    this.box.className = this.box.className.replace(/\bw-\S+/, 'w-' + (v.size || 'default'));
    if (!this.focused()) this.put(this.picked || this.symbol);
  }

  failed(text) {
    this.close();
    note(this.box, text);
    this.box.classList.add('bad');
    setTimeout(() => { this.box.classList.remove('bad'); if (!this.focused()) this.put(this.symbol); }, 1500);
  }

  onType() {
    clearTimeout(this.job);
    const q = this.input.value.trim();
    if (!q || q === '.' || q.includes(':')) return this.show([]);  // (full feed symbols aren't searchable)
    this.job = setTimeout(() => { this.seq++; this.asked = q; this.view.send('search', { box: this.name, q, seq: this.seq }); }, 200);
  }

  sugg(m) {
    if (m.seq !== this.seq || !this.focused()) return;
    if (m.error) { this.show([]); note(this.box, 'search failed: ' + m.error); return; }
    closeNote();  // (a late answer after "no answer")
    this.show(m.items);
    this.shownFor = this.asked;  // the text these suggestions answer
  }

  show(items) {
    this.results = items.slice(0, 10);
    if (this.list) { this.list.close(); this.list = null; }
    if (!this.results.length) return;
    // A small table: symbol (as wide as the longest here, SUGG_SYMBOL at least), description (fixed, SUGG_DESC; a longer name cut) and kind (fixed; every row has one: stock, etf, index, future, crypto, option). Plain text in one color, the selected row as selected text, as every dropdown list.
    const ws = [Math.max(SUGG_SYMBOL, ...this.results.map(it => it.symbol.length)), SUGG_DESC, SUGG_KIND];
    const gap = ' '.repeat(SUGG_GAP), cell = (text, k) => clip(text, ws[k]).padEnd(ws[k]);
    const lines = this.results.map(it => cell(it.symbol, 0) + gap + cell(it.description, 1) + gap + cell(it.kind, 2));
    this.list = dropList(this.box, lines, k => { this.list.select(k, true); this.pick(); }, { onOutside: () => this.dismiss() });
  }

  choice() {
    const typed = this.input.value.trim();
    if (this.results.length && this.list && this.list.navigated && this.list.sel != null) return this.results[this.list.sel].symbol;
    if (this.results.some(it => it.symbol.toUpperCase() === typed.toUpperCase())) return typed;
    // Suggestions still those of an earlier text (typed on and Enter before the search for it came back: "RVX" over the list for "RV"): what was typed, never their top row (RVMD)
    if (this.results.length && (this.shownFor || '').toUpperCase() !== typed.toUpperCase()) return typed;
    if (!this.results.length || typed[0] === '/' || typed.includes(':')) return typed;  // (an option being typed, ".SPY2612": the top suggestion, as a name)
    return this.results[0].symbol;
  }

  pick() {
    const sym = this.choice();
    this.close();
    if (sym) { this.picked = sym.toUpperCase(); this.put(this.picked); this.view.send('pick', { box: this.name, text: sym }); }
    else if (this.clearable) { this.picked = null; this.put(''); this.view.send('pick', { box: this.name, text: '' }); }
    this.input.blur();
  }

  emptied() { return this.clearable && this.symbol && !this.picked && !this.input.value.trim(); }

  dismiss() {
    this.close();
    if (this.emptied()) this.view.send('pick', { box: this.name, text: '' });
    else if (!this.picked) this.put(this.symbol);
    this.input.blur();
  }

  close() {
    this.seq++;
    clearTimeout(this.job);
    this.show([]);
  }

  onLeave() {
    if (this.focused()) return;
    this.close();
    if (this.emptied()) return this.view.send('pick', { box: this.name, text: '' });
    this.put(this.picked || this.symbol);
  }
}

// A value box that opens a list of its choices ([[value, label]]). onPick(value) when the user picks a different one. hint: dim text while there is no value. demo: the value shown dim (a default, not the user's pick). off: values that can't be picked now.
export class Dropdown {
  constructor(parent, cls, onPick, hint) {
    this.box = h('div', 'box ' + (cls || 'w-list'));
    this.val = h('div', 'val');
    this.arrow = h('div', 'arrow', '▾');
    this.box.append(this.val, this.arrow);
    this.choices = []; this.value = null; this.hint = hint || ''; this.demo = false; this.off = []; this.enabled = true;
    this.list = null; this.onPick = onPick;
    this.box.addEventListener('click', () => this.list || !this.enabled ? this.close() : this.open());
    this.esc = e => { if (e.key === 'Escape') this.close(); };
    parent && parent.append(this.box);
    new ResizeObserver(() => this.fit()).observe(this.val);
  }

  set({ choices, value, demo, off, enabled, hint }) {
    if (choices) this.choices = choices;
    if (value !== undefined) this.value = value;
    if (demo !== undefined) this.demo = demo;
    if (off) this.off = off;
    if (hint !== undefined) this.hint = hint;
    if (enabled !== undefined) { this.enabled = enabled; this.box.classList.toggle('off', !enabled); if (!enabled) this.close(); }
    this.fit();
  }

  fit() {
    const empty = this.value == null || this.value === '';
    const found = this.choices.find(c => c[0] === this.value);
    const text = empty ? this.hint : found ? found[1] : String(this.value);
    this.val.textContent = clip(text, Math.max(1, Math.floor((this.val.clientWidth - CW + 0.5) / CW)));
    this.val.classList.toggle('dim', empty || this.demo);
  }

  open() {
    const values = this.choices.map(c => c[0]), labels = this.choices.map(c => c[1]);
    const k = values.indexOf(this.value);
    this.list = dropList(this.box, labels, i => this.pick(i), {
      sel: k >= 0 ? k : null, onOutside: () => this.close(), off: values.map((v, i) => this.off.includes(v) ? i : -1).filter(i => i >= 0),
    });
    this.arrow.textContent = '▴';
    addEventListener('keydown', this.esc, true);
  }

  pick(k) {
    this.close();
    const v = this.choices[k][0];
    if (v !== this.value) { this.value = v; this.fit(); this.onPick(v); }
  }

  close() {
    if (this.list) { this.list.close(); this.list = null; removeEventListener('keydown', this.esc, true); }
    this.arrow.textContent = '▾';
  }
}

// The buttons of a top row, at its right, in clusters ([[{id, text, shrink}]]). Spacing between the texts of neighboring buttons: within a cluster the closest pair 2 chars apart, one button width per cluster; between clusters 3; cramped (the row doesn't fit so) 1 and 2; still too wide: texts that may shrink are cut with "…". A button's text is at least PAD_MIN from its outline.
export class Buttons {
  static GAP = 1; static SPACE = [2, 1]; static BETWEEN = 3; static SOLO_PAD = 0.5; static PAD_MIN = 4;

  constructor(parent, clusters, onClick) {
    this.el = h('div', 'btns');
    this.b = {};
    this.clusters = clusters.map(items => items.map(it => {
      const el = h('div', 'btn', it.text);
      const b = { ...it, el, label: it.text, least: Math.min(it.text.length, it.shrink || it.text.length), off: false };
      el.addEventListener('click', () => { if (!b.off) onClick(it.id); });
      this.el.append(el);
      this.b[it.id] = b;
      return b;
    }));
    this.state = '';
    parent && parent.append(this.el);
    this.fit(1e6);
  }

  all() { return this.clusters.flat(); }

  set(id, { sel, off, text } = {}) {
    const b = this.b[id];
    if (sel !== undefined) b.el.classList.toggle('sel', !!sel);
    if (off !== undefined) { b.off = !!off; b.el.classList.toggle('off', b.off); }
    if (text !== undefined && text !== b.label) { b.label = text; b.least = Math.min(text.length, b.shrink || text.length); this.state = ''; this.fit(this.room, this.boxed); }
  }

  static clusterWidth(chars, gap, space) {
    if (chars.length < 2) return Math.max(0, ...chars) * CW;
    let m = 0;
    for (let i = 0; i + 1 < chars.length; i++) m = Math.max(m, (chars[i] + chars[i + 1]) / 2);
    return Math.max(Math.max(...chars) * CW, Math.ceil(m * CW + space - gap));
  }

  layout(space, chars) {
    const B = Buttons, sizes = [], ends = [];
    let k = 0;
    for (const row of this.clusters) {
      const n = row.map(() => chars[k++]), widest = Math.max(...n);
      const pad = row.length > 1 ? Math.max(B.PAD_MIN, Math.ceil((B.clusterWidth(n, B.GAP, space) - widest * CW) / 2)) : Math.max(B.PAD_MIN, Math.round(B.SOLO_PAD * CW));
      const w = widest * CW + 2 * pad;
      sizes.push(w);
      ends.push([(w - n[0] * CW) / 2, (w - n[n.length - 1] * CW) / 2, row.length * w + (row.length - 1) * B.GAP]);
    }
    const between = space + (B.BETWEEN - B.SPACE[0]) * CW;
    const gaps = ends.map((e, i) => i ? Math.max(0, Math.ceil(between - ends[i - 1][1] - e[0])) : 0);
    return [ends.reduce((a, e) => a + e[2], 0) + gaps.reduce((a, b) => a + b, 0), sizes, gaps];
  }

  get least() { return this.layout(Buttons.SPACE[1] * CW, this.all().map(b => b.least))[0]; }

  // Lay the buttons out in room px. box: room starts at a box's right edge, and the first button's outline keeps the box gap from it (as within a cluster: 2 chars, cramped 1). Returns the width taken (the box gap included).
  fit(room, box = false) {
    this.room = room; this.boxed = box;
    const bs = this.all(), full = bs.map(b => b.label.length);
    let chars = full, space, total, sizes, gaps;
    for (const s of Buttons.SPACE) {
      space = s * CW;
      [total, sizes, gaps] = this.layout(space, full);
      if (total + (box ? space : 0) <= room) break;
      space = null;
    }
    if (space == null) {
      space = Buttons.SPACE[1] * CW;
      const fixed = this.layout(space, bs.map(() => 0))[0];
      chars = fit(full, bs.map(b => b.least), Math.max(0, Math.floor((room - (box ? space : 0) - fixed) / CW)));
      [total, sizes, gaps] = this.layout(space, chars);
    }
    this.space = space; this.total = total + (box ? space : 0);
    const state = JSON.stringify([sizes, gaps, chars, bs.map(b => b.label)]);
    if (state === this.state) return this.total;
    this.state = state;
    let k = 0;
    this.clusters.forEach((row, c) => row.forEach((b, i) => {
      const n = chars[k++];
      b.el.textContent = n >= b.label.length ? b.label : clip(b.label, n);
      b.el.style.width = sizes[c] + 'px';
      b.el.style.marginLeft = (i === 0 ? gaps[c] : Buttons.GAP) + 'px';
    }));
    return this.total;
  }
}

// ---- dragging a symbol (a row, a block) onto a panel that takes symbols ----
// Press, move past SLOP px and the symbol follows the pointer; released over another panel, onDrop(symbol, panel id). Released without moving: click(). Over its own area (inside: an element): onMove(e, inside) while carried, and released there, onInside(e).
export function carry(e, symbol, click, { inside = null, onMove = null, onInside = null, onDrop = null } = {}) {
  if (e.button !== 0) return;
  const x0 = e.clientX, y0 = e.clientY;
  let ghost = null;
  const over = ev => { if (!inside) return false; const r = inside.getBoundingClientRect(); return ev.clientX >= r.left && ev.clientX < r.right && ev.clientY >= r.top && ev.clientY < r.bottom; };
  const move = ev => {
    if (!ghost) {
      if (Math.abs(ev.clientX - x0) <= 4 && Math.abs(ev.clientY - y0) <= 4) return;
      if (!symbol) return;
      ghost = h('div', 'ghost', symbol);
      pop().append(ghost);
    }
    ghost.style.left = ev.clientX + 12 + 'px';
    ghost.style.top = ev.clientY + 10 + 'px';
    onMove && onMove(ev, over(ev));
  };
  const end = () => { removeEventListener('pointermove', move, true); removeEventListener('pointerup', up, true); removeEventListener('pointercancel', cancel, true); ghost && ghost.remove(); };
  const cancel = () => { end(); onMove && ghost && onMove(null, false); };
  const up = ev => {
    const carried = !!ghost;
    end();
    if (!carried) return click && click(ev);
    if (over(ev)) return onInside && onInside(ev);
    onMove && onMove(ev, false);
    const p = document.elementFromPoint(ev.clientX, ev.clientY)?.closest('.panel');
    if (p && onDrop) onDrop(symbol, Number(p.dataset.id));
  };
  addEventListener('pointermove', move, true);
  addEventListener('pointerup', up, true);
  addEventListener('pointercancel', cancel, true);
}

// ---- message sections (CLAUDE.md, Messages) ----
export const MSG_ROWS = 3, RULE_PX = 9;  // a message section's least height in lines; the rule above it: 4 px each side of a 1 px line

// [main, section] px of a scrollable main section with `need` rows over a message section with `lines` lines, in h px: the section takes the rows its lines need, MSG_ROWS at least, the main section the rest. A shorter panel takes rows from the section first, down to MSG_ROWS, then from the main section, down to MSG_ROWS; filled from the top, so below that the section, the bottommost, gives up the last px.
export function sections(hh, need, lines) {
  const avail = Math.max(0, hh - RULE_PX);
  const sec = Math.max(MSG_ROWS, Math.min(lines, Math.floor(avail / RH) - need)) * RH;
  const main = Math.max(avail - sec, Math.min(Math.min(need, MSG_ROWS) * RH, avail));
  return [main, Math.max(0, avail - main)];
}

// ---- a table of rows ----
// cols: {start, kinds, maxes, mins, right: [right-aligned columns], x: an x after the last column}. data: {head: [texts] or null, rows: [{k, c: [texts], fg: a color class or one per cell, s: the symbol it carries (dragged), x: 1 red / 0 dim and dead / null none, plain: not clickable}], empty: the placeholder}. on: {row(k, row), x(k, row), drop(symbol, panel id)}.
export class Table {
  constructor(parent, on = {}, { whole = false } = {}) {
    this.el = h('div', 'tbl');
    this.on = on; this.whole = whole;  // whole: only rows that show in full (a section above another)
    this.cols = null; this.data = { head: null, rows: [], empty: '' };
    this.pos = 0; this.top = 0;
    this.el.addEventListener('wheel', e => { if (!e.deltaY) return; e.preventDefault(); this.pos += e.deltaY; this.draw(); }, { passive: false });
    parent.append(this.el);
    new ResizeObserver(() => this.draw()).observe(this.el);
  }

  setCols(cols) { this.cols = cols; this.draw(); }

  setData(data) { this.data = data; this.draw(); }

  widths() {
    const c = this.cols, n = c.start.length;
    const avail = Math.floor((this.el.clientWidth - 2 * PAD + 0.01) / CW) - (c.x ? 1 : 0);
    return columns(c.start, c.kinds, c.maxes, avail, c.x ? n : n - 1, c.mins || c.start);
  }

  // r (a data row): tail, dim text after the first cell's (a futures root's month) when both fit; mark, the cell highlighted as selected text
  cells(texts, widths, gap, fg, row, r = null) {
    const right = this.cols.right || [];
    texts.forEach((t, i) => {
      const s = h('span', (Array.isArray(fg) ? fg[i] : fg) + (right.includes(i) ? ' r' : ''), clip(t, widths[i]));
      if (r && i === 0 && r.tail && (t + r.tail).length <= widths[i]) s.append(h('i', 'dim', r.tail));
      if (r && r.mark === i && t) { s.textContent = ''; s.append(h('i', 'mark', clip(t, widths[i]))); }
      s.style.width = widths[i] * CW + 'px';
      if (i < texts.length - 1 || this.cols.x) s.style.marginRight = gap * CW + 'px';
      row.append(s);
    });
  }

  // ---- a row dragged over its own list: reordered (on.move(k, gap)) ----
  gapAt(y) {
    const head = this.data.head ? 1 : 0;
    return Math.max(0, Math.min(this.data.rows.length, Math.round((y + this.top) / RH - head)));
  }

  dragMove(r, ev, inside) {
    if (!ev || !inside || this.data.moving) {
      if (this.drag) { this.drag = null; clearInterval(this.auto); this.draw(); }
      return;
    }
    const y = ev.clientY - this.el.getBoundingClientRect().top, fresh = !this.drag;
    if (fresh) {
      this.drag = { k: r.k, gap: -1, y };
      this.auto = setInterval(() => {  // at the top / bottom edge the list scrolls
        const d = this.drag, hh = this.el.clientHeight;
        if (!d) return clearInterval(this.auto);
        const step = d.y < RH ? -RH : d.y > hh - RH / 2 ? RH : 0;
        if (step) { this.pos += step; this.draw(); d.gap = this.gapAt(d.y); this.draw(); }
      }, 120);
    }
    this.drag.y = y;
    const gap = this.gapAt(y);
    if (gap !== this.drag.gap) { this.drag.gap = gap; this.draw(); }
  }

  dragDrop() {
    const d = this.drag;
    this.drag = null;
    clearInterval(this.auto);
    if (d) this.on.move(d.k, d.gap);
    this.draw();
  }

  draw() {
    const el = this.el, d = this.data;
    if (!this.cols || !el.clientWidth) return;
    el.textContent = '';
    if (!d.rows.length) {
      this.pos = this.top = 0;
      if (d.empty) el.append(h('div', 'empty', d.empty));
      return;
    }
    const [widths, gap] = this.widths(), view = el.clientHeight, lines = d.rows.length + (d.head ? 1 : 0);
    [this.pos, this.top] = scrollRows(this.pos, RH, lines * RH, view, this.top);
    const first = this.top / RH, last = Math.min(lines, first + (this.whole ? Math.floor(view / RH) : Math.ceil(view / RH)));
    for (let n = first; n < last; n++) {
      const row = h('div', 'row');
      if (d.head && n === 0) { this.cells(d.head, widths, gap, 'dim', row); el.append(row); continue; }
      const r = d.rows[n - (d.head ? 1 : 0)];
      this.cells(r.c, widths, gap, r.fg || 'fg', row, r);
      if (this.drag && this.drag.k === r.k) row.classList.add('held');
      if (!r.plain) {
        row.classList.add('click');
        row.addEventListener('pointerdown', e => {
          if (e.target.classList.contains('x')) return;
          carry(e, r.s, () => this.on.row && this.on.row(r.k, r), this.on.move
            ? { onDrop: this.on.drop, inside: el, onMove: (ev, inside) => this.dragMove(r, ev, inside), onInside: () => this.dragDrop() }
            : { onDrop: this.on.drop });
        });
      }
      if (this.cols.x && r.x != null) {
        const x = h('span', 'x ' + (r.x ? 'on' : 'dead'), 'x');
        if (r.x) x.addEventListener('pointerdown', e => carry(e, null, () => this.on.x && this.on.x(r.k, r)));  // (on release, wherever the list was redrawn meanwhile)
        row.append(x);
      }
      row.dataset.n = n;
      el.append(row);
    }
    if (this.drag) {  // where the held row will go: a line between the rows
      const line = h('div', 'goes');
      line.style.top = ((this.drag.gap + (d.head ? 1 : 0)) * RH - this.top - 1) + 'px';
      el.append(line);
    }
  }
}
