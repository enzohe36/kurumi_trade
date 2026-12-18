// Orders: the list (panels/orders.py). A row click sends its symbol and order to the trade panels; x cancels.
import { View } from '../view.js';

export default class Orders extends View {
  constructor(win) {
    super(win);
    this.box('box');
    this.tbl = this.table({ row: k => this.send('row', { k }), x: k => this.send('x', { k }) });
  }

  part(name, value) {
    if (name === 'cols') this.tbl.setCols(value);
    else if (name === 'table') this.tbl.setData(value);
  }
}
