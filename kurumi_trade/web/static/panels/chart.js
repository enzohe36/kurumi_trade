// Chart: candles on a canvas (panels/chart.py sends the bars: all of them when the series is new or this view asks, then the ones that changed). Everything that follows the pointer is done here, from the bars held: zoom, panning through history, the crosshair, the → button back to the latest bars. Intraday times are the browser's local time; daily and weekly bars go by their UTC date (they are stamped at 00:00 UTC of the trade date).
import { View } from '../view.js';
import { clip, fit, CW } from '../ui.js';

const PERIODS = ['1m', '5m', '15m', '1h', '1d'];
// Zoom levels = slot width per bar in px, most zoomed in first: 12 (9 px candles) is the closest zoom, three steps in from the start (4: the smallest slot whose candles have a body); fractions below 1 show long history (no merging).
const LEVELS = [12, 8, 6, 4, 2, 1, 1 / 2, 1 / 4, 1 / 8, 1 / 16, 1 / 32, 1 / 64, 1 / 128];
const LINE_PX = 10;                  // px per line of a wheel that scrolls by lines (a trackpad's deltas are px already, at the system's speed)
const AXIS_CHARS = 8, AXIS_MAX = 10; // the price axis: its labels and tags this wide at the least width, a char wider per char of panel width, up to AXIS_MAX; a longer price is cut with "…" (never rounded)
const VOL_FRAC = 0.18, VOL_ALPHA = 0.35;  // volume height (fraction of plot) and opacity
const OHLCV_MIN = 4;                 // OHLCV fields shrink to this many chars ("O 7…")
const PAD_L = 0, PAD_T = 26, PAD_B = 22, END_W = 21, TEXT_INSET = 8, MARGIN = 4, HEAD_Y = 15;
const EXT_BG = '#171717', XH = '#6e6e6e', XH_BG = '#b8b8b8';  // behind extended-hours bars; the crosshair and its tags
const LABEL_GAP = 55;                // least distance between time label centers
const UNITS = [['m', 10], ['m', 20], ['m', 30], ['m', 60], ['m', 120], ['m', 240], ['m', 360], ['m', 720], ['d', 1], ['M', 1], ['M', 3], ['M', 6],
               ['y', 1], ['y', 2], ['y', 5], ['y', 10], ['y', 25]];  // time-axis labels: calendar-aligned, minutes always multiples of 10
const MONTHS = 'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split(' ');
const p2 = n => String(n).padStart(2, '0');

// Body width for a slot: odd (so the 1 px stick has a true center column), at most slot - 1 (always >= 1 px of space between bodies), closest to 70% of the slot. Slots under 4 px can't fit a 3 px body plus a gap, so bars are plain 1 px sticks.
export function bodyWidth(slot) {
  if (slot < 4) return 1;
  let best = 1;
  for (let w = 1; w < Math.floor(slot); w += 2) if (Math.abs(w - 0.7 * slot) < Math.abs(best - 0.7 * slot)) best = w;
  return best;
}

function blend(fg, bg, a) {
  const c = s => [1, 3, 5].map(i => parseInt(s.slice(i, i + 2), 16)), f = c(fg), b = c(bg);
  return '#' + f.map((x, i) => Math.round(x * a + b[i] * (1 - a)).toString(16).padStart(2, '0')).join('');
}

const unitOk = ([kind, n], pmin) => kind === 'm' ? pmin < 1440 && n % pmin === 0 : kind === 'd' ? pmin < 1440 : true;
const unitKey = ([kind, n], tm) => kind === 'm' ? tm.day * 1440 + Math.floor(tm.min / n) * n : kind === 'd' ? tm.day : kind === 'M' ? tm.y * 12 + Math.floor(tm.mo / n) : Math.floor(tm.y / n);
const mmdd = tm => `${p2(tm.mo + 1)}/${p2(tm.d)}/${tm.y}`;  // a date, as everywhere but the watchlist's column: with its year
function unitText([kind, n], tm) {
  if (kind === 'm') { const b = Math.floor(tm.min / n) * n; return b === 0 ? mmdd(tm) : `${p2(Math.floor(b / 60))}:${p2(b % 60)}`; }
  if (kind === 'd') return mmdd(tm);
  if (kind === 'M') { const m0 = Math.floor(tm.mo / n) * n; return m0 === 0 ? String(tm.y) : MONTHS[m0]; }
  return String(Math.floor(tm.y / n) * n);
}

