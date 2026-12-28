"""Let several programs use one instrument.

USB and Bluetooth give an instrument to one program at a time. The program that has it (the
window, or `watch` / `log`) also listens on a socket in the user's home folder,
and the others send their commands through it. Only this user can connect.

Protocol: one JSON object per line. {"q": "READ?", "t": 8} is answered by
{"b": "<reply in base64>"} (null when there is none) or
{"e": "<kind>", "m": "<message>"}.
"""

import base64
import json
import os
import socket
import threading
from pathlib import Path

from ..errors import BY_KIND, CompanionError, DeviceBusy, TransportError
from . import Transport

SUPPORTED = hasattr(socket, "AF_UNIX")
_MAX_LINE = 4096


def socket_path(name):
    base = Path(os.environ.get("BENCHBUDDY_DIR") or Path.home() / ".benchbuddy")
    return base / f"{name}.sock"


class ShareServer:
    """Serves `transport` to other programs until closed. `check` vets each message."""

    def __init__(self, transport, path, check):
        self._transport, self._path, self._check = transport, path, check
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(path.parent, 0o700)
        # Holding the USB interface (or the one Bluetooth connection) makes this the only owner: a socket file
        # that is still there was left by a program that crashed.
        path.unlink(missing_ok=True)
        self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._sock.bind(str(path))
        os.chmod(path, 0o600)
        self._inode = path.stat().st_ino
        self._sock.listen(8)
        self._clients = set()
        self._closed = False
        threading.Thread(target=self._accept, daemon=True).start()

    @property
    def in_use(self):
        return bool(self._clients)

    def _accept(self):
        while True:
            try:
                conn, _ = self._sock.accept()
            except OSError:
                return
            if self._closed:
                conn.close()
                return
            self._clients.add(conn)
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        try:
            with conn, conn.makefile("rwb") as f:
                while line := f.readline(_MAX_LINE):
                    f.write(json.dumps(self._answer(line)).encode() + b"\n")
                    f.flush()
        except (OSError, ValueError):
            pass
        finally:
            self._clients.discard(conn)

    def _answer(self, line):
        try:
            req = json.loads(line)
            message, timeout = str(req["q"]), min(float(req.get("t", 8)), 30.0)
            self._check(message)
            reply = self._transport.query_bytes(message, timeout)
            return {"b": None if reply is None else base64.b64encode(reply).decode()}
        except CompanionError as e:
            return {"e": e.kind, "m": str(e)}
        except (ValueError, KeyError, TypeError):
            return {"e": "error", "m": "Bad request."}

    def close(self):
        self._closed = True
        try:
            if self._path.stat().st_ino == self._inode:
                self._path.unlink()
        except OSError:
            pass
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._sock.close()
        for conn in list(self._clients):
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


class SharedLink(Transport):
    """Transport that goes through the program that holds the meter."""

    def __init__(self, path):
        self._lock = threading.Lock()
        self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            self._sock.connect(str(path))
        except OSError as e:
            self._sock.close()
            raise DeviceBusy("Another program is using the instrument, and it does not share it. Close it and try again.") from e
        self._file = self._sock.makefile("rwb")

    def query_bytes(self, message, timeout=8.0):
        with self._lock:
            try:
                self._sock.settimeout(timeout + 10)  # others may be ahead in the queue
                self._file.write(json.dumps({"q": message, "t": timeout}).encode() + b"\n")
                self._file.flush()
                line = self._file.readline()
            except (OSError, ValueError) as e:
                raise TransportError("The program sharing the instrument stopped answering.") from e
        if not line:
            raise TransportError("The program sharing the instrument was closed.")
        answer = json.loads(line)
        if "e" in answer:
            raise BY_KIND.get(answer["e"], CompanionError)(answer.get("m", "Unknown error."))
        return None if answer["b"] is None else base64.b64decode(answer["b"])

    def close(self):
        for thing in (self._file, self._sock):
            try:
                thing.close()
            except OSError:
                pass
