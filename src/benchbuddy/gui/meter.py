"""The Meter tab: the reading, its trend, and what the meter can be told."""

import math
import time
from datetime import datetime
from pathlib import Path

import pyqtgraph as pg
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont, QFontDatabase, QPalette
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..csvlog import CsvLog
from ..devices import dm40
from ..devices import dm40_scope as ds
from ..errors import InstrumentError
from .records import FilesWindow, documents, open_recording

BUTTONS = [
    ("dcv", "V DC"), ("acv", "V AC"), ("dci", "A DC"), ("aci", "A AC"), ("res", "Ω"), ("cont", "Continuity"),
    ("diode", "Diode"), ("cap", "Capacitance"), ("freq", "Hz"), ("temp", "Temp"), ("power", "Power"), ("acdcv", "V AC+DC"),
]
SPANS = [("Last minute", 60), ("Last 10 minutes", 600), ("Last hour", 3600), ("Everything", None)]
KEEP = 200_000  # points held in memory, about 5 hours at 10 readings/s


class LimitsDialog(QDialog):
    """Asks for the limits of one function. `values` is (lower, upper) once accepted, None for no limit."""

    def __init__(self, reading, parent):
        super().__init__(parent)
        self.setWindowTitle("Limits")
        self.values = None
        self._lower, self._upper = QLineEdit(), QLineEdit()
        form = QFormLayout()
        for text, box, value in (("Warn below", self._lower, reading.lower), ("Warn above", self._upper, reading.upper)):
            box.setPlaceholderText(f"no limit, or such as 3.3 or 500m ({reading.unit})")
            box.setMinimumWidth(260)
            box.setText("" if value is None else f"{value:.7g}")
            form.addRow(text, box)
        self._why = QLabel("The meter keeps them for this function and marks its own screen too.")
        self._why.setWordWrap(True)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        clear = buttons.addButton("No limits", QDialogButtonBox.ResetRole)
        clear.clicked.connect(self._clear)
        buttons.accepted.connect(self._check)
        buttons.rejected.connect(self.reject)
        col = QVBoxLayout(self)
        col.addWidget(QLabel(reading.title))
        col.addLayout(form)
        col.addWidget(self._why)
        col.addWidget(buttons)

    def _clear(self):
        self.values = (None, None)
        self.accept()

    def _check(self):
        try:
            lower, upper = (ds.quantity(t) if (t := box.text().strip()) else None for box in (self._lower, self._upper))
        except ValueError as e:
            self._why.setText(str(e))
            return
        if None not in (lower, upper) and lower >= upper:
            self._why.setText("The lower limit must be below the upper one.")
            return
        self.values = (lower, upper)
        self.accept()


