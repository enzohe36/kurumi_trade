// Options: the chain of one expiration (panels/options.py): calls left, strikes in the middle (the largest at the top), puts right; a header row that stays, the rows scrolling under it in whole rows; a line at the underlying's price with the price boxed on it (the spot button: a click centers the chain on it again; scrolled away it stays at the top / bottom edge). A call / put side is one button: a click sends the option to the link group and the trade panels, a drag onto another panel gives it the option. The panel quotes only the strikes on screen: this says which they are.
import { View } from '../view.js';
import { h, clip, columns, scrollRows, carry, Dropdown, CW, RH, PAD, GAP_MAX } from '../ui.js';

const SEE_WAIT = 80, SEE_AGAIN = 4000;  // ms: before the strikes on screen are sent once they changed; between repeats (the panel drops a page it hasn't heard from)

export default class Options extends View {
  static css = true;

  constructor(win) {
    super(win);
    this.box('box');
    this.dd = new Dropdown(this.left, 'w-contract', key => this.send('exp', { key }), 'contract');
    this.el = h('div', 'chain');
    this.main.append(this.el);
    this.cols = null; this.chain = null; this.q = null;
    this.rows = {};                                // strike -> its cells, as last sent (shown dim until sent again)
    this.pos = 0; this.shown = 0; this.center = true;  // pos: where the fingers scrolled to (ui.js scrollRows)
    this.settle = false;                           // the list was centered on a price that wasn't settled yet (below): once more when it is
    this.page = Math.random().toString(36).slice(2);   // this page, to the panel
    this.said = ''; this.sayJob = null;
    this.main.addEventListener('wheel', e => {
      if (!e.deltaY) return;
      e.preventDefault();
      this.pos += e.deltaY; this.center = false; this.settle = false;  // (the user's place now: nothing moves it)
      this.draw();
    }, { passive: false });
    this.again = setInterval(() => this.say(true), SEE_AGAIN);
    this.back = () => document.hidden || this.say(true);
    document.addEventListener('visibilitychange', this.back);
  }

  destroy() {
    super.destroy();
    clearInterval(this.again); clearTimeout(this.sayJob);
    document.removeEventListener('visibilitychange', this.back);
  }

  part(name, v) {
    if (name === 'cols') this.cols = v;
    else if (name === 'exps') { this.dd.set({ choices: v.choices, value: v.value }); return; }
    else if (name === 'chain') this.setChain(v);
    else if (name === 'quotes') { this.q = v; if (this.chain && v.gen === this.chain.gen) Object.assign(this.rows, v.rows); }
    else return;
    this.draw();
  }

  // a new list (another gen: a chain loaded, an expiration picked) opens centered on the price; the same one read again (new strikes listed) keeps the rows on screen where they are
  setChain(v) {
    const was = this.chain;
    this.chain = v;
    if (!was || was.gen !== v.gen) {
      this.rows = {}; this.pos = this.shown = 0; this.center = true; this.settle = false;
      if (this.q && this.q.gen === v.gen) Object.assign(this.rows, this.q.rows);
    } else if (was.strikes.length && v.strikes.length) {
      const row = Number(was.strikes[Math.min(Math.floor(this.shown / RH), was.strikes.length - 1)][0]);
      const above = s => s.filter(x => Number(x[0]) > row).length, d = (above(v.strikes) - above(was.strikes)) * RH;
      this.pos += d; this.shown += d;
    }
  }

  resize() { this.draw(); }

  // [x of each column, widths, gap], px and chars: the columns and their gaps in the width, by the table rules; all at their max: the rest is left over at the right
  layout(w) {
    const c = this.cols, avail = Math.floor((w - 2 * PAD + 0.01) / CW);
    const [widths, gap] = columns(c.start, c.kinds, c.maxes, avail, 2 * c.side, c.mins);
    const xs = [];
    let x = PAD;
    for (const n of widths) { xs.push(x); x += (n + gap) * CW; }
    return [xs, widths, gap];
  }

  // a row: the call side (from the left edge to half a gap past its last column), the strike (centered), the put side (to the right edge). texts: one per column; sides: [call, put] {s: its link symbol, itm, old} for a strike's row
  row(texts, widths, gap, xs, cls, sides) {
    const n = this.cols.side, row = h('div', 'orow ' + cls);
    const side = (k, i0) => {
      const el = h('div', 'side ' + (k ? 'put' : 'call'));
      for (let i = i0; i < i0 + n; i++) {
        const s = h('span', null, clip(texts[i], widths[i]));
        s.style.width = widths[i] * CW + 'px';
        if (i < i0 + n - 1) s.style.marginRight = gap * CW + 'px';
        el.append(s);
      }
      if (k) el.style.paddingLeft = gap * CW / 2 + 'px';
      else { el.style.paddingLeft = xs[0] + 'px'; el.style.width = xs[n] - gap * CW / 2 + 'px'; }
      const o = sides && sides[k];
      if (o) {
        el.dataset.s = o.s;
        if (o.itm) el.classList.add('itm');
        if (o.old) el.classList.add('old');
        // click on release; dragged onto a chart / options / trade panel, it takes the option
        el.addEventListener('pointerdown', e => carry(e, o.s, () => this.send('opt', { s: o.s }), { onDrop: (s, to) => this.drop(s, to) }));
      }
      return el;
    };
    const k = h('span', 'strike', clip(texts[n], widths[n]));
    k.style.width = (widths[n] + gap) * CW + 'px';
    row.append(side(0, 0), k, side(1, n + 1));
    return row;
  }

