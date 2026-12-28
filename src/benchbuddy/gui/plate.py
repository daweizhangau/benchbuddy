"""The Hot plate tab: live temperature and settings of an HP15. Nothing here starts heating.

Its warning `bar` is for the bottom of the window, under every tab.
"""

import math
import queue
import threading
import time
from datetime import datetime
from pathlib import Path

import pyqtgraph as pg
from PySide6.QtCore import QObject, QStandardPaths, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..csvlog import CsvLog
from ..devices import hp15
from ..errors import CompanionError
from .homeassistant import HomeAssistantButton
from .records import open_recording
from .sounds import Sounds

KEEP = 50_000  # points held in memory, about 7 hours
OLD = 4  # seconds without a reading until the temperature counts as unknown
RESUME = 60  # seconds to look for the hot plate that was connected when the window was closed
WATCH = 1800  # seconds to keep looking for a hot plate that was lost while another tab is shown
FLASH = 600  # ms bright, then as long dark: under one flash a second
COOL, WARM, UNKNOWN = "#1f6fb5", "#76684f", "#5c5c5c"
HEAT = ((60, "#a86400"), (120, "#c8500a"), (220, "#c4161c"), (350, "#a0004c"))  # °C; white text is readable on all


def heat_color(celsius):
    """From amber through red to purple as it gets hotter."""
    if celsius <= HEAT[0][0]:
        return QColor(HEAT[0][1])
    for (low, a), (high, b) in zip(HEAT, HEAT[1:]):
        if celsius <= high:
            part = (celsius - low) / (high - low)
            a, b = QColor(a), QColor(b)
            return QColor(*(round(x + (y - x) * part) for x, y in zip(a.getRgb()[:3], b.getRgb()[:3])))
    return QColor(HEAT[-1][1])


class PlateLink(QObject):
    """Reads the plate on its own thread, while `wanted`; then it lets go, so the phone app can connect."""

    connected = Signal(object)  # not dict: Qt would sort its keys
    disconnected = Signal(str)
    status = Signal(object)
    saved = Signal(object)  # the settings now
    failed = Signal(str)

    def __init__(self, simulate):
        super().__init__()
        self._simulate = simulate
        self._jobs = queue.SimpleQueue()
        self._wanted, self._stop = threading.Event(), threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._started = False
        self.patient = False  # nobody is looking at the tab: search less often

    def want(self, on):
        if on:
            self._wanted.set()
            if not self._started:
                self._started = True
                self._thread.start()
        else:
            self._wanted.clear()

    def do(self, job):
        """Run job(plate), which returns the settings, between two readings."""
        self._jobs.put(job)

    def stop(self, wait=6):
        """Let go of the plate. With wait=0 this only asks for it."""
        self._stop.set()
        self._wanted.set()
        if self._started:
            self._thread.join(wait)

    def _run(self):
        while self._wanted.wait() and not self._stop.is_set():
            plate = None
            try:
                self.disconnected.emit("Looking for an HP15 over Bluetooth…")
                plate = hp15.open_device(serve=True, simulate=self._simulate, stop=self._stop)
                while not self._jobs.empty():
                    self._jobs.get()  # from before the connection was lost
                self.connected.emit(plate.info())
                page = None
                while self._wanted.is_set() and not self._stop.is_set():
                    asked = time.monotonic()
                    while not self._jobs.empty():
                        try:
                            self.saved.emit(self._jobs.get()(plate))
                        except CompanionError as e:
                            if e.kind not in ("instrument", "refused"):
                                raise
                            self.failed.emit(str(e))
                    status = plate.read()
                    if status.mode == "main" and page not in (None, "main"):
                        self.connected.emit(plate.info())  # its settings may have been changed on the plate
                    page = status.mode
                    self.status.emit(status)
                    self._stop.wait(max(0, asked + 0.5 - time.monotonic()))
                self.disconnected.emit("Not connected")
            except CompanionError as e:
                self.disconnected.emit(str(e))
                self._stop.wait(0.5 if plate else 10 if self.patient else 3)  # a lost plate is often back at once
            finally:
                if plate:
                    plate.close()


