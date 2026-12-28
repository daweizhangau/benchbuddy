"""A lock that serves waiting threads in order.

A plain Lock lets a polling loop take the link again before a waiting thread
wakes up, which would starve other programs that share the meter.
"""

import threading
from collections import deque


class FairLock:
    def __init__(self):
        self._mutex = threading.Lock()
        self._waiting = deque()
        self._held = False

    def __enter__(self):
        with self._mutex:
            if not self._held:
                self._held = True
                return self
            turn = threading.Event()
            self._waiting.append(turn)
        turn.wait()
        return self

    def __exit__(self, *exc):
        with self._mutex:
            if self._waiting:
                self._waiting.popleft().set()  # hand over, still held
            else:
                self._held = False
