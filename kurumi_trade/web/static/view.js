// What every panel's view starts from: the top row (chip, boxes, buttons), the rule, the main section; parts and events from its panel in the server (panels/base.py).
import { net } from './net.js';
import { h, Chip, SymbolBox, Buttons, Table, note, CW } from './ui.js';

const EDGE = 4;  // what a visible thing (a box's border) keeps from a top row's ends, the panel's own 4 px margin more: 8 px from the panel's edge

export class View {
  constructor(win) {
    this.win = win; this.id = win.id; this.body = win.body;
    this.parts = {}; this.boxes = {}; this.buttons = null; this.grow = null;
    this.top = h('div', 'top');
    this.left = h('div', 'left');
    this.top.append(this.left);
    this.chip = new Chip(this.left, g => this.send('group', { group: g }));
    this.body.append(this.top, h('div', 'rule'));
    this.main = h('div', 'main');
    this.body.append(this.main);
    this.noteAt = this.main;
    this.ro = new ResizeObserver(() => { this.fitTop(); this.resize(); });
    this.ro.observe(this.body);
  }

  send(ev, data) { net.ev(this.id, ev, data); }

  drop(symbol, to) { if (to !== this.id) net.send({ op: 'drop', symbol, to }); }

  // a symbol box in the top row; grow: it widens with the panel (up to the default width)
  box(name, { grow = false, parent = this.left } = {}) {
    const b = this.boxes[name] = new SymbolBox(this, name, parent);
    if (grow) this.grow = b;
    if (this.parts['box:' + name]) b.part(this.parts['box:' + name]);
    return b;
  }

  setButtons(clusters, onClick) {
    this.buttons && this.buttons.el.remove();
    this.buttons = new Buttons(this.top, clusters, onClick);
    this.fitTop();
    return this.buttons;
  }

  table(on = {}, parent = this.main) {
    return new Table(parent, { drop: (s, to) => this.drop(s, to), ...on });
  }

  // The top row in its width: the buttons at their wanted spacing if they fit, else cramped; a box that grows takes what they leave at the wanted spacing, up to the default width.
  fitTop() {
    const w = this.top.clientWidth;
    if (!w) return;
    const g = this.grow && this.grow.box;
    if (g) g.style.width = '';
    const left = this.left.offsetWidth, lastBox = this.left.lastElementChild?.classList.contains('box');
    let taken = 0, wanted = true;
    if (this.buttons) {
      taken = this.buttons.fit(w - left, lastBox);
      wanted = this.buttons.space >= Buttons.SPACE[0] * CW - 0.01;
    }
    if (g && wanted) {
      const min = g.offsetWidth, max = 20 * CW + 4;
      g.style.width = Math.max(min, Math.min(max, min + Math.floor(w - left - taken - (this.buttons ? 0 : EDGE)))) + 'px';  // (a box's border stays EDGE px inside the row: 8 px from the panel's edge, as every visible thing; a button's outline may reach the row's end)
    }
  }

  setPart(name, value) {
    this.parts[name] = value;
    if (name === 'group') this.chip.set(value);
    else if (name === 'title') this.win.setTitle(value);
    else if (name.startsWith('box:')) { this.boxes[name.slice(4)]?.part(value); this.fitTop(); }
    else this.part(name, value);
  }

  onEmit(m) {
    if (m.name === 'note') note(this.boxes[m.at]?.box || this.noteAt, m.text, !this.boxes[m.at]);
    else if (m.name === 'boxfail') this.boxes[m.box]?.failed(m.text);
    else if (m.name === 'sugg') this.boxes[m.box]?.sugg(m);
    else this.emit(m);
  }

  part(name, value) {}
  emit(m) {}
  resize() {}
  destroy() { this.ro.disconnect(); }
}