class SettingsBox(QGroupBox):
    """T1 to T3 and the reflow profile, to edit in place. `save` gets what was changed."""

    save = Signal(object, object)  # not dict: Qt loses number keys

    def __init__(self):
        super().__init__("Settings on the plate")
        self._info = None
        self._allowed = False
        self._presets, self._stages = {}, {}
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        for n in (1, 2, 3):
            self._presets[n] = self._box(hp15.PRESET_LIMITS, " °C", f"T{n}")
            grid.addWidget(QLabel(f"T{n}"), 0, n)
            grid.addWidget(self._presets[n], 1, n)
        grid.addWidget(QLabel("Heat"), 1, 0)
        for column, (stage, (t, s)) in enumerate(hp15.REFLOW_LIMITS.items(), 1):
            boxes = self._box(t, " °C", f"Reflow {stage} temperature"), self._box(s, " s", f"Reflow {stage} time")
            grid.addWidget(QLabel(stage.capitalize()), 2, column)
            for row, box in enumerate(boxes, 3):
                grid.addWidget(box, row, column)
            grid.setColumnStretch(column, 1)
            self._stages[stage] = boxes
        grid.addWidget(QLabel("Reflow"), 3, 0)
        self._note = QLabel(" ")
        self._note.setWordWrap(True)
        self._undo = QPushButton("Undo")
        self._undo.clicked.connect(self._fill)
        self._save = QPushButton("Save to plate")
        self._save.clicked.connect(lambda: self.save.emit(*self.changes()))
        row = QHBoxLayout()
        row.addWidget(self._note, 1)
        row.addWidget(self._undo)
        row.addWidget(self._save)
        col = QVBoxLayout(self)
        col.addLayout(grid)
        col.addLayout(row)
        self._update()

    def _box(self, limits, unit, name):
        box = QSpinBox()
        box.setRange(*limits)
        box.setSuffix(unit)
        box.setAccessibleName(name)
        box.setToolTip(f"{limits[0]} to {limits[1]}{unit}")
        box.limits = limits
        box.valueChanged.connect(lambda _: self._update())
        return box

    def _boxes(self):
        """Each box with the value the plate has."""
        yield from ((b, self._info["presets_c"][f"T{n}"]) for n, b in self._presets.items())
        for stage, boxes in self._stages.items():
            yield from zip(boxes, self._info["reflow"][stage].values())

    def show_info(self, info):
        """What the plate has now; None when it is not connected."""
        self._info = info
        self._fill()

    def _fill(self):
        if self._info:
            for box, value in self._boxes():
                box.blockSignals(True)
                box.setRange(min(value, box.limits[0]), max(value, box.limits[1]))  # shows what is there, even outside
                box.setValue(value)
                box.blockSignals(False)
        self._update()

    def allow(self, allowed):
        if allowed != self._allowed:
            self._allowed = allowed
            self._update()

    @property
    def changed(self):
        return bool(self._info) and any(b.value() != v for b, v in self._boxes())

    def changes(self):
        presets = {n: b.value() for n, b in self._presets.items() if b.value() != self._info["presets_c"][f"T{n}"]}
        stages = {}
        for stage, (t, s) in self._stages.items():
            if [t.value(), s.value()] != list(self._info["reflow"][stage].values()):
                stages[stage] = (t.value(), s.value())
        return presets, stages

    def _update(self):
        edit = self._allowed and self._info is not None
        for box in [*self._presets.values(), *(b for pair in self._stages.values() for b in pair)]:
            box.setEnabled(edit)
        self._save.setEnabled(edit and self.changed)
        self._undo.setEnabled(edit and self.changed)
        if self._info is None:
            text = " "
        elif not self._allowed:
            text = "Can be changed when the plate is not heating and shows its main page."
        elif self.changed:
            text = "Not saved yet."
        else:
            text = "Used the next time you heat. Saving does not start heating."
        self._note.setText(text)


