// The page's connection to the server: one WebSocket, the login token first. Every message from the server is a sign of life; a beat comes every half second.
export const net = {
  ws: null,
  seen: 0,        // the last beat's number: sent back with every event, so the server can tell a page that is behind
  last: 0,        // when the last message came (performance.now())
  on: null,       // on(msg): the app's handler
  up: false,

  send(m) {
    if (this.ws && this.ws.readyState === 1) this.ws.send(JSON.stringify(m));
  },

  ev(id, ev, data) {
    this.send({ op: 'ev', id, ev, seen: this.seen, ...data });
  },
};
