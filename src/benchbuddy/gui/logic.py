"""Logic tab: the DL16 logic analyzer. It has its own link, so it works without a meter."""

import queue
import threading
from datetime import datetime
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QEvent, QObject, QStandardPaths, Qt, Signal
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..devices import dl16
from ..errors import CompanionError
from .bench import eng, note

TIMES = (1e-4, 1e-3, 5e-3, 1e-2, 5e-2, 0.1, 0.5, 1, 5, 10, 60)
RELEASE = 5  # s without a capture before other programs can have the analyzer
PRESETS = {  # name: rate, length
    "Most signals (100 Hz to 2 MHz)": (20_000_000, 0.1),
    "Slow (below 100 Hz)": (1_000_000, 5),
    "Fast (above 2 MHz)": (250_000_000, 0.01),
}
LIVE_EDGES = 2_000_000  # a recording with more is only drawn when it is done
LIVE_SPAN = 2  # s in view while recording
HEIGHT = 0.7  # of a trace; the rest is the gap to the next one


class LogicLink(QObject):
    """Runs captures on its own thread."""

    state = Signal(str)
    captured = Signal(object)
    live = Signal(object)  # a continuous recording so far
    failed = Signal(str)
    saved = Signal(str)

    def __init__(self, simulate):
        super().__init__()
        self._simulate = simulate
        self._jobs = queue.SimpleQueue()
        self._analyzer = None
        self._stopped = threading.Event()
        self._thread = None

    def capture(self, **settings):
        self._stopped.clear()
        self._put(lambda: self._capture(settings))

    def save(self, recording, path):
        def job():
            recording.save(path)
            self.saved.emit(f"Saved {Path(path).name}")

        self._put(job)

    def interrupt(self):
        self._stopped.set()
        if analyzer := self._analyzer:
            analyzer.cancel()

    def stop(self, wait=6):
        """Let go of the analyzer. With wait=0 this only asks for it."""
        self.interrupt()
        if self._thread:
            self._jobs.put(None)
            self._thread.join(wait)

    def _put(self, job):
        if not self._thread:
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
        self._jobs.put(job)

    def _capture(self, settings):
        if not self._analyzer:
            self.state.emit("Connecting to the analyzer…")
            self._analyzer = dl16.open_device(simulate=self._simulate)
        if self._stopped.is_set():
            raise CompanionError("Capture stopped.")
        if settings["seconds"] is None:
            self._record(settings)
            return
        self.state.emit("Waiting for the trigger…" if settings["trigger"] else "Recording…")
        self.captured.emit(self._analyzer.capture(**settings))

    def _record(self, settings):
        shown = 0

        def progress(seconds, recording):
            nonlocal shown
            if seconds - shown < 1:
                return
            shown = seconds
            self.state.emit(f"Recording, {seconds:.0f} s. Press Stop to end and keep it.")
            so_far = recording()
            if sum(s.nedges for s in so_far.signals.values()) < LIVE_EDGES:
                self.live.emit(so_far)

        rec = self._analyzer.record(settings["rate"], settings["channels"], settings["threshold"], None, self._stopped, progress)
        if rec.problem:
            self._release()  # so that the next one starts afresh
        self.captured.emit(rec)

    def _run(self):
        while True:
            try:
                job = self._jobs.get(timeout=RELEASE if self._analyzer else None)
            except queue.Empty:
                self._release()
                continue
            if job is None:
                self._release()
                return
            try:
                job()
            except CompanionError as e:
                if e.kind == "link":
                    self._release()
                self.failed.emit(str(e))

    def _release(self):
        analyzer, self._analyzer = self._analyzer, None
        if analyzer:
            analyzer.close()


