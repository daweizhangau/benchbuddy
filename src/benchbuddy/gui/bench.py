"""Scope and Generator tabs."""

from datetime import datetime
from pathlib import Path

import pyqtgraph as pg
from PySide6.QtCore import QStandardPaths, Qt, Signal
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..devices import dm40_scope as ds
from ..devices.dm40 import format_value
from ..errors import InstrumentError


def eng(value, unit):
    if value is None:
        return "----"
    number, unit = format_value(value, unit)
    return f"{float(number):g} {unit}"


def note(text):
    label = QLabel(text)
    label.setWordWrap(True)
    return label


class ScopeTab(QWidget):
    message = Signal(str)  # for a while in the line under the tabs

    def __init__(self, link):
        super().__init__()
        self._link = link
        self._running = False
        self._low_high = None

        self._state = QLabel("----")
        self._run = QPushButton("Run")
        self._run.clicked.connect(lambda: self._do(lambda s, go=not self._running: s.run() if go else s.stop()))
        single = QPushButton("Single")
        single.setToolTip("Wait for one trigger, then stop")
        single.clicked.connect(lambda: self._do(lambda s: s.single()))
        auto = self._auto = QPushButton("Auto")
        auto.clicked.connect(lambda: self._do(lambda s: s.auto(wait=False)))
        self._save = QPushButton("Save capture…")
        self._save.clicked.connect(self._capture)
        top = QHBoxLayout()
        top.addWidget(self._state, 1)
        for b in (auto, self._run, single, self._save):
            top.addWidget(b)

        self._plot = pg.PlotWidget()
        self._plot.setMouseEnabled(x=False, y=False)
        self._plot.hideButtons()
        self._plot.setMenuEnabled(False)
        self._plot.showGrid(x=True, y=True, alpha=0.25)
        self._plot.setLabel("left", units="V")
        self._plot.setLabel("bottom", units="s")
        self._plot.getAxis("left").setWidth(70)
        self._plot.setMinimumHeight(260)
        self._curve = self._plot.plot([], [])
        self._zero = pg.InfiniteLine(angle=90, movable=False)
        self._level_line = pg.InfiniteLine(angle=0, movable=True, label="trigger", labelOpts={"position": 0.04})
        self._level_line.sigPositionChangeFinished.connect(lambda line: self._set(level=line.value()))
        self._plot.addItem(self._zero, ignoreBounds=True)
        self._plot.addItem(self._level_line, ignoreBounds=True)

        self._time = self._steps(ds.TIME_STEPS, "s", "time")
        self._volts = self._steps(ds.VOLT_STEPS, "V", "volts")
        self._coupling = self._words("coupling", {"dc": "DC", "ac": "AC"})
        self._slope = self._words("slope", {"rising": "Rising", "falling": "Falling"})
        self._sweep = self._words("sweep", {"auto": "Auto", "normal": "Normal", "single": "Single"})
        self._source = self._words("source", {"ch1": "OSC jack", "gen": "Generator"})
        self._offset = self._spin("offset")
        self._level = self._spin("level")
        grid = QGridLayout()
        for i, (text, w) in enumerate((
            ("Time/div", self._time), ("Volts/div", self._volts), ("Coupling", self._coupling), ("Offset", self._offset),
            ("Trigger on", self._source), ("Edge", self._slope), ("Mode", self._sweep), ("Level", self._level),
        )):
            label = QLabel(text)
            label.setBuddy(w)
            grid.addWidget(label, i // 4, i % 4 * 2, Qt.AlignRight)
            grid.addWidget(w, i // 4, i % 4 * 2 + 1)
            grid.setColumnStretch(i % 4 * 2 + 1, 1)
        self._measures = QLabel(" ")
        self._measures.setTextInteractionFlags(Qt.TextSelectableByMouse)

        col = QVBoxLayout(self)
        col.setContentsMargins(16, 14, 16, 10)
        col.setSpacing(10)
        col.addLayout(top)
        col.addWidget(self._plot, 1)
        col.addWidget(self._measures)
        col.addLayout(grid)
        col.addWidget(note(ds.GROUND_NOTE))
        self.set_bluetooth(False)
        self.theme()
        link.wave.connect(self._on_wave)
        link.scope.connect(self._on_settings)
        link.captured.connect(self._on_captured)

    def set_bluetooth(self, on):
        self._auto.setEnabled(not on)
        self._auto.setToolTip(
            "Works only over USB" if on else
            "Presses AUTO on the meter: finds the signal and sets the scope up. The meter must show its Oscilloscope page."
        )
        self._save.setToolTip(
            f"{ds.BLUETOOTH_POINTS} points as CSV. USB gives the whole record at full resolution." if on else
            "The whole record at full resolution, as CSV"
        )

    def theme(self):
        p = self.palette()
        dark = p.color(QPalette.Base).lightness() < 128
        self._plot.setBackground(p.color(QPalette.Base))
        for side in ("left", "bottom"):
            self._plot.getAxis(side).setPen(p.color(QPalette.Mid))
            self._plot.getAxis(side).setTextPen(p.color(QPalette.Text))
        self._curve.setPen(pg.mkPen("#5aa9ff" if dark else "#1463c4", width=2))
        self._zero.setPen(pg.mkPen(p.color(QPalette.Mid), style=Qt.DashLine))
        trigger = "#ff9d5c" if dark else "#b3420a"
        self._level_line.setPen(pg.mkPen(trigger, style=Qt.DashLine))
        self._level_line.setHoverPen(pg.mkPen(trigger, width=2))
        self._level_line.label.setColor(trigger)

    # Controls

    def _steps(self, steps, unit, name):
        box = QComboBox()
        for v in steps:
            box.addItem(eng(v, unit), v)
        box.activated.connect(lambda i: self._set(**{name: box.itemData(i)}))
        return box

    def _words(self, name, words):
        box = QComboBox()
        for key, text in words.items():
            box.addItem(text, key)
        box.activated.connect(lambda i: self._set(**{name: box.itemData(i)}))
        return box

    def _spin(self, name):
        box = QDoubleSpinBox()
        box.setRange(-10_000, 10_000)
        box.setDecimals(3)
        box.setSuffix(" V")
        box.setKeyboardTracking(False)
        box.valueChanged.connect(lambda v: self._set(**{name: v}))
        return box

    def _set(self, **change):
        self._do(lambda s: s.set(**change))

    def _do(self, action):
        self._link.do(lambda meter: action(meter.scope))

    def _capture(self):
        folder = Path(QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation))
        path, _ = QFileDialog.getSaveFileName(
            self, "Save the capture to", str(folder / f"scope-{datetime.now():%Y%m%d-%H%M%S}.csv"), "CSV files (*.csv)"
        )
        if path:
            self.capture_to(path)

    def capture_to(self, path):
        self._save.setEnabled(False)
        self._save.setText("Saving…")

        def job(meter):
            result = ""
            try:
                w = meter.scope.capture()
                w.save(path)
                result = f"Saved {len(w.volts)} points to {Path(path).name}"
            except FileExistsError:
                raise InstrumentError("That file already exists. Choose a new name so nothing is overwritten.") from None
            except OSError as e:
                raise InstrumentError(f"Cannot write there: {e.strerror}.") from None
            finally:
                self._link.captured.emit(result)

        self._link.do(job)

    # What the meter says

    def _on_captured(self, text):
        self._save.setEnabled(True)
        self._save.setText("Save capture…")
        if text:
            self.message.emit(text)

    def _on_wave(self, w):
        self._running = w.state != "STOP"
        self._run.setText("Stop" if self._running else "Run")
        hint = ". The trace is the previous one" if w.old else ". Signal off the screen: raise Volts/div" if w.clipped else ""
        self._state.setText(ds.STATES.get(w.state, w.state) + hint)
        self._curve.setOpacity(0.35 if w.old else 1)
        self._curve.setData(w.times, w.volts)
        view = (w.start, w.start + w.step * len(w.volts), w.low, w.high)
        if view != self._low_high:
            self._low_high = view
            self._plot.setXRange(view[0], view[1], padding=0)
            self._plot.setYRange(view[2], view[3], padding=0)

    def _on_settings(self, s, m, forced):
        for box, unit, name in ((self._time, "s", "time"), (self._volts, "V", "volts")):
            self._select(box, s[name], lambda v, unit=unit: eng(v, unit))
        for box, name in ((self._coupling, "coupling"), (self._slope, "slope"), (self._sweep, "sweep"), (self._source, "source")):
            self._select(box, s[name], str)
        for box, name in ((self._offset, "offset"), (self._level, "level")):
            if s[name] is not None and (forced or not box.hasFocus()):
                box.blockSignals(True)
                box.setSingleStep((s["volts"] or 1) / 10)
                box.setValue(s[name])
                box.blockSignals(False)
        if s["level"] is not None and not self._level_line.moving:
            self._level_line.setValue(s["level"])
        if s["state"] == "WAIT":
            self._measures.setText(f"No measurements until it triggers     {eng(s['sample_rate'], 'S/s')}")
            return
        self._measures.setText("     ".join((
            f"Vpp {eng(m['vpp'], 'V')}", f"Mean {eng(m['mean'], 'V')}", f"RMS {eng(m['rms'], 'V')}",
            f"Frequency {eng(m['frequency'], 'Hz')}", eng(s["sample_rate"], "S/s"),
        )))

    @staticmethod
    def _select(box, value, name):
        if value is None or box.view().isVisible():
            return
        for i in range(box.count()):
            v = box.itemData(i)
            if v == value or isinstance(value, float) and abs(v - value) < 1e-3 * abs(value):
                box.setCurrentIndex(i)
                return
        box.addItem(name(value), value)  # a step that a probe factor makes
        box.setCurrentIndex(box.count() - 1)

    def lost(self):
        self._state.setText("No meter")
        self._curve.setData([], [])
        self._measures.setText(" ")
        self._on_captured("")


class GeneratorTab(QWidget):
    message = Signal(str)  # for a while in the line under the tabs

    def __init__(self, link):
        super().__init__()
        self._link = link
        self._on = False
        self._edited = False

        self._state = QLabel("----")
        self._state.setWordWrap(True)
        font = self._state.font()
        font.setPointSizeF(font.pointSizeF() * 1.5)
        self._state.setFont(font)
        self._wave = QComboBox()
        for key in ds.WAVES:
            self._wave.addItem(key.capitalize(), key)
        self._freq = QLineEdit()
        self._freq.setPlaceholderText("such as 1k or 2.5 MHz")
        self._vpp = self._spin(0, ds.SUPPLY, " V")
        self._auto = QCheckBox("Start at 0 V")
        self._auto.setToolTip("The wave runs from 0 V up to the amplitude")
        self._offset = self._spin(0, ds.SUPPLY, " V")
        centre = QHBoxLayout()
        centre.addWidget(self._offset)
        centre.addWidget(self._auto)
        self._duty = self._spin(0, 100, " %")
        self._duty.setEnabled(False)  # the list starts at Sine
        self._auto.toggled.connect(lambda on: self._offset.setEnabled(not on))
        self._wave.activated.connect(self._edit)
        self._auto.clicked.connect(self._edit)
        self._freq.textEdited.connect(self._edit)
        for s in (self._vpp, self._offset, self._duty):
            s.valueChanged.connect(self._edit)
        self._wave.currentIndexChanged.connect(lambda _: self._duty.setEnabled(self._wave.currentData() == "square"))
        form = QFormLayout()
        form.setFormAlignment(Qt.AlignLeft | Qt.AlignTop)
        for text, w in (("Waveform", self._wave), ("Frequency", self._freq), ("Amplitude, peak to peak", self._vpp),
                        ("Centre level", centre), ("Duty cycle", self._duty)):
            form.addRow(text, w)

        self._apply = QPushButton("Apply")
        self._apply.clicked.connect(lambda: self._send(None))
        self._apply.setEnabled(False)
        self._switch = QPushButton("Turn output on")
        self._switch.clicked.connect(self._toggle)
        buttons = QHBoxLayout()
        buttons.addWidget(self._apply)
        buttons.addWidget(self._switch)
        buttons.addStretch(1)

        col = QVBoxLayout(self)
        col.setContentsMargins(16, 14, 16, 10)
        col.setSpacing(14)
        col.addWidget(self._state)
        col.addLayout(form)
        col.addLayout(buttons)
        col.addWidget(note(f"{ds.OUT_NOTE} {ds.GROUND_NOTE}"))
        col.addWidget(note("The output keeps running when you change tabs or close this window."))
        col.addStretch(1)
        link.generator.connect(self._on_state)

    def _spin(self, low, high, suffix):
        box = QDoubleSpinBox()
        box.setRange(low, high)
        box.setDecimals(2)
        box.setSingleStep(0.1 if high <= ds.SUPPLY else 1)
        box.setSuffix(suffix)
        return box

    def _edit(self, *_):
        self._edited = True
        self._apply.setEnabled(True)

    def _toggle(self):
        if self._on:
            self._link.do(lambda m: m.generator.set(on=False))  # never held up by a wrong field
        else:
            self._send(True)

    def _send(self, on):
        """Everything as the form shows it, so what is switched on is what is seen."""
        try:
            freq = ds.quantity(self._freq.text())
        except ValueError:
            self.message.emit("Type the frequency as a number, such as 1000, 1k or 2.5 MHz.")
            return
        wave = self._wave.currentData()
        want = dict(
            wave=wave, frequency=freq, vpp=self._vpp.value(),
            offset="auto" if self._auto.isChecked() else self._offset.value(),
            duty=self._duty.value() if wave == "square" else None, on=on,
        )

        def job(meter):
            meter.generator.set(**want)
            self._edited = False  # only once the meter took it

        self._link.do(job)

    def _on_state(self, s, forced):
        self._on = s.on
        self._state.setText(s.text)
        self._switch.setText("Turn output off" if s.on else "Turn output on")
        if self._edited:
            return
        self._apply.setEnabled(False)
        widgets = (self._wave, self._freq, self._vpp, self._offset, self._duty, self._auto)
        if not forced and any(w.hasFocus() for w in widgets):
            return
        for w in (self._vpp, self._offset, self._duty):
            w.blockSignals(True)
        self._wave.setCurrentIndex(self._wave.findData(s.wave))
        self._freq.setText(f"{s.frequency:.10g} Hz")
        self._vpp.setValue(s.vpp)
        self._offset.setValue(s.offset)
        self._auto.setChecked(abs(s.offset - s.vpp / 2) < 1e-4)
        self._duty.setValue(s.duty)
        for w in (self._vpp, self._offset, self._duty):
            w.blockSignals(False)

    def lost(self):
        self._state.setText("No meter")
        self._edited = False
