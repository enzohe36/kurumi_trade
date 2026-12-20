// The page: the desk (a grid of cells), the panels on it (moved and resized freely, snapped to the grid when let go), the controller, the connection.
import { net } from './net.js';
import { h, measure, Buttons, dropList, entry, clip, CW } from './ui.js';
import { View } from './view.js';

const desk = document.getElementById('desk');
const wins = new Map();     // id -> Win (0: the controller)
const views = {};           // kind -> its View class, once loaded
let run = null;  // the server run this page was loaded from (init)
let grid = [49, 30], kinds = {}, late = 2, locked = false, front = null, board = [];

// ---- panels as windows ----
class Win {
  constructor(id, kind, state, least) {
    this.id = id; this.kind = kind; this.least = least; this.cell = state.cell || [0, 0, 5, 15]; this.z = state.z || 0;
    this.el = h('div', 'panel');
    this.el.dataset.id = id;
    this.bar = h('div', 'bar');
    this.titleEl = h('span', null, kind);
    this.bar.append(this.titleEl);
    if (id) {
      const x = h('div', 'close', 'x');
      x.addEventListener('pointerdown', e => e.stopPropagation());
      x.addEventListener('click', () => net.send({ op: 'close', id }));
      this.bar.append(x);
    }
    this.body = h('div', 'body');
    this.el.append(this.bar, this.body);
    for (const d of ['n', 's', 'w', 'e', 'nw', 'ne', 'sw', 'se']) {
      const r = h('div', 'rs ' + d);
      r.addEventListener('pointerdown', e => this.drag(e, d));
      this.el.append(r);
    }
    this.bar.addEventListener('pointerdown', e => this.drag(e, 'move'));
    this.el.addEventListener('pointerdown', () => this.toFront(), true);
    this.place();
    desk.append(this.el);
    this.view = null; this.pending = [];
  }

  setTitle(t) { this.titleEl.textContent = t; }

  rect() { const [x, y, w, hh] = this.cell; return [x * grid[0], y * grid[1], w * grid[0], hh * grid[1]]; }

  place(px) {
    const [x, y, w, hh] = px || this.rect(), s = this.el.style;
    s.left = x + 'px'; s.top = y + 'px'; s.width = w + 'px'; s.height = hh + 'px'; s.zIndex = this.z + 1;
    fitDesk();
  }

  toFront() {
    if (front !== this.id) net.send({ op: 'front', id: this.id });
    showFront(this.id);
  }

  // Dragging is free; the edges go to the nearest grid lines when it ends. Never smaller than the kind's least size; locked: moves only.
  drag(e, how) {
    if (e.button !== 0 || (how !== 'move' && locked)) return;
    e.preventDefault();
    const [x0, y0, w0, h0] = this.rect(), sx = e.pageX, sy = e.pageY;
    const minW = this.least[0] * grid[0], minH = this.least[1] * grid[1];
    let px = [x0, y0, w0, h0], moved = false;
    const edge = how === 'move' ? '' : how;  // the edges dragged: n s w e
    const move = ev => {
      const dx = ev.pageX - sx, dy = ev.pageY - sy;
      moved = moved || Math.abs(dx) > 2 || Math.abs(dy) > 2;
      let [x, y, w, hh] = [x0, y0, w0, h0];
      if (how === 'move') { x = Math.max(0, x0 + dx); y = Math.max(0, y0 + dy); }
      if (edge.includes('e')) w = Math.max(minW, w0 + dx);
      if (edge.includes('s')) hh = Math.max(minH, h0 + dy);
      if (edge.includes('w')) { w = Math.max(minW, w0 - Math.max(dx, -x0)); x = x0 + w0 - w; }
      if (edge.includes('n')) { hh = Math.max(minH, h0 - Math.max(dy, -y0)); y = y0 + h0 - hh; }
      px = [x, y, w, hh];
      this.place(px);
    };
    const up = () => {
      removeEventListener('pointermove', move, true);
      removeEventListener('pointerup', up, true);
      if (!moved) return;
      const w = Math.max(this.least[0], Math.round(px[2] / grid[0])), hh = Math.max(this.least[1], Math.round(px[3] / grid[1]));
      let x = Math.max(0, Math.round(px[0] / grid[0])), y = Math.max(0, Math.round(px[1] / grid[1]));
      if (edge.includes('w')) x = Math.max(0, Math.round((px[0] + px[2]) / grid[0]) - w);  // (the right edge stays)
      if (edge.includes('n')) y = Math.max(0, Math.round((px[1] + px[3]) / grid[1]) - hh);
      this.cell = [x, y, w, hh];
      this.place();
      net.send({ op: 'geom', id: this.id, cell: this.cell });
    };
    addEventListener('pointermove', move, true);
    addEventListener('pointerup', up, true);
  }

  remove() { this.view && this.view.destroy(); this.el.remove(); }
}

