// Portfolio: balances, positions, and under a rule the reminders (panels/portfolio.py). The reminders take the rows their lines need, 3 at least; the positions the rest (ui.js sections).
import { View } from '../view.js';
import { h, clip, carry, sections, scrollRows, CW, RH, PAD, MSG_ROWS, RULE_PX } from '../ui.js';

const MAIN_CELLS = 14;  // the panel height (cells) at which the positions section is at its most

export default class Portfolio extends View {
  constructor(win) {
    super(win);
    this.summary = h('div', 'txt');
    this.summary.style.cssText = 'flex: 1 1 0; padding: 0; overflow: hidden;';  // (text: 8 px from the panel's edge, as the top row's own padding makes it)
    this.left.style.flex = '1 1 0';
    this.left.append(this.summary);
    const split = h('div', 'split');
    this.posEl = h('div', 'sec');
    this.remEl = h('div', 'sec');
    split.append(this.posEl, h('div', 'rule2'), this.remEl);
    this.main.append(split);
    this.tbl = this.table({ row: k => this.send('row', { k }) }, this.posEl);
    this.tbl.whole = true;
    this.rems = { lines: [], empty: 'loading', dim: true };
    this.rpos = 0; this.rtop = 0;
    this.remEl.addEventListener('wheel', e => { if (!e.deltaY) return; e.preventDefault(); this.rpos += e.deltaY; this.drawRems(); }, { passive: false });
  }

  part(name, v) {
    if (name === 'cols') this.tbl.setCols(v);
    else if (name === 'table') this.tbl.setData(v);
    else if (name === 'rems') this.rems = v;
    this.resize();
  }

  resize() {
    const hh = this.main.clientHeight, t = this.parts.table, c = this.parts.cols;
    if (!hh || !c) return;
    const need = t && t.rows.length ? 1 + t.rows.length : 1;
    let [main, sec] = sections(hh, need, this.rems.lines.length);
    // the positions grow up to what they have in a panel MAIN_CELLS cells tall (over 3 rows of reminders); a taller panel's extra goes to the reminders, as trade's to its status
    const cell = parseFloat((document.getElementById('desk')?.style.backgroundSize || '').split(' ')[1]) || 30;
    const most = MAIN_CELLS * cell - (this.main.closest('.panel').offsetHeight - hh) - RULE_PX - MSG_ROWS * RH;
    if (main > most) [main, sec] = [most, sec + main - most];
    this.posEl.style.height = main + 'px';
    this.remEl.style.height = sec + 'px';
    this.tbl.draw();
    this.drawRems();
    const s = this.parts.summary;
    if (s) {  // equal-width fields, together as wide as the table at full width; narrower: all shrink alike, with "…"
      const room = Math.max(s.parts.length, Math.floor((this.summary.clientWidth + 0.01) / CW));
      const n = Math.min(Math.floor(c.full / s.parts.length), Math.floor(room / s.parts.length));
      this.summary.textContent = s.parts.map(t => clip(t, n - 1).padEnd(n)).join('').trimEnd();
      this.summary.classList.toggle('dim', !!s.dim);
    }
  }

  // a line per reminder: the symbol in the symbol column, then the text; the last one may be cut at the bottom
  drawRems() {
    const el = this.remEl, r = this.rems, view = el.clientHeight;
    el.textContent = '';
    const pad = h('div', 'tbl');
    el.append(pad);
    if (!r.lines.length) { this.rpos = this.rtop = 0; pad.append(h('div', 'empty', r.empty)); return; }
    [this.rpos, this.rtop] = scrollRows(this.rpos, RH, r.lines.length * RH, view, this.rtop);
    const [widths, gap] = this.tbl.widths(), rest = Math.max(1, Math.floor((el.clientWidth - 2 * PAD + 0.01) / CW) - widths[0] - gap);
    const fg = r.dim ? 'dim' : 'fg', first = this.rtop / RH;
    for (let k = first; k < Math.min(r.lines.length, first + Math.ceil(view / RH)); k++) {
      const l = r.lines[k], row = h('div', 'row click');
      const a = h('span', fg, clip(l.shown, widths[0])), b = h('span', fg, clip(l.text, rest));
      a.style.width = widths[0] * CW + 'px'; a.style.marginRight = gap * CW + 'px';
      row.append(a, b);
      row.addEventListener('pointerdown', e => carry(e, l.s, () => this.send('rem', { k: l.k }), { onDrop: (s, to) => this.drop(s, to) }));
      pad.append(row);
    }
  }
}