  draw() {
    const el = this.el, c = this.cols, ch = this.chain;
    const w0 = this.main.clientWidth, hh = this.main.clientHeight;
    if (!c || !ch || !w0) return;
    // optimal width: every column and gap at its max; past it the extra is empty space at the right
    const w = Math.min(w0, 2 * PAD + (c.maxes.reduce((a, b) => a + b, 0) + 2 * c.side * GAP_MAX) * CW);
    el.style.width = w + 'px';
    el.textContent = '';
    if (!ch.strikes.length) {
      if (ch.empty) el.append(h('div', 'empty', ch.empty));
      return this.see(0, 0);
    }
    const q = this.q && this.q.gen === ch.gen ? this.q : { rows: {}, atm: null };
    const atm = q.atm == null ? null : Math.min(q.atm, ch.strikes.length), n = ch.strikes.length;
    const lines = n + (atm == null ? 0 : 1);  // the strikes, and the price line between the strikes above / below it
    const body = Math.max(0, hh - RH);        // below the header
    // A list opens centered on the price, once. An index that isn't calculated (SPX overnight) first has only its old value, then the options' implied price ("~"), which is only right once the strikes next to it are quoted: the panel says when the price is one to stand on (q.settled). Centered on one that wasn't: once more on the first that is, and that is all. No timer, and never once the user has scrolled (rows moving by themselves under the pointer: a click on the wrong strike).
    if (this.settle && q.settled && atm != null) this.center = true;
    if (this.center && atm != null && hh > 1) {
      this.settle = this.center !== 'once' && !q.settled;
      this.pos = atm * RH - (body - RH) / 2; this.center = false;
    }
    [this.pos, this.shown] = scrollRows(this.pos, RH, lines * RH, body, this.shown);
    const [xs, widths, gap] = this.layout(w);
    el.classList.toggle('stale', !!q.stale);
    el.append(this.row(c.names, widths, gap, xs, 'head'));
    const rows = h('div', 'obody');
    el.append(rows);
    const first = this.shown / RH, last = Math.min(lines - 1, Math.floor((this.shown + body) / RH));
    const blank = c.names.map(() => '-');
    for (let r = first; r <= last; r++) {
      if (r === atm) { rows.append(h('div', 'orow price')); continue; }  // the line; its spot button comes last
      const i = atm != null && r > atm ? r - 1 : r, [k, call, put] = ch.strikes[i];
      const now = q.rows[k], v = now || this.rows[k] || blank, old = !now || v.length > 2 * c.side;
      const itm = q.itm && atm != null;
      const row = this.row([...v.slice(0, c.side), k, ...v.slice(c.side, 2 * c.side)], widths, gap, xs, '', [
        { s: call, old, itm: itm && i >= atm && !(i === atm && q.eq) }, { s: put, old, itm: itm && i < atm }]);
      row.dataset.k = k;
      rows.append(row);
    }
    if (atm != null) {  // the underlying's price, boxed like selected text, centered on the strike column
      const text = clip(q.spot, c.spot), b = h('div', 'spot' + (q.dim ? ' dim' : ''), text);
      b.style.left = xs[c.side] + (widths[c.side] - text.length) * CW / 2 - 4 + 'px';
      b.style.top = Math.max(0, Math.min(atm * RH - this.shown, body - RH)) + 1 + 'px';
      b.addEventListener('click', () => { this.center = 'once'; this.settle = false; this.draw(); });  // (asked for: here, and that is all)
      rows.append(b);
    }
    // the strikes on screen, for the panel to quote
    const sf = atm != null && first > atm ? first - 1 : first, sl = Math.min(n - 1, atm != null && last >= atm ? last - 1 : last);
    this.see(sf, Math.max(0, sl - sf + 1));
  }

  see(first, count) {
    this.seen = { gen: this.chain.gen, first, count };
    if (JSON.stringify(this.seen) === this.said) return;
    clearTimeout(this.sayJob);
    this.sayJob = setTimeout(() => this.say(), SEE_WAIT);
  }

  say(again = false) {
    if (!this.seen || (again && !this.said)) return;
    this.said = JSON.stringify(this.seen);
    this.send('see', { c: this.page, ...this.seen });
  }
}