function fitDesk() {
  let w = 0, hh = 0;
  for (const win of wins.values()) {
    const r = win.el;
    w = Math.max(w, r.offsetLeft + r.offsetWidth); hh = Math.max(hh, r.offsetTop + r.offsetHeight);
  }
  desk.style.width = w + 'px'; desk.style.height = hh + 'px';
  coords();
}

// The grid's coordinates, while unlocked: in each cell its "column,row", from 1 (a panel's `cell`, [column, row, columns, rows], counts from 0). Under the panels, as the grid.
let coordsFor = '';
function coords() {
  const cols = Math.ceil(desk.offsetWidth / grid[0]), rows = Math.ceil(desk.offsetHeight / grid[1]), key = `${cols} ${rows} ${grid}`;
  if (key === coordsFor) return;
  coordsFor = key;
  let el = document.getElementById('coords');
  if (!el) desk.prepend(el = h('div')), el.id = 'coords';
  el.textContent = '';
  for (let r = 0; r < rows; r++) {
    for (let c = 0; c < cols; c++) el.append(Object.assign(h('span', null, `${c + 1},${r + 1}`), { style: `left: ${c * grid[0] + 4}px; top: ${r * grid[1] + 2}px` }));
  }
}
addEventListener('resize', coords);

function showFront(id) {
  front = id;
  for (const w of wins.values()) w.el.classList.toggle('front', w.id === id);
}

async function openWin(p) {
  wins.get(p.id)?.remove();
  const win = new Win(p.id, p.kind, p.state, kinds[p.kind]?.least || [5, 4]);
  wins.set(p.id, win);
  win.parts0 = p.parts || {};
  try {
    views[p.kind] = views[p.kind] || (await import(`./panels/${p.kind}.js`)).default;
  } catch (e) {
    win.body.append(h('div', 'empty', 'this panel failed to load'));
    console.error(e);
    return;
  }
  if (wins.get(p.id) !== win) return;  // (closed meanwhile)
  if (views[p.kind].css && !document.getElementById('css-' + p.kind)) {  // the kind's own styles (panels/<kind>.css)
    const l = h('link');
    l.id = 'css-' + p.kind; l.rel = 'stylesheet'; l.href = `panels/${p.kind}.css`;
    document.head.append(l);
  }
  win.view = new views[p.kind](win);
  for (const [name, value] of Object.entries(win.parts0)) win.view.setPart(name, value);
  for (const m of win.pending) m.op === 'part' ? win.view.setPart(m.name, m.value) : win.view.onEmit(m);
  win.pending = [];
  showFront(topmost());
}

const topmost = () => [...wins.values()].reduce((a, w) => !a || w.z > a.z ? w : a, null)?.id;

// ---- the controller: add a widget, lock, refresh; the board of what isn't working ----
class Controller extends View {
  constructor(win) {
    super(win);
    this.chip.el.remove();
    win.setTitle('kurumi trade');
    const { box, input } = entry(this.left, 'w-list', 'widget');
    box.style.marginLeft = '4px';  // (no chip before it: its border 8 px from the panel's edge, as every visible thing)
    this.arrow = h('div', 'arrow', '▾');
    box.append(this.arrow);
    this.addBox = box; this.input = input; this.list = null; this.matches = [];
    this.arrow.addEventListener('pointerdown', e => { e.preventDefault(); this.list ? this.done() : (input.focus(), this.filter()); });
    input.addEventListener('focus', () => this.filter());
    input.addEventListener('input', () => this.filter());
    input.addEventListener('blur', () => setTimeout(() => document.activeElement === input || this.done(), 150));
    input.addEventListener('keydown', e => {
      if (e.key === 'Escape') this.done();
      else if (e.key === 'ArrowDown') { e.preventDefault(); this.list && this.list.move(1); }
      else if (e.key === 'ArrowUp') { e.preventDefault(); this.list && this.list.move(-1); }
      else if (e.key === 'Enter') { e.preventDefault(); if (this.matches.length) this.pick(this.list && this.list.sel != null ? this.list.sel : 0); }
    });
    this.setButtons([[{ id: 'lock', text: 'lock' }, { id: 'refresh', text: 'refresh' }]], id => {
      if (id === 'lock') net.send({ op: 'lock', locked: !locked });
      else net.send({ op: 'refresh' });
    });
    this.boardEl = h('div', 'board');
    this.main.append(this.boardEl);
    this.show();
  }

  filter() {
    if (locked) return;
    const q = this.input.value.trim().toLowerCase();
    this.matches = Object.keys(kinds).filter(k => k.includes(q));
    this.list && this.list.close();
    this.list = null;
    this.arrow.textContent = '▴';
    if (this.matches.length) this.list = dropList(this.addBox, this.matches, k => this.pick(k), { onOutside: () => this.done() });
  }

  done() {
    this.list && this.list.close();
    this.list = null;
    this.arrow.textContent = '▾';
    this.input.value = '';
    this.input.blur();
  }

  pick(k) {
    const kind = this.matches[k];
    this.done();
    if (!locked && kind) net.send({ op: 'open', kind });
  }

