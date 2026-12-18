// Watchlist: the list box, the symbol box (adds), the rows with quotes; x deletes, a drag reorders (panels/watchlist.py).
import { View } from '../view.js';
import { h, Dropdown, entry } from '../ui.js';

const NEW = '\u0000new', DEL = '\u0000del';

export default class Watchlist extends View {
  constructor(win) {
    super(win);
    this.dd = new Dropdown(this.left, 'w-list', v => this.pickList(v), 'watchlist');
    this.name = entry(null, 'w-list', 'name');  // "new…": the new list's name, in place of the list box
    this.name.input.addEventListener('keydown', e => {
      if (e.key === 'Enter') { const name = this.name.input.value.trim(); this.endNew(); if (name) this.send('newlist', { name }); }
      else if (e.key === 'Escape') this.endNew();
    });
    this.name.input.addEventListener('blur', () => this.endNew());
    this.symbol = this.box('box', { grow: true });
    this.confirm = h('div', 'txt red');  // "delete <list>?" yes / no, in place of the boxes
    this.list = null;
    this.tbl = this.table({
      row: k => this.send('row', { k }), x: k => this.send('x', { k }), move: (k, gap) => this.send('move', { k, gap }),
    });
  }

  part(name, v) {
    if (name === 'cols') this.tbl.setCols(v);
    else if (name === 'table') this.tbl.setData(v);
    else if (name === 'lists') {
      this.list = v.list;
      const names = v.names.map(n => [n, n]);
      this.dd.set({ choices: [...names, [NEW, 'new…'], ...(v.names.includes(v.list) ? [[DEL, 'delete…']] : [])], value: v.list });
    }
  }

  pickList(v) {
    if (v === NEW) {
      this.dd.set({ value: this.list });
      this.dd.box.replaceWith(this.name.box);
      this.name.input.value = '';
      this.name.input.focus();
    } else if (v === DEL) {
      this.dd.set({ value: this.list });
      if (!this.list) return;
      this.confirm.textContent = `delete ${this.list}?`;
      this.dd.box.remove(); this.symbol.box.remove();
      this.left.append(this.confirm);
      this.setButtons([[{ id: 'yes', text: 'yes' }, { id: 'no', text: 'no' }]], id => {
        this.endConfirm();
        if (id === 'yes') this.send('dellist', {});
      });
    } else this.send('list', { name: v });
  }

  endNew() {
    if (this.name.box.isConnected) this.name.box.replaceWith(this.dd.box);
  }

  endConfirm() {
    this.confirm.remove();
    this.buttons.el.remove();
    this.buttons = null;
    this.left.append(this.dd.box, this.symbol.box);
    this.fitTop();
  }
}