def interesting(rec, channel=None):
    """(start, end) in seconds around a few cycles of a channel, or None if nothing changes.

    Without a channel: the first with a steady frequency, else the first that changes.
    """
    active = [c for c, s in rec.signals.items() if s.nedges and channel in (None, c)]
    if not active:
        return None
    steady = [c for c in active if rec.signals[c].stats(rec.rate).get("periodic")]
    edges = rec.signals[(steady or active)[0]].e.astype(np.int64)
    count = 10 if steady else 40  # 5 cycles, or a few bytes on a bus
    first = int(np.searchsorted(edges, rec.trigger or 0))
    first = max(0, min(first, len(edges) - 1 - count))
    shown = edges[first : first + count + 1]
    margin = max((shown[-1] - shown[0]) * 0.05, 8) if len(shown) > 1 else rec.samples * 0.05
    return max(0, shown[0] - margin) / rec.rate, min(rec.samples, shown[-1] + margin) / rec.rate


class LogicTab(QWidget):
    def __init__(self, simulate):
        super().__init__()
        self.link = LogicLink(simulate)
        self._rec = None
        self._busy = False
        self._live = False  # showing a recording that still goes on
        self._curves = {}

        self._state = QLabel("No capture yet")
        self._state.setWordWrap(True)
        self._go = QPushButton("Capture")
        self._go.clicked.connect(self._toggle)
        self._repeat = QCheckBox("Repeat")
        self._repeat.setToolTip("Capture again and again until Stop")
        zoom_in, zoom_out = QPushButton("+"), QPushButton("−")
        for b, text, factor in ((zoom_out, "Zoom out", 2), (zoom_in, "Zoom in", 0.5)):
            b.setToolTip(text)
            b.setAccessibleName(text)
            b.setFixedWidth(40)
            b.clicked.connect(lambda _=False, f=factor: self._zoom(f))
        find = QPushButton("Zoom to signal")
        find.setToolTip("A few cycles of the first channel with a signal. Double-click a trace to choose that one.")
        find.clicked.connect(lambda: self._find())
        fit = QPushButton("Show all")
        fit.setToolTip("The whole capture")
        fit.clicked.connect(self._fit)
        self._save = QPushButton("Save…")
        self._save.setToolTip("As .sr for PulseView, .vcd or .csv")
        self._save.setEnabled(False)
        self._save.clicked.connect(self._choose_file)
        top = QHBoxLayout()
        top.addWidget(self._state, 1)
        for w in (self._repeat, self._go, self._save):
            top.addWidget(w)
        view = QHBoxLayout()
        view.addWidget(note("Pinch or scroll to zoom, scroll sideways or drag to move."), 1)
        for w in (zoom_out, zoom_in, find, fit):
            view.addWidget(w)

        self._plot = pg.PlotWidget()
        self._plot.setMouseEnabled(x=True, y=False)
        self._plot.hideButtons()
        self._plot.setMenuEnabled(False)
        self._plot.showGrid(x=True, y=False, alpha=0.25)
        self._plot.setLabel("bottom", units="s")
        self._plot.showAxis("right")
        self._plot.getAxis("left").setWidth(44)
        self._plot.getAxis("right").setWidth(130)
        self._plot.setMinimumHeight(300)
        self._mark = pg.InfiniteLine(angle=90, movable=False)
        self._mark.hide()
        self._plot.addItem(self._mark, ignoreBounds=True)
        self._plot.getViewBox().sigXRangeChanged.connect(lambda *_: self._draw())
        self._plot.getViewBox().sigResized.connect(lambda *_: self._draw())

        self._plot.viewport().installEventFilter(self)

        self._preset = QComboBox()
        for name, values in PRESETS.items():
            self._preset.addItem(name, values)
        self._preset.addItem("Custom", None)
        self._preset.setToolTip("Sets the rate and the length")
        self._preset.activated.connect(self._use_preset)
        self._rate = QComboBox()
        for r in dl16.RATES:
            self._rate.addItem(f"{r // 1_000_000} MHz", r)
        self._rate.setCurrentIndex(self._rate.findData(20_000_000))
        self._time = QComboBox()
        for t in TIMES:
            self._time.addItem(eng(t, "s"), t)
        self._time.addItem("Until I stop it", None)
        self._time.setCurrentIndex(TIMES.index(0.1))
        self._time.setToolTip("Until I stop it: without a gap and without a trigger, at up to 20 MHz with all channels")
        for box in (self._rate, self._time):
            box.currentIndexChanged.connect(self._match_preset)
        self._channels = QLineEdit("0-15")
        self._channels.setToolTip("Such as 0-3,8. Fewer channels allow a longer capture.")
        self._threshold = QDoubleSpinBox()
        self._threshold.setRange(-5, 5)
        self._threshold.setDecimals(1)
        self._threshold.setSingleStep(0.1)
        self._threshold.setValue(1.6)
        self._threshold.setSuffix(" V")
        self._threshold.setToolTip("An input above this is high. About half the supply: 1.6 V for 3.3 V logic, 2.5 V for 5 V.")
        self._trigger = QComboBox()
        self._trigger.addItem("Off", None)
        for c in dl16.CHANNELS:
            self._trigger.addItem(f"Channel {c}", c)
        self._kind = QComboBox()
        for key, text in {"rising": "Rising", "falling": "Falling", "edge": "Either edge", "high": "High", "low": "Low"}.items():
            self._kind.addItem(text, key)
        self._wait = QDoubleSpinBox()
        self._wait.setRange(1, 3600)
        self._wait.setDecimals(0)
        self._wait.setValue(10)
        self._wait.setSuffix(" s")
        for w in (self._kind, self._wait):
            w.setEnabled(False)
            self._trigger.currentIndexChanged.connect(lambda i, w=w: w.setEnabled(i > 0))
        self._time.currentIndexChanged.connect(self._choose_length)
        grid = QGridLayout()
        for i, (text, w) in enumerate((
            ("Signal", self._preset), ("Rate", self._rate), ("Length", self._time), ("Channels", self._channels), ("Threshold", self._threshold),
            ("Trigger on", self._trigger), ("Edge", self._kind), ("Wait up to", self._wait),
        )):
            label = QLabel(text)
            label.setBuddy(w)
            grid.addWidget(label, i // 4, i % 4 * 2, Qt.AlignRight)
            grid.addWidget(w, i // 4, i % 4 * 2 + 1)
            grid.setColumnStretch(i % 4 * 2 + 1, 1)

        col = QVBoxLayout(self)
        col.setContentsMargins(16, 14, 16, 10)
        col.setSpacing(10)
        col.addLayout(top)
        col.addWidget(self._plot, 1)
        col.addLayout(view)
        col.addLayout(grid)
        col.addWidget(note(dl16.GROUND_NOTE))
        self.theme()
        self.link.state.connect(self._state.setText)
        self.link.captured.connect(self._on_captured)
        self.link.live.connect(self._on_live)
        self.link.failed.connect(self._on_failed)
        self.link.saved.connect(self._state.setText)

    def choices(self):
        """What the window remembers of this tab. The length comes before the trigger, which it can switch off."""
        return {
            "length": self._time, "rate": self._rate, "channels": self._channels, "threshold": self._threshold,
            "trigger": self._trigger, "edge": self._kind, "wait": self._wait,
        }

    def stop(self, wait=6):
        self.link.stop(wait)

    def theme(self):
        p = self.palette()
        dark = p.color(QPalette.Base).lightness() < 128
        self._plot.setBackground(p.color(QPalette.Base))
        for side in ("left", "bottom", "right"):
            self._plot.getAxis(side).setPen(p.color(QPalette.Mid))
            self._plot.getAxis(side).setTextPen(p.color(QPalette.Text))
        self._pen = pg.mkPen("#5aa9ff" if dark else "#1463c4", width=1)
        self._mark.setPen(pg.mkPen("#ff9d5c" if dark else "#b3420a", style=Qt.DashLine))
        for curve in self._curves.values():
            curve.setPen(self._pen)

    # Controls

    def _toggle(self):
        if self._busy:
            self._repeat.setChecked(False)
            self.link.interrupt()
        else:
            self._capture()

    def _capture(self):
        try:
            channels = dl16.parse_channels(self._channels.text())
        except ValueError as e:
            self._on_failed(str(e))
            return
        on = self._trigger.currentData()
        self._set_busy(True)
        self.link.capture(
            rate=self._rate.currentData(), seconds=self._time.currentData(), channels=channels,
            threshold=self._threshold.value(), trigger={} if on is None else {on: self._kind.currentData()}, wait=self._wait.value(),
        )

    def _choose_length(self):
        """A continuous recording has no trigger and does not repeat."""
        endless = self._time.currentData() is None
        if endless:
            self._trigger.setCurrentIndex(0)
            self._repeat.setChecked(False)
        for w in (self._trigger, self._repeat):
            w.setEnabled(not endless)

    def _set_busy(self, busy):
        self._busy = busy
        self._go.setText("Stop" if busy else "Capture")

    def _use_preset(self, index):
        if values := self._preset.itemData(index):
            self._rate.setCurrentIndex(self._rate.findData(values[0]))
            self._time.setCurrentIndex(self._time.findData(values[1]))

    def _match_preset(self):
        now = (self._rate.currentData(), self._time.currentData())
        self._preset.setCurrentIndex(next((i for i, v in enumerate(PRESETS.values()) if v == now), len(PRESETS)))

    def _choose_file(self):
        folder = Path(QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation))
        path, _ = QFileDialog.getSaveFileName(
            self, "Save the capture to", str(folder / f"logic-{datetime.now():%Y%m%d-%H%M%S}.sr"),
            "PulseView (*.sr);;Value change dump (*.vcd);;CSV files (*.csv)",
        )
        if path:
            self.link.save(self._rec, path)

    # What the analyzer says

    def _on_failed(self, why):
        self._set_busy(False)
        self._repeat.setChecked(False)
        self._state.setText(why)

    def _on_captured(self, rec):
        old = self._rec
        same = old and (old.rate, old.samples, old.channels) == (rec.rate, rec.samples, rec.channels)
        self._live = False
        # Keep the view only if there was something in it to look at.
        keep = same and any(s.nedges for s in old.signals.values())
        self._save.setEnabled(True)
        self._state.setText(f"{eng(rec.seconds, 's')} at {rec.rate // 1_000_000} MHz, {rec.start:%H:%M:%S}"
                            + ("" if any(s.nedges for s in rec.signals.values()) else ". No channel changes: is a signal connected?")
                            + (f" It ended early: {rec.problem}" if rec.problem else ""))
        self._set_recording(rec)
        if keep:
            self._draw()
        else:
            self._find()
        if self._repeat.isChecked() and self._busy:
            self._capture()
        else:
            self._set_busy(False)

    def _on_live(self, rec):
        """Follow the newest part, as wide as the user has zoomed."""
        if not self._busy:
            return
        a, b = self._plot.getViewBox().viewRange()[0]
        width = b - a if self._live and b - a < rec.seconds * 0.95 else LIVE_SPAN
        self._live = True
        self._save.setEnabled(False)
        self._set_recording(rec)
        self._show(max(0, rec.seconds - width), rec.seconds)

    def _set_recording(self, rec):
        old, self._rec = self._rec, rec
        if not old or old.channels != rec.channels:
            for curve in self._curves.values():
                self._plot.removeItem(curve)
            self._curves = {}
            for c in rec.channels:
                self._curves[c] = pg.PlotCurveItem(pen=self._pen)
                self._plot.addItem(self._curves[c], ignoreBounds=True)
            self._plot.getAxis("left").setTicks([[(HEIGHT / 2 - i, str(c)) for i, c in enumerate(rec.channels)]])
            self._plot.setYRange(1 - len(rec.channels) - 0.2, 1, padding=0)
        self._mark.setVisible(rec.trigger is not None)
        self._zero = (rec.trigger or 0) / rec.rate
        labels = []
        for i, m in enumerate(rec.summary().values()):
            if m["frequency_hz"]:
                text = f"{eng(m['frequency_hz'], 'Hz')}, {m['duty_percent']:.4g} %"
            else:
                text = f"{m['edges']} edges" if m["edges"] else ("high" if m["first_level"] else "low")
            labels.append((HEIGHT / 2 - i, text))
        self._plot.getAxis("right").setTicks([labels])
        self._plot.getViewBox().setLimits(xMin=-self._zero, xMax=rec.seconds - self._zero, minXRange=8 / rec.rate)

    def _show(self, start, end):
        self._plot.setXRange(start - self._zero, end - self._zero, padding=0)
        self._draw()

    def _fit(self):
        if self._rec:
            self._show(0, self._rec.seconds)

    def _find(self, channel=None):
        if self._rec:
            self._show(*(interesting(self._rec, channel) or (0, self._rec.seconds)))

    def _zoom(self, factor, centre=None):
        """Show `factor` times as much time, with `centre` staying where it is."""
        if self._rec:
            a, b = self._plot.getViewBox().viewRange()[0]
            c = (a + b) / 2 if centre is None else centre
            self._plot.setXRange(c - (c - a) * factor, c + (b - c) * factor, padding=0)

    def eventFilter(self, watched, event):
        """Trackpad and mouse wheel: up and down zooms, sideways moves, a pinch zooms. A double-click finds a trace."""
        kind = event.type()
        if not self._rec or kind not in (QEvent.Wheel, QEvent.NativeGesture, QEvent.MouseButtonDblClick):
            return super().eventFilter(watched, event)
        box = self._plot.getViewBox()
        spot = box.mapSceneToView(self._plot.mapToScene(event.position().toPoint()))
        at = spot.x()
        if kind == QEvent.MouseButtonDblClick:
            row = round(HEIGHT / 2 - spot.y())
            if 0 <= row < len(self._rec.channels):
                self._find(self._rec.channels[row])
            return True
        if kind == QEvent.NativeGesture:
            if event.gestureType() != Qt.ZoomNativeGesture:
                return super().eventFilter(watched, event)
            self._zoom(1 / max(0.2, 1 + event.value()), at)
            return True
        fine = event.pixelDelta()  # trackpads report pixels, wheels 1/8 degrees
        dx, dy = (fine.x(), fine.y()) if not fine.isNull() else (event.angleDelta().x(), event.angleDelta().y())
        if abs(dx) > abs(dy):
            a, b = box.viewRange()[0]
            step = -dx * (b - a) / max(1, box.width())
            low, high = -self._zero, self._rec.seconds - self._zero
            step = min(max(step, low - a), high - b)
            self._plot.setXRange(a + step, b + step, padding=0)
        else:
            self._zoom(2 ** (-dy / 120), at)
        return True

    def _draw(self):
        """Draw what is in view: exact edges, or a filled block where they are too dense."""
        rec = self._rec
        if not rec:
            return
        a, b = ((x + self._zero) * rec.rate for x in self._plot.getViewBox().viewRange()[0])
        a, b = max(0, int(a)), min(rec.samples, int(b) + 1)
        width = max(100, int(self._plot.getViewBox().width()))
        for row, (c, curve) in enumerate(self._curves.items()):
            w = rec.signals[c].wave(a, b, width)
            if "b" in w:
                cells = np.frombuffer(w["b"].encode(), np.uint8) - 48
                x = np.repeat(np.linspace(a, b, width, endpoint=False), 2)
                y = np.stack([np.where(cells == 2, 0, cells), np.where(cells == 2, 1, cells)], axis=1).ravel()
            else:
                edges = np.asarray(w["e"], np.int64)
                x = np.concatenate([[a], np.repeat(edges, 2), [b]])
                y = (np.arange(len(edges) + 1).repeat(2) + w["l0"]) % 2
            curve.setData(x / rec.rate - self._zero, y * HEIGHT - row)