export default class Chart extends View {
  constructor(win) {
    super(win);
    this.box('box', { grow: true });
    // at the right: bar sizes | trade (a trade panel takes this chart's symbol) | zoom
    this.setButtons([PERIODS.map(p => ({ id: p, text: p })), [{ id: 'trade', text: 'trade', shrink: 3 }], [{ id: '-', text: '-' }, { id: '+', text: '+' }]], id => {
      if (id === '-') this.zoom(1);
      else if (id === '+') this.zoom(-1);
      else if (id === 'trade') this.send('trade', {});
      else this.send('period', { period: id });
    });
    const css = getComputedStyle(document.documentElement), v = n => css.getPropertyValue('--' + n).trim();
    const C = this.C = { bg: v('bg'), fg: v('fg'), hi: v('hi'), dim: v('dim'), grid: v('grid'), hover: v('hover'), sel: v('sel'), up: v('up'), dn: v('dn') };
    C.vup = blend(C.up, C.bg, VOL_ALPHA); C.vdn = blend(C.dn, C.bg, VOL_ALPHA); C.vflat = blend(C.fg, C.bg, VOL_ALPHA);  // pre-blended with the background: volume looks semi-transparent and covers the grid
    this.font = '12px ' + getComputedStyle(document.body).fontFamily;
    this.cv = document.createElement('canvas');
    this.cv.style.cssText = 'position: absolute; left: 0; top: 0; width: 100%; height: 100%; display: block;';
    this.main.append(this.cv);
    this.ctx = this.cv.getContext('2d');
    this.bars = [];                   // [t, open, high, low, close, volume, extended], by time
    this.gen = null; this.vid = null; // the series the bars are of; the symbol and bar size the zoom and place belong to
    this.period = '1m'; this.pmin = 1;
    this.lvl = null;                  // index into LEVELS; null: the start level
    this.end = null;                  // time of the right-most visible bar; null: follow the live edge
    this.acc = 0;                     // scroll distance (px) not yet turned into whole bars
    this.mouse = null; this.geo = null; this.endRect = null; this.tms = new Map(); this.drawn = {};
    this.status = { live: false, word: 'loading', dec: 2, tick: null };
    this.cv.addEventListener('pointermove', e => { this.mouse = [e.offsetX, e.offsetY]; this.paint(); });
    this.cv.addEventListener('pointerleave', () => { this.mouse = null; this.paint(); });
    this.cv.addEventListener('pointerdown', e => { this.mouse = [e.offsetX, e.offsetY]; if (e.button === 0 && this.onEnd() && this.end != null) this.goLive(); });
    // two-finger scrolling pans through history, content following the fingers, at the system's speed
    this.cv.addEventListener('wheel', e => { e.preventDefault(); this.scroll(-(e.deltaX + e.deltaY) * (e.deltaMode === 1 ? LINE_PX : 1)); }, { passive: false });
    win.el.chart = this;              // (for reading what is drawn: state())
    this.send('hello', {});           // every bar, please
  }

  // ---- from the panel ----
  part(name, value) {
    if (name === 'period') for (const p of PERIODS) this.buttons.set(p, { sel: p === value });
    else if (name === 'status') { this.status = value; this.paint(); }
  }

  emit(m) {
    if (m.name !== 'bars') return;
    const b = m.b;
    if (m.full) {  // another series, or all of this one again: it replaces what is held
      this.gen = m.gen; this.period = m.period; this.pmin = m.pmin;
      if (m.vid !== this.vid) { this.vid = m.vid; this.lvl = null; this.end = null; this.acc = 0; }  // a new symbol or bar size: zoom and place start over
      this.bars = []; this.tms = new Map();
      for (let i = 0; i < b.length; i += 7) this.bars.push(b.slice(i, i + 7));
    } else {
      if (m.gen !== this.gen) return;  // (changes to a series this view doesn't hold: all of it is on its way)
      for (let i = 0; i < b.length; i += 7) {
        const row = b.slice(i, i + 7), k = this.index(row[0]);
        if (k < this.bars.length && this.bars[k][0] === row[0]) this.bars[k] = row;
        else if (k === this.bars.length) this.bars.push(row);
        else this.bars.splice(k, 0, row);
      }
    }
    this.paint();
  }

  resize() { this.paint(); }

  // the first bar at or after t
  index(t, after = false) {
    let lo = 0, hi = this.bars.length;
    while (lo < hi) { const mid = (lo + hi) >> 1, x = this.bars[mid][0]; if (x < t || (after && x === t)) lo = mid + 1; else hi = mid; }
    return lo;
  }

