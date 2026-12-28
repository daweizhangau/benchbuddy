"""Just enough of an MQTT 3.1.1 broker to test a client that only publishes."""

import socket
import struct
import threading


class MiniBroker:
    def __init__(self, login=None):
        self.login = login  # (user, password), or None to let anyone in
        self.messages = []  # (topic, payload, retained), wills included
        self.subscribed = False
        self._news = threading.Condition()
        self._sock = socket.create_server(("127.0.0.1", 0))
        self.port = self._sock.getsockname()[1]
        self.links = []
        threading.Thread(target=self._accept, daemon=True).start()

    def retained(self):
        kept = {}
        for topic, payload, retain in list(self.messages):
            if retain:
                kept[topic] = payload
        return {t: p for t, p in kept.items() if p}

    def wait(self, true, seconds=5):
        """Wait until true(self); a test fails when it does not come."""
        with self._news:
            assert self._news.wait_for(lambda: true(self), seconds), self.messages

    def drop(self):
        """Cut every connection, as a network failure does."""
        for link in self.links:
            try:
                link.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def close(self):
        try:
            self._sock.shutdown(socket.SHUT_RDWR)  # on Linux, closing it alone leaves accept() waiting for one more
        except OSError:
            pass  # not possible on a Mac, and not needed
        self._sock.close()
        self.drop()

    def _add(self, *message):
        with self._news:
            self.messages.append(message)
            self._news.notify_all()

    def _accept(self):
        while True:
            try:
                conn, _ = self._sock.accept()
            except OSError:
                return
            self.links.append(conn)
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        will = None
        with conn, conn.makefile("rb") as f:
            try:
                while head := f.read(1):
                    size = shift = 0
                    while True:
                        b = f.read(1)[0]
                        size |= (b & 127) << shift
                        shift += 7
                        if b < 128:
                            break
                    kind, body = head[0] >> 4, f.read(size)
                    if kind == 1:
                        will, ok = self._connect(body)
                        conn.sendall(bytes([0x20, 2, 0, 0 if ok else 5]))
                        if not ok:
                            will = None
                            return
                    elif kind == 3:
                        n = struct.unpack(">H", body[:2])[0]
                        topic, rest = body[2 : 2 + n].decode(), body[2 + n :]
                        if head[0] >> 1 & 3:
                            conn.sendall(b"\x40\x02" + rest[:2])
                            rest = rest[2:]
                        self._add(topic, rest.decode(), bool(head[0] & 1))
                    elif kind == 8:
                        self.subscribed = True
                    elif kind == 12:
                        conn.sendall(b"\xd0\x00")
                    elif kind == 14:
                        will = None
                        return
            except (OSError, IndexError):
                pass
            finally:
                if will:
                    self._add(*will)

    def _connect(self, body):
        flags, fields, at = body[7], [], 10
        while at < len(body):
            n = struct.unpack(">H", body[at : at + 2])[0]
            fields.append(body[at + 2 : at + 2 + n].decode())
            at += 2 + n
        fields.pop(0)  # the client's name
        will = (fields.pop(0), fields.pop(0), bool(flags & 0x20)) if flags & 4 else None
        return will, self.login in (None, tuple(fields))