def save_settings(plate, presets, stages):
    for n, t in presets.items():
        plate.set_preset(n, t)
    if stages:
        plate.set_reflow(stages)
    return plate.info()


class PlateTab(QWidget):
    def __init__(self, simulate):
        super().__init__()
        self.link = PlateLink(simulate)
        self._shown = False
        self._log = None
        self._unit = None
        self._last = None  # the temperature of a plate that was hot or heating when last read
        self._is_hot = False
        self._alarm = "off"  # on; or over: cooled down, but not far enough to beep again at once
        self._to_target = False  # on the way to its target
        self._read_at = None  # None while the temperature is unknown
        self._watch_until = self._resume_until = 0
        self._sounds = Sounds()
        self._t, self._y, self._target, self._w = [], [], [], []

        self._title = QLabel("No hot plate")
        self._title.setFont(self._font(1.3))
        self._number = QLabel("----")
        big = QFontDatabase.systemFont(QFontDatabase.FixedFont)
        big.setPointSizeF(self.font().pointSizeF() * 6)
        self._number.setFont(big)
        self._number.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._number.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self._number.setAccessibleName("Plate temperature")
        self._hot = QLabel(" ")
        self._hot.setFont(self._font(1.8, bold=True))
        self._hot.setAlignment(Qt.AlignCenter)
        self._hot.setWordWrap(True)
        self._hot.setAccessibleName("Heat warning")
        self._color, self._flashing, self._dim = QColor(UNKNOWN), False, False
        self._doing = QLabel(" ")
        self._doing.setFont(self._font(1.3))
        self._details, self._state = QLabel(" "), QLabel(" ")
        for label in (self._doing, self._details, self._state):
            label.setWordWrap(True)
        self._settings = SettingsBox()
        self._settings.save.connect(self._save_settings)
        self._chart = QComboBox()
        for text, show in (("Temperature", "t"), ("Power", "p"), ("Temperature and power", "tp")):
            self._chart.addItem(text, show)
        self._chart.setAccessibleName("Chart")
        self._chart.currentIndexChanged.connect(lambda _: self._choose_chart())
        self._clear = QPushButton("Clear")
        self._clear.setToolTip("Restart the trend")
        self._clear.clicked.connect(self._reset)
        self._record = QPushButton("Record to CSV…")
        self._record.clicked.connect(self._toggle_record)
        self._record.setEnabled(False)
        self._home = HomeAssistantButton(simulate)
        self._home.changed.connect(self._want)
        opened = QPushButton("Open recording…")
        opened.setToolTip("Look at a CSV file that was recorded earlier")
        opened.clicked.connect(lambda: open_recording(self))
        self._mute = QPushButton("Mute all")
        self._mute.setToolTip("All sounds: the constant tone and the beeps. They are on again when BenchBuddy starts.")
        self._mute.clicked.connect(self._toggle_sound)
        self._volume = QSlider(Qt.Horizontal)
        self._volume.setRange(0, 100)
        self._volume.setValue(self._sounds.volume)
        self._volume.setFixedWidth(90)
        self._volume.setAccessibleName("Tone volume")
        self._volume.setToolTip("The most the constant tone gets. It is louder and higher the hotter the plate is. Left is off. The beeps stay on.")
        self._volume.valueChanged.connect(self._set_volume)
        self._sample = QTimer(self, singleShot=True, interval=1200)  # to hear the volume while the plate is cold
        self._sample.timeout.connect(self._hum)
        self._tone_for = None  # °C
        self.bar = QWidget(self)
        row = QHBoxLayout(self.bar)
        row.setContentsMargins(16, 6, 16, 10)
        row.addWidget(self._hot, 1)
        row.addSpacing(6)
        row.addWidget(QLabel("Tone"))
        row.addWidget(self._volume)
        row.addWidget(self._mute)
        controls = QHBoxLayout()
        controls.addWidget(self._state, 1)
        controls.addWidget(self._chart)
        controls.addWidget(self._clear)
        controls.addWidget(self._record)
        controls.addWidget(opened)
        controls.addWidget(self._home)

        self._plot, self._power = (pg.PlotWidget(axisItems={"bottom": pg.DateAxisItem()}) for _ in range(2))
        for plot in (self._plot, self._power):
            plot.setMouseEnabled(x=False, y=False)
            plot.hideButtons()
            plot.setMenuEnabled(False)
            plot.showGrid(x=True, y=True, alpha=0.2)
            plot.getAxis("left").setWidth(70)
            plot.getAxis("left").enableAutoSIPrefix(False)
            plot.setMinimumHeight(70)
            plot.setLimits(minYRange=10)  # a steady value is a flat line, not noise
        self._power.setXLink(self._plot)
        self._power.setLabel("left", "Heater W")
        self._power.hide()
        self._watts = self._power.plot([], [], connect="finite")
        self._goal = self._plot.plot([], [], connect="finite")
        self._curve = self._plot.plot([], [], connect="finite")
        self.theme()

        col = QVBoxLayout(self)
        col.setContentsMargins(16, 14, 16, 10)
        col.setSpacing(10)
        words = QVBoxLayout()
        words.addStretch(1)
        words.addWidget(self._doing)
        words.addWidget(self._details)
        words.addStretch(1)
        now = QHBoxLayout()
        now.addLayout(words, 1)
        now.addWidget(self._number)
        col.addWidget(self._title)
        col.addLayout(now)
        col.addLayout(controls)
        col.addWidget(self._plot, 2)
        col.addWidget(self._power, 1)
        col.addWidget(self._settings)

        self.link.connected.connect(self._on_connected)
        self.link.disconnected.connect(self._on_disconnected)
        self.link.status.connect(self._on_status)
        self.link.saved.connect(self._on_saved)
        self.link.failed.connect(self._on_failed)
        self._show_unknown()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(FLASH)
        self._home.start()

    def open_settings(self):
        self._home.open_settings()

    def _font(self, scale, bold=False):
        f = QFont(self.font())
        f.setPointSizeF(f.pointSizeF() * scale)
        f.setBold(bold)
        return f

    def theme(self):
        p = self.palette()
        for plot in (self._plot, self._power):
            plot.setBackground(p.color(QPalette.Base))
            for side in ("left", "bottom"):
                plot.getAxis(side).setPen(p.color(QPalette.Mid))
                plot.getAxis(side).setTextPen(p.color(QPalette.Text))
        dark = p.color(QPalette.Base).lightness() < 128
        warm = "#ff9d5c" if dark else "#b3420a"
        self._curve.setPen(pg.mkPen(warm, width=2))
        self._watts.setPen(pg.mkPen("#5aa9ff" if dark else "#1463c4", width=2))
        self._goal.setPen(pg.mkPen(p.color(QPalette.Mid), width=1, style=Qt.DashLine))

    def show_tab(self, shown):
        self._shown = shown
        self._want()
        self._show_bar()

    def _want(self):
        """Keep reading a hot plate behind another tab, for the sounds; let go of a cool one, unless Home Assistant wants it."""
        self.link.patient = not self._shown
        now = time.time()
        self.link.want(
            self._shown or self._home.on or self._log is not None or bool(self._last) and now < self._watch_until or now < self._resume_until)

    def choices(self):
        """What the window remembers of this tab."""
        return {"chart": self._chart}

    @property
    def connected(self):
        return self._read_at is not None

    def resume(self):
        """Look for the plate behind another tab: it was connected last time, and may still be hot."""
        self._resume_until = time.time() + RESUME
        self._want()

    def stop(self, wait=6):
        self._sounds.close()
        self._sample.stop()
        self._timer.stop()
        if self._log:
            self._log.close()
            self._log = None
        self.link.stop(0)
        self._home.stop()
        self.link.stop(wait)

    def _on_connected(self, info):
        version = info.get("version")
        self._title.setText("HP15 hot plate" + (f", firmware {version['firmware']}" if version else ""))
        self._record.setEnabled(True)
        self._state.setText("Start and stop heating with the plate's own buttons.")
        if not self._settings.changed:  # keep what is being edited
            self._settings.show_info(info)

    def _on_saved(self, info):
        self._settings.show_info(info)
        self._state.setText("Settings saved on the plate")

    def _on_failed(self, why):
        QMessageBox.warning(self, "Not changed", why)

    def _save_settings(self, presets, stages):
        self.link.do(lambda plate: save_settings(plate, presets, stages))

    def _choose_chart(self):
        show = self._chart.currentData()
        self._plot.setVisible("t" in show)
        self._power.setVisible("p" in show)

    def _toggle_sound(self):
        self._sounds.mute(self._sounds.on)
        self._mute.setText("Mute all" if self._sounds.on else "Unmute")
        self._sounds.play("target")  # to hear that it works

    def _set_volume(self, volume):
        self._sounds.set_volume(volume)
        if self._tone_for is None:
            self._sounds.hum(250)  # as loud as it gets
            self._sample.start()

    def _hum(self):
        self._sample.stop()
        if not self._sounds.hum(self._tone_for):
            self._volume.setEnabled(False)
            self._volume.setToolTip("The constant tone cannot be played on this computer")

    def _show_bar(self):
        """Always under this tab; under the others while the plate is hot, or may be: it was lost while hot or heating."""
        self.bar.setVisible(self._shown or self._is_hot or bool(self._last and not self._read_at))

    def _warn(self, text, color, flash):
        self._hot.setText(text)
        self._color, self._flashing = QColor(color), flash
        self._paint()
        self._show_bar()

    def _paint(self):
        color = self._color.darker(190) if self._flashing and self._dim else self._color
        self._hot.setStyleSheet(f"background: {color.name()}; color: white; padding: 10px; border-radius: 6px")

    def _tick(self):
        if self._read_at and abs(time.time() - self._read_at) > OLD:  # also after the computer slept
            self._show_unknown()
            self._state.setText("No new readings from the plate")
        if not self._read_at and time.time() > self._watch_until:
            self._flashing = self._dim = False  # lost long ago: the bar stays, but steady
            self._paint()
        if self._flashing:
            self._dim = not self._dim
            self._paint()

    def _show_unknown(self):
        """Without readings nobody knows whether it has cooled down, so it must not look safe."""
        if self._read_at and self._last:
            self._last += f" at {datetime.fromtimestamp(self._read_at):%H:%M}"
            self._sounds.play("hot")
        self._read_at = None
        self._to_target = False
        self._tone_for = None
        self._hum()
        self._number.setText("----")
        self._doing.setText(" ")
        self._details.setText(" ")
        self._settings.allow(False)
        if self._last:
            self._warn(f"The hot plate may be hot: it was {self._last}", self._color, True)
        else:
            self._warn("Hot plate temperature unknown: it may be hot", UNKNOWN, False)

    def _on_disconnected(self, why):
        # A recording stays open: it goes on when the plate is back.
        self._title.setText("No hot plate")
        self._home.lost()
        self._show_unknown()
        self._want()
        self._settings.show_info(None)
        self._state.setText(why)
        self._record.setEnabled(bool(self._log))
        if self._y and not math.isnan(self._y[-1]):
            self._add(time.time(), math.nan, math.nan, math.nan)

    def _on_status(self, s):
        self._home.status(s)
        self._resume_until = 0  # found: from here on it depends on its heat
        if s.unit != self._unit:
            self._unit = s.unit
            self._reset()
            self._plot.setLabel("left", s.unit)
        self._number.setText(f"{s.temperature} {s.unit}")
        doing = hp15.MODE_TITLES.get(s.mode, s.mode)
        if s.mode == "heat":
            verb = "Heating to" if s.temperature < s.target - 5 else "Holding" if s.temperature <= s.target + 5 else "Cooling to"
            doing = f"{verb} {s.target} {s.unit} ({s.stage})     {hp15.clock(s.timer_s)}"
        elif s.mode == "reflow":
            doing = f"Reflow: {s.stage}, {s.target} {s.unit}     {hp15.clock(s.timer_s)}"
        self._doing.setText(doing)
        parts = [f"heater {s.heater_w} W of {s.supply_w} W", f"{s.input_v:.1f} V in", f"fan {'on' if s.fan else 'off'}"]
        self._details.setText("     ".join(parts))
        self._show_heat(s)
        heating = s.heating
        self._settings.allow(not heating and s.mode == "main" and s.unit == "°C")
        self._add(s.time.timestamp(), s.temperature, math.nan if s.target is None else s.target, s.heater_w)
        self._curve.setData(self._t, self._y)
        self._goal.setData(self._t, self._target)
        self._watts.setData(self._t, self._w)
        if self._log:
            try:
                self._log.add(s)
                self._state.setText(f"Recording to {self._log_name}: {self._log.rows} readings")
            except OSError as e:
                self._end_record(f"Recording stopped: {e.strerror}")

    def _show_heat(self, s):
        """The coloured warning and the sounds."""
        if not self._read_at and self._state.text().startswith("No new"):
            self._state.setText("Readings are back")
        self._read_at = time.time()
        celsius = s.celsius
        self._is_hot, heating = s.hot, s.heating
        now = f"{s.temperature} {s.unit}"
        self._last = now if self._is_hot else f"heating, {now}" if heating else None
        if self._is_hot:
            self._warn(f"{'HOT' if heating else 'STILL HOT'}, {now}: do not touch the hot plate", heat_color(celsius), True)
        elif heating:
            self._warn(f"Heating, {now}", heat_color(celsius), False)
        elif celsius >= hp15.WARM:
            self._warn(f"Warm, {now}", WARM, False)
        else:
            self._warn("Hot plate not hot", COOL, False)
        if self._last:
            self._watch_until = self._read_at + WATCH
        self._want()
        tone_for = celsius if self._is_hot else None
        if tone_for is not None or self._tone_for is not None:  # else a sample of the volume may be playing
            self._tone_for = tone_for
            self._hum()
        if self._alarm == "on" and not self._is_hot:
            self._alarm = "over"
            self._sounds.play("cool")
        elif self._is_hot and (self._alarm == "off" or self._alarm == "over" and celsius >= hp15.HOT + 2):
            self._alarm = "on"
            self._sounds.play("hot")
        elif self._alarm == "over" and celsius < hp15.HOT - 3:
            self._alarm = "off"
        if s.target is None or s.stage == "cooling":  # the end of a reflow has its own sound
            self._to_target = False
        elif abs(s.temperature - s.target) > 8:
            self._to_target = True
        elif self._to_target and abs(s.temperature - s.target) <= 3:
            self._to_target = False
            self._sounds.play("target")

    def _add(self, *point):
        for values, v in zip((self._t, self._y, self._target, self._w), point):
            values.append(v)
            if len(values) > KEEP:
                del values[: KEEP // 10]

    def _reset(self):
        for values in (self._t, self._y, self._target, self._w):
            values.clear()
        self._curve.setData([], [])
        self._goal.setData([], [])
        self._watts.setData([], [])

    def _toggle_record(self):
        if self._log:
            self._end_record()
            return
        folder = Path(QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation))
        path, _ = QFileDialog.getSaveFileName(
            self, "Record temperatures to", str(folder / f"hp15-{datetime.now():%Y%m%d-%H%M%S}.csv"), "CSV files (*.csv)")
        if not path:
            return
        try:
            self._log = CsvLog(path, hp15.COLUMNS)
        except FileExistsError:
            QMessageBox.warning(self, "File exists", "That file already exists. Choose a new name so nothing is overwritten.")
            return
        except OSError as e:
            QMessageBox.warning(self, "Cannot record", f"Cannot write there: {e.strerror}.")
            return
        self._log_name = Path(path).name
        self._record.setText("Stop recording")

    def _end_record(self, problem=None):
        rows = self._log.rows
        try:
            self._log.close()
        except OSError:
            pass
        self._log = None
        self._record.setText("Record to CSV…")
        self._state.setText(problem or f"Saved {rows} readings to {self._log_name}")
        self._want()