  // ---- zoom and place ----
  level() {
    if (this.lvl == null) this.lvl = Math.max(...LEVELS.map((s, k) => bodyWidth(s) > 1 ? k : -1));  // the smallest slot that still has a body wider than the stick
    return this.lvl;
  }

  plotW() { return this.main.clientWidth - PAD_L - this.padR(); }

  // the price axis: AXIS_CHARS at the panel's least width, a char wider per char past it, up to AXIS_MAX; 4 px, the chars, and the labels' right end TEXT_INSET from the panel's edge
  axisChars() {
    const cell = parseFloat(document.getElementById('desk')?.style.backgroundSize) || 49;
    const least = this.win.least[0] * cell - 2 * MARGIN;
    return Math.max(AXIS_CHARS, Math.min(AXIS_MAX, AXIS_CHARS + Math.floor((this.main.clientWidth - least) / CW)));
  }

  padR() { return 4 + this.axisChars() * CW + TEXT_INSET - MARGIN; }

  // how many bars fit across the plot at a zoom level
  fits(lvl) { return Math.floor(this.plotW() / LEVELS[lvl]); }

  // [start, end) of the visible bars
  window(nall) {
    const n = this.fits(this.level());
    let end = this.end == null ? nall : this.index(this.end, true);
    end = Math.min(nall, Math.max(end, Math.min(n, nall)));  // keep the view full at the oldest end
    return [Math.max(0, end - n), end];
  }

  zoom(dir) {  // +1 = zoom out (more bars), -1 = zoom in; the right edge stays put
    const lvl = this.level();
    if (dir > 0 && (lvl === LEVELS.length - 1 || this.fits(lvl) >= this.bars.length)) return;
    this.lvl = Math.max(0, Math.min(LEVELS.length - 1, lvl + dir));
    this.paint();
  }

  // content follows the fingers: a positive distance reveals older bars on the left
  scroll(px) {
    this.acc += px;
    const slot = LEVELS[this.level()], bars = Math.trunc(this.acc / slot);  // whole bars at the current zoom
    if (bars) { this.acc -= bars * slot; this.pan(-bars); }
  }

  pan(k) {  // k < 0 = back in time, k > 0 = forward
    const nall = this.bars.length;
    if (!nall) return;
    let [start, end] = this.window(nall);
    end = Math.max(Math.min(end - start, nall), end + k);
    this.end = end >= nall ? null : this.bars[end - 1][0];  // null: follow live
    this.paint();
  }

  // back to the latest bars: the view follows the live edge again (zoom unchanged)
  goLive() { this.end = null; this.acc = 0; this.paint(); }

  onEnd() {
    const r = this.endRect, m = this.mouse;
    return !!(r && m && r[0] <= m[0] && m[0] <= r[2] && r[1] <= m[1] && m[1] <= r[3]);
  }

  // ---- times ----
  // a bar's calendar fields: daily and weekly bars by their UTC date, intraday ones in local time
  tm(t) {
    let x = this.tms.get(t);
    if (!x) {
      const d = new Date(t), utc = this.pmin >= 1440;
      x = utc ? { y: d.getUTCFullYear(), mo: d.getUTCMonth(), d: d.getUTCDate(), min: d.getUTCHours() * 60 + d.getUTCMinutes() }
              : { y: d.getFullYear(), mo: d.getMonth(), d: d.getDate(), min: d.getHours() * 60 + d.getMinutes() };
      x.day = (x.y * 12 + x.mo) * 31 + x.d;
      this.tms.set(t, x);
    }
    return x;
  }

  // ---- drawing ----
  text(x, y, s, color, center = false) {  // each char in its own CW px cell, as the page's text; y: the line's middle
    const c = this.ctx;
    c.fillStyle = color;
    const x0 = center ? x - s.length * CW / 2 : x;
    for (let i = 0; i < s.length; i++) if (s[i] !== ' ') c.fillText(s[i], x0 + i * CW + CW / 2, y + 0.5);
  }

  rect(x0, y0, x1, y1, color) { this.ctx.fillStyle = color; this.ctx.fillRect(x0, y0, x1 - x0, y1 - y0); }

  hline(x0, x1, y, color, dash) {
    const c = this.ctx;
    c.strokeStyle = color; c.lineWidth = 1; c.setLineDash(dash);
    c.beginPath(); c.moveTo(x0, Math.round(y) + 0.5); c.lineTo(x1, Math.round(y) + 0.5); c.stroke();
    c.setLineDash([]);
  }