class MeterTab(QWidget):
    status = Signal(str)  # for the line under the tabs

    def __init__(self, link):
        super().__init__()
        self.link = link
        self._last = None
        self._log = None
        self._ranges_for = None
        self._zero = None  # the reading that others are shown relative to
        self._files = None
        self._alerting = False
        self._trend_of = None
        self._t, self._y = [], []
        self._build()
        self._reset_trend()
        self._set_live(False)
        link.connected.connect(self._on_connected)
        link.disconnected.connect(self._on_disconnected)
        link.reading.connect(self._on_reading)
        link.rate.connect(self._on_rate)
        link.failed.connect(self._message.setText)

    def choices(self):
        """What the window remembers of this tab. The rest is set on the meter, which remembers it."""
        return {"trend": self._span}

    def stop(self):
        if self._log:
            self._log.close()
            self._log = None

    # Layout

    def _build(self):
        self._title = QLabel("No meter")
        self._title.setFont(self._font(1.3))
        self._badge = QLabel()
        self._badge.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._number = QLabel("----")
        big = QFontDatabase.systemFont(QFontDatabase.FixedFont)
        big.setPointSizeF(self.font().pointSizeF() * 6)
        self._number.setFont(big)
        self._number.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._number.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self._number.setAccessibleName("Reading")
        self._unit = QLabel()
        self._unit.setFont(self._font(2.6))
        self._unit.setMinimumWidth(self._unit.fontMetrics().horizontalAdvance("mVAR"))
        self._message = QLabel(" ")
        self._message.setWordWrap(True)
        self._message.setFont(self._font(1, bold=True))

        head = QHBoxLayout()
        head.addWidget(self._title, 1)
        head.addWidget(self._badge)
        value = QHBoxLayout()
        value.addWidget(self._number, 1)
        value.addWidget(self._unit, 0, Qt.AlignBottom)

        self._buttons = QButtonGroup(self)
        self._by_key = {}
        grid = QGridLayout()
        for i, (key, label) in enumerate(BUTTONS):
            b = QPushButton(label)
            b.setCheckable(True)
            b.setToolTip(dm40.FUNCTIONS[key].title)
            b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            b.clicked.connect(lambda _=False, k=key: self._choose(k))
            self._buttons.addButton(b)
            self._by_key[key] = b
            grid.addWidget(b, i // 6, i % 6)

        self._range = QComboBox()
        self._range.activated.connect(self._choose_range)
        self._rate = QComboBox()
        for key, code in dm40.RATES.items():
            self._rate.addItem(key.capitalize(), code)
        self._rate.setToolTip("Fast: 10 readings a second. Slow: steadier, one more digit. The meter remembers it.")
        self._rate.activated.connect(self._choose_rate)
        self._span = QComboBox()
        for label, seconds in SPANS:
            self._span.addItem(label, seconds)
        self._span.activated.connect(lambda _: self._draw())
        self._clear = QPushButton("Clear")
        self._clear.setToolTip("Restart the trend and the statistics")
        self._clear.clicked.connect(self._reset_trend)
        self._record = QPushButton("Record to CSV…")
        self._record.clicked.connect(self._toggle_record)
        controls = QHBoxLayout()
        for text, box in (("Range", self._range), ("Rate", self._rate), ("Show", self._span)):
            label = QLabel(text)
            label.setBuddy(box)
            controls.addWidget(label)
            controls.addWidget(box)
            controls.addSpacing(10)
        controls.addStretch(1)
        controls.addWidget(self._clear)
        controls.addWidget(self._record)

        self._relative = QPushButton("Relative")
        self._relative.setCheckable(True)
        self._relative.setToolTip("Show the difference to the reading of this moment. Recordings keep the real values.")
        self._relative.clicked.connect(self._toggle_relative)
        self._limits = QPushButton("Limits…")
        self._limits.setToolTip("Warn when a reading is too low or too high")
        self._limits.clicked.connect(self._choose_limits)
        self._sensor = QComboBox()
        for key, (_, name) in dm40.SENSORS.items():
            self._sensor.addItem(name, key)
        self._sensor.setAccessibleName("Temperature sensor")
        self._sensor.setToolTip("The sensor that is connected. The meter remembers it.")
        self._sensor.activated.connect(self._choose_sensor)
        self._sensor.hide()
        opened = QPushButton("Open recording…")
        opened.setToolTip("Look at a CSV file that was recorded earlier")
        opened.clicked.connect(lambda: open_recording(self))
        self._on_meter = QPushButton("Files on the meter…")
        self._on_meter.setToolTip("Its own recordings, screenshots and scope captures")
        self._on_meter.clicked.connect(self._show_files)
        more = QHBoxLayout()
        for w in (self._relative, self._limits, self._sensor):
            more.addWidget(w)
        more.addStretch(1)
        more.addWidget(opened)
        more.addWidget(self._on_meter)

        self._power = QWidget()
        values = QGridLayout(self._power)
        values.setContentsMargins(0, 0, 0, 0)
        self._power_values = {}
        names = ("Voltage", "Current", "Apparent power", "Power factor", "Reactive power", "Frequency", "Energy", "Counted for")
        for i, name in enumerate(names):
            label = self._power_values[name] = QLabel("----")
            label.setFont(self._font(1.2))
            label.setTextInteractionFlags(Qt.TextSelectableByMouse)
            label.setAccessibleName(name)
            values.addWidget(QLabel(name), i // 4 * 2, i % 4)
            values.addWidget(label, i // 4 * 2 + 1, i % 4)
        self._coupling = QComboBox()
        for key, name in (("dc", "DC"), ("ac", "AC"), ("acdc", "AC+DC")):
            self._coupling.addItem(name, key)
        self._coupling.setAccessibleName("What the power meter measures")
        self._coupling.activated.connect(lambda i: self._set_power(coupling=self._coupling.itemData(i)))
        restart = QPushButton("Restart energy")
        restart.setToolTip("Count the energy and its time from 0 again")
        restart.clicked.connect(lambda: self._set_power(reset_energy=True))
        values.addWidget(self._coupling, 1, 4)
        values.addWidget(restart, 3, 4)
        wiring = QLabel(dm40.WIRING)
        wiring.setWordWrap(True)
        values.addWidget(wiring, 4, 0, 1, 5)
        self._power.hide()

        self._stats = QLabel()
        self._stats.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self._plot = pg.PlotWidget(axisItems={"bottom": pg.DateAxisItem()})
        self._plot.setMouseEnabled(x=False, y=False)
        self._plot.hideButtons()
        self._plot.setMenuEnabled(False)
        self._plot.showGrid(x=True, y=True, alpha=0.2)
        self._plot.getAxis("left").setWidth(70)
        self._plot.setMinimumHeight(180)
        self._curve = self._plot.plot([], [], connect="finite")
        self._curve.setDownsampling(auto=True, method="peak")
        self._curve.setClipToView(True)
        self._limit_lines = [pg.InfiniteLine(angle=0, movable=False) for _ in range(2)]
        for line in self._limit_lines:
            line.hide()
            self._plot.addItem(line, ignoreBounds=True)
        self.theme()

        col = QVBoxLayout(self)
        col.setContentsMargins(16, 14, 16, 10)
        col.setSpacing(10)
        col.addLayout(head)
        col.addLayout(value)
        col.addWidget(self._message)
        col.addLayout(grid)
        col.addLayout(controls)
        col.addLayout(more)
        col.addWidget(self._power)
        col.addWidget(self._plot, 1)
        col.addWidget(self._stats)

    def _font(self, scale, bold=False):
        f = QFont(self.font())
        f.setPointSizeF(f.pointSizeF() * scale)
        f.setBold(bold)
        return f

    def theme(self):
        p = self.palette()
        self._plot.setBackground(p.color(QPalette.Base))
        for side in ("left", "bottom"):
            self._plot.getAxis(side).setPen(p.color(QPalette.Mid))
            self._plot.getAxis(side).setTextPen(p.color(QPalette.Text))
        dark = p.color(QPalette.Base).lightness() < 128
        self._curve.setPen(pg.mkPen("#5aa9ff" if dark else "#1463c4", width=2))
        self._message.setStyleSheet(f"color: {'#ff9d5c' if dark else '#b3420a'}")
        for line in self._limit_lines:
            line.setPen(pg.mkPen("#ff9d5c" if dark else "#b3420a", style=Qt.DashLine))

    # What the user does

    def _choose(self, key):
        self.link.do(lambda m: m.set_function(key))

    def _choose_range(self, index):
        if self._last:
            key, range_ = self._last.function, self._range.itemData(index)
            self.link.do(lambda m: m.set_function(key, range_))

    def _choose_rate(self, index):
        key = list(dm40.RATES)[index]
        self.link.do(lambda m: m.set_rate(key))

    def _toggle_relative(self, on):
        self._zero = self._last if on and self._last and self._last.value is not None else None
        self._relative.setChecked(self._zero is not None)

    def _choose_limits(self):
        if not self._last:
            return
        function, dialog = self._last.function, LimitsDialog(self._last, self)
        if dialog.exec() != QDialog.Accepted:
            return

        def job(meter):
            if meter.function() != function:
                raise InstrumentError("The meter measures something else now, so the limits were not set.")
            meter.set_limits(*dialog.values)

        self.link.do(job)

    def _choose_sensor(self, index):
        key = self._sensor.itemData(index)
        self.link.do(lambda m: m.set_sensor(key))

    def _set_power(self, **change):
        self.link.do(lambda m: m.set_power(**change))

    def _show_files(self):
        if self._files:
            self._files.raise_()
            return
        self._files = FilesWindow(self.link, self)
        self._files.destroyed.connect(lambda: setattr(self, "_files", None))
        self._files.show()

    def _toggle_record(self):
        if self._log:
            self._end_record()
            return
        folder = documents()
        name = f"dm40-{datetime.now():%Y%m%d-%H%M%S}.csv"
        path, _ = QFileDialog.getSaveFileName(self, "Record readings to", str(folder / name), "CSV files (*.csv)")
        if not path:
            return
        try:
            self._log = CsvLog(path, dm40.columns(self._last and self._last.function))
        except FileExistsError:
            QMessageBox.warning(self, "File exists", "That file already exists. Choose a new name so nothing is overwritten.")
            return
        except OSError as e:
            QMessageBox.warning(self, "Cannot record", f"Cannot write there: {e.strerror}.")
            return
        self._log_name = Path(path).name
        self._record.setText("Stop recording")
        self.link.recording = True

    def _end_record(self, problem=None):
        rows = self._log.rows
        try:
            self._log.close()
        except OSError:
            pass
        self._log = None
        self.link.recording = False
        self._record.setText("Record to CSV…")
        self.status.emit(problem or f"Saved {rows} readings to {self._log_name}")

    # What the meter does

    def _set_live(self, live):
        for w in (
            *self._buttons.buttons(), self._range, self._rate, self._record, self._relative, self._limits, self._sensor,
            self._on_meter, self._power,
        ):
            w.setEnabled(live)

    def _on_connected(self):
        self._set_live(True)
        self._message.setText(" ")

    def _on_disconnected(self):
        # A recording stays open: it goes on when the meter is back.
        self._set_live(False)
        self._record.setEnabled(bool(self._log))
        self._last = None
        self._title.setText("No meter")
        self._number.setText("----")
        self._unit.setText("")
        self._badge.setText("")
        self._toggle_relative(False)
        if self._files:
            self._files.lost()
        self.gap()

    def gap(self):
        """Do not join the trend across a time without readings."""
        if self._t and not math.isnan(self._y[-1]):
            self._t.append(time.time())
            self._y.append(math.nan)

    def _on_rate(self, code):
        self._rate.setCurrentIndex(self._rate.findData(code))

    def _on_reading(self, r):
        func = dm40.FUNCTIONS[r.function]
        if self._last is None or self._last.function != r.function:
            self._message.setText(" ")
        if (r.function, r.unit) != self._trend_of:
            self._reset_trend()
            self._trend_of = (r.function, r.unit)
            self._plot.setLabel("left", units=r.unit)
            # Power-of-ten prefixes make no sense on degrees.
            self._plot.getAxis("left").enableAutoSIPrefix(func.unit != "°C")
        self._last = r
        if self._zero and (self._zero.function, self._zero.unit) != (r.function, r.unit):
            self._toggle_relative(False)
        number, unit = r.number_and_unit
        title = func.title
        if self._zero and r.value is not None:
            number, unit = dm40.format_value(r.value - self._zero.value, r.unit, r.range, r.resolution)
            title += f", difference to {self._zero.text}"
        self._title.setText(title)
        self._show_extras(r)
        self._number.setText(number)
        self._unit.setText(unit)
        self._show_range(r)
        if r.function in self._by_key:
            self._by_key[r.function].setChecked(True)
        elif checked := self._buttons.checkedButton():
            self._buttons.setExclusive(False)
            checked.setChecked(False)
            self._buttons.setExclusive(True)
        limit = {"low": "Below the limit", "high": "Above the limit"}.get(r.limit)
        if r.alert:
            self._message.setText(dm40.ALERTS.get(r.alert, r.alert))
            self._alerting = True
        elif r.status == "logging":
            self._message.setText("The meter is busy with its own data logger")
            self._alerting = True
        elif limit:
            self._message.setText(limit)
            self._alerting = True
        elif self._alerting:
            self._message.setText(" ")
            self._alerting = False
        self._t.append(r.time.timestamp())
        self._y.append(math.nan if r.value is None else r.value)
        if len(self._t) > KEEP:
            del self._t[: KEEP // 10], self._y[: KEEP // 10]
        if r.value is not None:
            self._n += 1
            self._sum += r.value
            self._min, self._max = min(self._min, r.value), max(self._max, r.value)
        self._draw()
        if self._log:
            try:
                self._log.add(r)
                self.status.emit(f"Recording to {self._log_name}: {self._log.rows} readings")
            except OSError as e:
                self._end_record(f"Recording stopped: {e.strerror}")

    def _show_extras(self, r):
        """What only some functions have, and the limits."""
        self._sensor.setVisible(r.function == "temp")
        if r.sensor and not self._sensor.view().isVisible():
            self._sensor.setCurrentIndex(self._sensor.findData(r.sensor))
        self._power.setVisible(r.function == "power")
        if r.power:
            texts = dm40.power_text(r.power)
            for name, label in self._power_values.items():
                label.setText(texts.get(name, "----"))
            if not self._coupling.view().isVisible():
                self._coupling.setCurrentIndex(self._coupling.findData(r.power["coupling"]))
        for line, value in zip(self._limit_lines, (r.lower, r.upper)):
            line.setVisible(value is not None)
            if value is not None:
                line.setValue(value)

    def _show_range(self, r):
        func = dm40.FUNCTIONS[r.function]
        if self._ranges_for != r.function:
            self._ranges_for = r.function
            self._range.clear()
            self._range.addItem("Auto", None)
            for value in func.ranges:
                self._range.addItem(range_name(value, func.unit), value)
        self._range.setEnabled(bool(func.ranges))
        if not self._range.view().isVisible():
            index = 0
            if r.autorange is False and r.range:
                index = next((i + 1 for i, v in enumerate(func.ranges) if math.isclose(v, r.range, rel_tol=1e-3)), 0)
            self._range.setCurrentIndex(index)
        name = range_name(r.range, func.unit) if r.range and func.ranges else ""
        self._badge.setText(f"{'Auto range' if r.autorange else 'Range'} {name}" if name else "")

    # Trend

    def _reset_trend(self):
        self._t.clear()
        self._y.clear()
        self._n, self._sum, self._min, self._max = 0, 0.0, math.inf, -math.inf
        self._draw()

    def _draw(self):
        self._curve.setData(self._t, self._y)
        end = self._t[-1] if self._t else time.time()
        span = self._span.currentData()
        self._plot.setXRange(end - span if span else (self._t[0] if self._t else end - 60), max(end, (self._t[0] if self._t else end) + 1), padding=0)
        self._plot.enableAutoRange(axis="y")
        self._plot.setAutoVisible(y=True)
        if self._n and self._last:
            r = self._last
            f = lambda v: " ".join(dm40.format_value(v, r.unit, r.range, r.resolution))
            self._stats.setText(f"Min {f(self._min)}     Max {f(self._max)}     Mean {f(self._sum / self._n)}     {self._n} readings")
        else:
            self._stats.setText(" ")


def range_name(value, unit):
    number, unit = dm40.format_value(value, unit, value, None)
    return f"{float(number):g} {unit}"
