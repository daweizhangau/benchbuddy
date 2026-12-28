"""The meter on its own thread, for the tabs that show it."""

import queue
import threading
import time

from PySide6.QtCore import QObject, Signal

from ..devices import dm40
from ..errors import CompanionError, DeviceNotFound


class Link(QObject):
    """Talks to the meter on its own thread and reports through signals."""

    connected = Signal(dict, bool)  # info, shared through another program
    disconnected = Signal(str)
    reading = Signal(object)
    rate = Signal(str)
    wave = Signal(object)
    scope = Signal(dict, dict, bool)  # settings, measurements, after a change made here
    captured = Signal(str)
    generator = Signal(object, bool)  # state, after a change made here
    failed = Signal(str)

    def __init__(self, simulate, bluetooth=False):
        super().__init__()
        self.simulate = simulate
        self.bluetooth = bluetooth  # a change makes it connect again
        self.view = "meter"  # the tab shown: only that is read, plus the meter while recording
        self.recording = False
        self._slow_due = 0.0
        self._jobs = queue.SimpleQueue()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._thread.start()

    def stop(self, wait=6):
        """Let go of the meter. With wait=0 this only asks for it."""
        self._stop.set()
        self._thread.join(wait)

    @property
    def stopping(self):
        """Whether a long job should give up, because the window closes."""
        return self._stop.is_set()

    def do(self, job):
        """Run job(meter) between two readings."""
        self._jobs.put(job)

    def _run(self):
        while not self._stop.is_set():
            meter = None
            bluetooth = self.bluetooth
            try:
                if bluetooth:
                    self.disconnected.emit("Connecting over Bluetooth…")
                meter = dm40.open_device(serve=True, simulate=self.simulate, bluetooth=bluetooth, stop=self._stop)
                info = meter.info()
                self.connected.emit(info, meter.shared)
                self.rate.emit(meter.rate())
                self._slow_due = 0.0
                while not self._jobs.empty():
                    self._jobs.get()  # clicks made while there was no meter
                while not self._stop.is_set() and self.bluetooth == bluetooth:
                    self._step(meter)
            except CompanionError as e:
                self.disconnected.emit("Looking for a DM40. Plug it in and switch it on." if isinstance(e, DeviceNotFound) and not bluetooth else str(e))
                self._stop.wait(5 if bluetooth else 1.5)
            finally:
                if meter:
                    meter.close()

    def _step(self, meter):
        changed = False
        while not self._jobs.empty():
            changed = True
            try:
                self._jobs.get()(meter)
            except CompanionError as e:
                if e.kind not in ("instrument", "refused"):
                    raise
                self.failed.emit(str(e))
        asked = time.monotonic()
        view = self.view
        if view == "meter" and changed:
            self.rate.emit(meter.rate())
        if view == "meter" or self.recording:
            self.reading.emit(meter.read())
        if view == "scope":
            self.wave.emit(meter.scope.screen())
        # Settings can also change on the meter itself: look twice a second.
        if view in ("scope", "generator") and (changed or asked >= self._slow_due):
            self._slow_due = asked + 0.5
            if view == "scope":
                self.scope.emit(meter.scope.settings(), meter.scope.measure(), changed)
            else:
                self.generator.emit(meter.generator.state(), changed)
        self._stop.wait(max(0, asked + 0.05 - time.monotonic()))  # some states answer at once