  // candle convention: green when the close is above the open, red below, neutral gray when equal
  color(o, c, volume = false) {
    const C = this.C;
    return c > o ? (volume ? C.vup : C.up) : c < o ? (volume ? C.vdn : C.dn) : (volume ? C.vflat : C.fg);
  }

  // the OHLCV row's fields for a canvas w wide, 2 chars apart: each at full width, or shrunk in proportion down to OHLCV_MIN chars with "…"
  ohlcv(bar, fp, w) {
    const fields = [`O ${fp(bar[1])}`, `H ${fp(bar[2])}`, `L ${fp(bar[3])}`, `C ${fp(bar[4])}`, `V ${bar[5].toFixed(0)}`];
    const avail = Math.floor((w - 2 * PAD_L) / CW) - 2 * (fields.length - 1);
    const widths = fit(fields.map(f => f.length), fields.map(() => OHLCV_MIN), avail);
    return fields.map((f, i) => clip(f, widths[i]).padEnd(widths[i])).join('  ').trimEnd();
  }

  paint() {
    const cv = this.cv, c = this.ctx, C = this.C, w = this.main.clientWidth, h = this.main.clientHeight, dpr = window.devicePixelRatio || 1;
    if (!w || !h) return;
    if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(h * dpr)) { cv.width = Math.round(w * dpr); cv.height = Math.round(h * dpr); }
    c.setTransform(dpr, 0, 0, dpr, 0, 0);
    c.clearRect(0, 0, w, h);
    c.font = this.font; c.textAlign = 'center'; c.textBaseline = 'middle';
    this.geo = null; this.endRect = null;
    const axis = this.axisChars(), padR = this.padR(), live = !!this.status.live;
    const D = this.drawn = { n: this.bars.length, gen: this.gen, period: this.period, live, axis, word: null, shown: 0, last: null, lastColor: null, header: null, headerColor: null,
                             labels: [], dates: [], prices: [], bands: 0, follow: this.end == null, slot: LEVELS[this.level()], cross: null, candles: [] };
    const pw = w - PAD_L - padR, ph = h - PAD_T - PAD_B;
    if (pw < 50 || ph < 50) return this.setButtonStates();
    const nall = this.bars.length, slot = LEVELS[this.level()], [i0, i1] = this.window(nall);
    const cands = this.bars.slice(i0, i1), n = cands.length;  // every bar, no subsampling
    D.shown = n;
    // no bars: a placeholder where they will be (progress or empty; details on the board); bars shown: no words (old ones dim)
    if (!n) {
      D.word = this.status.word || '';
      this.text(PAD_L, HEAD_Y, D.word, C.dim);
      return this.setButtonStates();
    }
    let lo = Infinity, hi = -Infinity, vmax = 0;
    for (const b of cands) { if (b[3] < lo) lo = b[3]; if (b[2] > hi) hi = b[2]; if (b[5] > vmax) vmax = b[5]; }
    const span = (hi - lo) || 1;
    lo -= span * 0.30; hi += span * 0.05;  // extra room at the bottom for volume
    const y = p => PAD_T + (hi - p) / (hi - lo) * ph;
    const bw = bodyWidth(slot), right = PAD_L + pw, left = right - n * slot;  // bars are right-aligned; every slot is exactly `slot` wide
    const off = Math.floor((slot - bw) / 2), mid = (bw - 1) / 2;
    const bx = cands.map((_, i) => Math.round(right - (n - i) * slot + off));  // body left edges
    const sx = bx.map(x => x + mid);                                            // 1 px stick columns
    const dec = this.status.dec ?? 2, fp = x => x.toFixed(dec);  // the same decimals everywhere in this frame
    const g = this.geo = { w, h, lo, hi, ph, step: slot, cands, left, sx, padR };

    // the crosshair: the bar under the pointer and the pointer's price, at the nearest tick; the axis labels its tags cover aren't drawn
    let xh = null;
    const m = this.mouse;
    if (m && PAD_L <= m[0] && m[0] <= w - padR && PAD_T <= m[1] && m[1] <= h - PAD_B) {
      const i = Math.min(n - 1, Math.max(0, Math.floor((m[0] - left) / slot)));
      let price = hi - (m[1] - PAD_T) / ph * (hi - lo);
      const t = this.status.tick || (Math.abs(price) >= 1 ? 0.01 : 0.0001);
      price = Math.round(price / t) * t;
      xh = { i, xc: sx[i], my: m[1], price, boxes: [[w - padR, m[1] - 9, w, m[1] + 9], [sx[i] - 50, h - PAD_B, sx[i] + 50, h]] };
    }
    const hidden = b => xh && xh.boxes.some(q => b[0] < q[2] && q[0] < b[2] && b[1] < q[3] && q[1] < b[3]);

