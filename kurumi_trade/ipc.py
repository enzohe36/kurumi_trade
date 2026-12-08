"""Messages between the main session, its widget processes and external controllers:
one JSON object per line over a Unix socket (paths.CONTROL_SOCK)."""
import json
import socket
import threading

from .paths import CONTROL_SOCK


class Connection:
    def __init__(self, sock):
        self.sock = sock
        self.rfile = sock.makefile("r", encoding="utf-8")
        self.wlock = threading.Lock()

    def send(self, msg):
        data = (json.dumps(msg) + "\n").encode()
        with self.wlock:
            try:
                self.sock.sendall(data)
            except OSError:
                pass  # peer gone; its reader notices

    def __iter__(self):
        """Incoming messages until the peer disconnects."""
        try:
            for line in self.rfile:
                if line.strip():
                    yield json.loads(line)
        except (OSError, ValueError):
            return

    def close(self):
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()


def connect(path=CONTROL_SOCK, timeout=None):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    s.connect(str(path))
    s.settimeout(None)
    return Connection(s)


def call(op, path=CONTROL_SOCK, timeout=5, **args):
    """One request to the main session; returns its reply dict."""
    c = connect(path, timeout)
    try:
        c.sock.settimeout(timeout)
        c.send({"op": op, **args})
        return next(iter(c), {"ok": False, "error": "no reply"})
    finally:
        c.close()


def serve(path, handle):
    """Accept connections on path in a background thread. handle(conn, msg) is called for every
    message (msg None once the peer disconnects); a non-None return value is sent as the reply."""
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(path))
    srv.listen()

    def client(conn):
        for msg in conn:
            reply = handle(conn, msg)
            if reply is not None:
                conn.send(reply)
        handle(conn, None)
        conn.close()

    def accept():
        while True:
            try:
                s, _ = srv.accept()
            except OSError:
                return  # server closed
            threading.Thread(target=client, args=(Connection(s),), daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()
    return srv