  show() {
    this.buttons.set('lock', { sel: locked });
    this.input.disabled = locked;
    this.addBox.classList.toggle('off', locked);
    const lines = [...(net.up ? [] : [{ t: this.downAt, text: 'server: not connected' }]), ...board];
    const el = this.boardEl, top = el.scrollTop;
    el.textContent = '';
    if (!lines.length) el.append(h('span', 'dim', 'no errors'));
    for (const l of lines) {  // "HH:MM:SS text", red; a wrapped line continues under the text
      const line = h('div', 'line dn', clock(l.t) + ' ' + l.text);
      if (l.key) {
        const x = h('span', 'x', '  x');
        x.addEventListener('click', () => net.send({ op: 'dismiss', key: l.key }));
        line.append(x);
      }
      el.append(line);
    }
    el.scrollTop = top;
  }
}

function clock(t) {
  const d = new Date(t * 1000), p = n => String(n).padStart(2, '0');
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

// ---- the connection ----
let controller = null, downTimer = null;

function setUp(on) {
  if (net.up === on) return;
  net.up = on;
  document.body.classList.toggle('down', !on);
  if (controller) { if (!on) controller.downAt = Date.now() / 1000; controller.show(); }
}

function handle(m) {
  net.last = performance.now();
  switch (m.op) {
    case 'beat': net.seen = m.n; break;
    case 'reload': return location.reload();  // the page's files changed under the running server: this page is an old one
    case 'init': {
      if (run != null && m.run !== run) return location.reload();  // the server was started again: its page may be another one too, so this one loads itself again
      run = m.run;
      grid = m.grid; kinds = m.kinds; late = m.late; board = m.board; net.seen = m.beat;
      desk.style.backgroundSize = `${grid[0]}px ${grid[1]}px`;
      coords();
      setLocked(m.locked);
      for (const w of wins.values()) w.remove();
      wins.clear();
      const win = new Win(0, 'controller', m.controller, m.controller.least);
      wins.set(0, win);
      controller = win.view = new Controller(win);
      for (const p of m.panels) openWin(p);
      setUp(true);
      showFront(topmost());
      break;
    }
    case 'panel': openWin(m); break;
    case 'gone': wins.get(m.id)?.remove(); wins.delete(m.id); fitDesk(); break;
    case 'part': case 'emit': {
      const w = wins.get(m.id);
      if (!w) break;
      if (!w.view) w.pending.push(m);
      else m.op === 'part' ? w.view.setPart(m.name, m.value) : w.view.onEmit(m);
      break;
    }
    case 'geom': { const w = wins.get(m.id); if (w) { w.cell = m.cell; w.place(); } break; }
    case 'front': { const w = wins.get(m.id); if (w) { w.z = m.z; w.place(); showFront(m.id); } break; }
    case 'lock': setLocked(m.locked); break;
    case 'board': board = m.lines; controller && controller.show(); break;
    case 'refreshing': controller && controller.buttons.set('refresh', { off: m.on }); break;
    case 'denied': localStorage.removeItem('kt_token'); net.ws.close(); break;
  }
}

function setLocked(on) {
  locked = on;
  document.body.classList.toggle('locked', on);
  controller && controller.show();
}

function connect() {
  const token = localStorage.getItem('kt_token');
  if (!token) return login();
  const ws = net.ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws`);
  ws.onopen = () => ws.send(JSON.stringify({ op: 'login', token }));
  ws.onmessage = e => handle(JSON.parse(e.data));
  ws.onclose = () => { setUp(false); setTimeout(connect, 1000); };
}

// The page is behind once nothing has come for `late` s (a beat comes every half second): everything dims and nothing can be clicked until the server is heard again.
setInterval(() => {
  if (net.up && performance.now() - net.last > late * 1000) { setUp(false); net.ws && net.ws.close(); }
}, 250);

function login() {
  if (document.getElementById('login')) return;
  const wrap = h('div');
  wrap.id = 'login';
  const { box, input } = entry(wrap, '', 'login token');
  input.type = 'password';
  input.addEventListener('keydown', e => {
    if (e.key !== 'Enter' || !input.value.trim()) return;
    localStorage.setItem('kt_token', input.value.trim());
    wrap.remove();
    connect();
  });
  document.body.append(wrap);
  box.style.width = '280px';
  input.focus();
}

document.fonts.ready.then(() => { measure(); connect(); });
addEventListener('contextmenu', e => e.target.closest('.board, input') || e.preventDefault());
// A selection stays in the message section it started in: while one is being made (and until the next press anywhere) every other message section and box can't be selected (app.css body.picking)
addEventListener('mousedown', e => {
  for (const b of document.querySelectorAll('.board.picking')) b.classList.remove('picking');
  const board = e.target.closest && e.target.closest('.board');
  document.body.classList.toggle('picking', !!board);
  if (board) board.classList.add('picking');
}, true);
void [Buttons, clip, CW];