    // extended hours: one gray band per run of consecutive out-of-session bars
    if (this.pmin < 1440) {
      for (let i = 0; i < n;) {
        if (!cands[i][6]) { i++; continue; }
        let j = i;
        while (j + 1 < n && cands[j + 1][6]) j++;
        this.rect(i === 0 ? PAD_L : Math.round(left + i * slot), PAD_T, Math.round(left + (j + 1) * slot), PAD_T + ph, EXT_BG);  // (i = 0: the leftover sliver too)
        D.bands++;
        i = j + 1;
      }
    }

    for (let j = 0; j < 6; j++) {  // price grid, drawn first so volume bars cover it
      const p = lo + (hi - lo) * j / 5, yy = y(p), s = clip(fp(p), axis);
      this.hline(PAD_L, w - padR, yy, C.grid, [1, 3]);
      D.prices.push(s);
      if (!hidden([w - padR + 4, yy - 8, w - padR + 4 + s.length * CW, yy + 8])) this.text(w - padR + 4, yy, s, C.fg);
    }

    // volume bars: over the grid, under the candles
    const vh = ph * VOL_FRAC, base = Math.round(PAD_T + ph);
    vmax = vmax || 1;
    for (let i = 0; i < n; i++) {
      const b = cands[i];
      if (b[5] > 0) this.rect(bx[i], Math.round(base - b[5] / vmax * vh), bx[i] + bw, base, this.color(b[1], b[4], true));
    }

    // candles: a 1 px stick, and a body where the slot has room for one
    for (let i = 0; i < n; i++) {
      const b = cands[i], col = this.color(b[1], b[4]);
      this.rect(sx[i], Math.round(y(b[2])), sx[i] + 1, Math.round(y(b[3])) + 1, col);
      if (bw > 1) {
        const yt = Math.round(y(Math.max(b[1], b[4])));
        this.rect(bx[i], yt, bx[i] + bw, Math.max(Math.round(y(Math.min(b[1], b[4]))), yt + 1), col);
      }
    }
    if (n <= 400) D.candles = cands.map((b, i) => [bx[i], bw, this.color(b[1], b[4])]);
    this.timeLabels(g, hidden);

    const last = this.bars[nall - 1];  // the live last bar, even when paged back
    const col = live ? this.color(last[1], last[4]) : C.dim;  // feed down / silent: the price isn't current
    const shown = xh ? cands[xh.i] : last;
    D.header = this.ohlcv(shown, fp, w); D.headerColor = xh ? this.color(shown[1], shown[4]) : col;
    this.text(PAD_L, HEAD_Y, D.header, D.headerColor);
    if (lo <= last[4] && last[4] <= hi) {  // last-price line only when it falls inside the visible range
      const yy = Math.round(y(last[4]));
      this.hline(PAD_L, w - padR, yy, col, [2, 3]);
      this.rect(w - padR, yy - 9, w, yy + 10, col);
      D.last = clip(fp(last[4]), axis); D.lastColor = col;
      this.text(w - padR + 4, yy, D.last, C.bg);
    }

    // the → button: at the right end of the time axis, just left of the price axis; the top buttons' color and hover; grayed out (does nothing) while the view follows the live edge, as the zoom buttons at their limit
    const x1 = w - padR, y0 = h - PAD_B;
    this.endRect = [x1 - END_W, y0 + 2, x1, h - 2];
    const on = this.end != null, hover = on && this.onEnd();
    this.rect(...this.endRect, hover ? C.hover : C.bg);
    this.text((this.endRect[0] + x1) / 2, (y0 + h) / 2, '→', on ? (hover ? C.hi : C.fg) : C.dim, true);
    D.endOn = on;

    if (xh) {
      const xc = xh.xc, my = xh.my, t = cands[xh.i][0], tm = this.tm(t);
      c.strokeStyle = XH; c.lineWidth = 1; c.setLineDash([2, 4]);
      c.beginPath(); c.moveTo(xc + 0.5, PAD_T); c.lineTo(xc + 0.5, h - PAD_B); c.stroke();  // exactly the stick's column
      c.setLineDash([]);
      this.hline(PAD_L, w - padR, my, XH, [2, 4]);
      this.rect(w - padR, my - 9, w, my + 10, XH_BG);
      const price = clip(fp(xh.price), axis);
      this.text(w - padR + 4, my, price, C.bg);
      // (dates: MM/DD, with the year MM/DD/YYYY)
      const when = this.pmin >= 1440 ? mmdd(tm) : `${mmdd(tm)} ${p2(Math.floor(tm.min / 60))}:${p2(tm.min % 60)}`;
      const hw = Math.ceil(when.length * CW / 2) + 6;
      this.rect(xc - hw, h - PAD_B, xc + hw + 1, h, XH_BG);
      this.text(xc + 0.5, h - PAD_B / 2, when, C.bg, true);
      D.cross = { price, when, i: i0 + xh.i };
    }
    this.setButtonStates();
  }

  timeLabels(g, hidden) {
    const { w, h, cands, sx, padR } = g, n = cands.length, C = this.C, D = this.drawn;
    const tms = cands.map(b => this.tm(b[0]));
    const maxLabels = Math.max(1, (w - PAD_L - padR) / 70);
    let u, keys;
    for (u of UNITS.filter(x => unitOk(x, this.pmin))) {
      keys = tms.map(tm => unitKey(u, tm));
      let changes = 0;
      for (let i = 1; i < n; i++) if (keys[i] !== keys[i - 1]) changes++;
      if (changes <= maxLabels) break;
    }
    const intraday = this.pmin < 1440;
    const loX = PAD_L + 20, hiX = w - padR - END_W - 20;  // clear of the → button
    const placed = new Map();  // bar index -> text
    const place = (i, text) => {
      const xc = sx[i] + 0.5;
      const apart = j => Math.max(LABEL_GAP, (text.length + placed.get(j).length) / 2 * CW + 12);  // (a date is wider than a time: their texts 12 px apart at least)
      if (loX <= xc && xc <= hiX && [...placed.keys()].every(j => Math.abs(xc - (sx[j] + 0.5)) >= apart(j))) placed.set(i, text);
    };
    if (intraday) for (let i = 1; i < n; i++) if (tms[i].day !== tms[i - 1].day) place(i, mmdd(tms[i]));  // first bar of each new day (midnight or after a session break): the date
    for (let i = 1; i < n; i++) if (keys[i] !== keys[i - 1] && !placed.has(i)) place(i, unitText(u, tms[i]));  // regular unit boundaries fill the remaining space
    if (intraday && placed.size) {  // the left-most label always says which day the frame starts on
      const first = Math.min(...placed.keys());
      placed.set(first, mmdd(tms[first]));
      for (const j of [...placed.keys()]) if (j !== first && Math.abs(sx[j] - sx[first]) < (placed.get(first).length + placed.get(j).length) / 2 * CW + 12) placed.delete(j);  // (the date is wider than the time it replaced: a label it would run into goes)
    }
    for (const [i, text] of [...placed].sort((a, b) => a[0] - b[0])) {
      const date = intraday && text.includes('/');  // MM/DD labels: boxed as selected text
      const xc = sx[i] + 0.5, half = text.length * CW / 2, yy = h - PAD_B + 4 + 7;
      D.labels.push(text);
      if (date) D.dates.push(text);
      if (hidden([xc - half - 1, yy - 8, xc + half + 1, yy + 8])) continue;
      if (date) this.rect(Math.round(xc - half) - 1, yy - 8, Math.round(xc + half) + 1, yy + 8, C.sel);
      this.text(Math.round(xc - half), yy, text, date ? C.hi : C.fg);
    }
  }

  // zoom out is off once all history fits (or at the widest level), zoom in at the closest
  setButtonStates() {
    const lvl = this.level();
    this.buttons.set('-', { off: lvl === LEVELS.length - 1 || this.fits(lvl) >= this.bars.length });
    this.buttons.set('+', { off: lvl === 0 });
  }

  // what is drawn now, for reading (tests): bars held and shown, the placeholder word, the header, the last-price label and its color, the axis' labels, the crosshair's tags
  state() { this.paint(); return { ...this.drawn, lvl: this.lvl, end: this.end, mouse: this.mouse, buttons: Object.fromEntries(Object.entries(this.buttons.b).map(([k, b]) => [k, { text: b.el.textContent, off: b.off, sel: b.el.classList.contains('sel') }])) }; }
}
