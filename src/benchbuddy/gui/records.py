"""Windows for recordings that were made earlier: a chart of a CSV file, and the files on the meter."""

import threading
import time
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QSize, QStandardPaths, Qt, Signal
from PySide6.QtGui import QPalette, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from .. import csvlog
from ..devices import dm40, dm40_files
from ..errors import CompanionError


def documents():
    return Path(QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation))


def title_of(series):
    function = dm40.FUNCTIONS.get(series.name)
    return function.title if function else series.name.replace("_", " ").capitalize()


class RecordingWindow(QDialog):
    """A chart of one recording. Zoom with the wheel, drag to move."""

    def __init__(self, recorded, name, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle(name)
        self._recorded = recorded
        self._choice = QComboBox()
        self._choice.setAccessibleName("Values")
        for s in recorded.series:
            self._choice.addItem(title_of(s))
        self._choice.setVisible(len(recorded.series) > 1)
        self._choice.currentIndexChanged.connect(lambda _: self._draw())
        whole = QPushButton("Show all")
        whole.clicked.connect(self._fit)
        top = QHBoxLayout()
        top.addWidget(QLabel(f"Started {recorded.started[:19].replace('T', ' ')}" if recorded.started else ""), 1)
        top.addWidget(self._choice)
        top.addWidget(whole)
        self._plot = pg.PlotWidget()
        p = self.palette()
        self._plot.setBackground(p.color(QPalette.Base))
        for side in ("left", "bottom"):
            self._plot.getAxis(side).setPen(p.color(QPalette.Mid))
            self._plot.getAxis(side).setTextPen(p.color(QPalette.Text))
        self._plot.setMenuEnabled(False)
        self._plot.hideButtons()
        self._plot.setMouseEnabled(x=True, y=False)
        self._plot.showGrid(x=True, y=True, alpha=0.2)
        self._plot.setLabel("bottom", units="s")
        self._plot.getAxis("left").setWidth(70)
        dark = p.color(QPalette.Base).lightness() < 128
        self._curve = self._plot.plot([], [], connect="finite", pen=pg.mkPen("#5aa9ff" if dark else "#1463c4", width=2))
        self._curve.setDownsampling(auto=True, method="peak")
        self._curve.setClipToView(True)
        self._plot.getViewBox().setAutoVisible(y=True)
        self._stats = QLabel()
        self._stats.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self._plot.getViewBox().sigXRangeChanged.connect(lambda *_: self._measure())
        col = QVBoxLayout(self)
        col.addLayout(top)
        col.addWidget(self._plot, 1)
        col.addWidget(self._stats)
        self.resize(760, 460)
        self._draw()
        self._fit()

    def _series(self):
        return self._recorded.series[max(0, self._choice.currentIndex())]

    def _draw(self):
        s = self._series()
        self._curve.setData(self._recorded.seconds, s.values)
        self._plot.setLabel("left", units=s.unit)
        self._plot.getAxis("left").enableAutoSIPrefix(s.unit in ("V", "A", "Ω", "F", "Hz", "W", "VA", "var", "Wh", "VAh"))
        self._plot.enableAutoRange(axis="y")
        self._measure()

    def _fit(self):
        t = self._recorded.seconds
        self._plot.setXRange(np.nanmin(t), max(np.nanmax(t), np.nanmin(t) + 1e-6), padding=0.01)

    def _measure(self):
        """Statistics of the part that is in view."""
        s, t = self._series(), self._recorded.seconds
        a, b = self._plot.getViewBox().viewRange()[0]
        v = s.values[(t >= a) & (t <= b)]
        v = v[~np.isnan(v)]
        if len(v):
            show = lambda x: " ".join(dm40.format_value(float(x), s.unit)) if s.unit else f"{x:.5g}"
            self._stats.setText(f"In view: min {show(v.min())}     max {show(v.max())}     mean {show(v.mean())}     {len(v)} readings")
        else:
            self._stats.setText("No values in view")


def open_recording(parent):
    """Ask for a CSV file and show it. Returns the window, or None."""
    path, _ = QFileDialog.getOpenFileName(parent, "Open a recording", str(documents()), "CSV files (*.csv)")
    if not path:
        return None
    try:
        window = RecordingWindow(csvlog.open_file(path), Path(path).name, parent)
    except CompanionError as e:
        QMessageBox.warning(parent, "Cannot open", str(e))
        return None
    window.show()
    return window


class FilesWindow(QDialog):
    """Recordings, screenshots and scope captures on the meter: look at them, copy them here, or delete them."""

    _listed = Signal(object, object, str)  # files, free bytes, what was done before
    _deleted = Signal(str)
    _fetched = Signal(str, object)
    _moved = Signal(str, int, bool)  # how far, that in thousandths (-1: not known), over Bluetooth
    _drawn = Signal(object)  # a screenshot that is not complete yet
    _done = Signal(str)

    def __init__(self, link, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle("Files on the meter")
        self._link, self._files, self._closed = link, [], False
        self._shown = None  # name of the screenshot shown
        self._partial = False  # the screenshot shown is not complete
        self._pictures = {}  # name: what was copied already, since the list was read
        self._cancelled = threading.Event()  # of the job that runs, or ran last
        self._table = QTableWidget(0, 3)
        self._table.setHorizontalHeaderLabels(["Name", "What it is", "Size on the meter"])
        self._table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self._table.verticalHeader().hide()
        self._table.setSelectionBehavior(QTableWidget.SelectRows)
        self._table.setSelectionMode(QTableWidget.SingleSelection)
        self._table.setEditTriggers(QTableWidget.NoEditTriggers)
        self._table.itemSelectionChanged.connect(self._update)
        self._table.cellDoubleClicked.connect(lambda *_: self._view())
        self._picture = QLabel()
        self._picture.setAlignment(Qt.AlignCenter)
        self._picture.hide()
        self._bar = QProgressBar()
        self._bar.setTextVisible(False)
        self._bar.setAccessibleName("Copied")
        self._bar.hide()
        self._state = QLabel()
        self._state.setWordWrap(True)
        self._again, self._look, self._save = QPushButton("Refresh"), QPushButton("View"), QPushButton("Save…")
        self._again.clicked.connect(self._list)
        self._look.clicked.connect(self._view)
        self._save.clicked.connect(self._choose)
        self._remove = QPushButton("Delete…")
        self._remove.clicked.connect(self._delete)
        self._cancel = QPushButton("Cancel")
        self._cancel.setToolTip("Stop copying. The meter stays connected.")
        self._cancel.clicked.connect(self._stop)
        self._cancel.hide()
        row = QHBoxLayout()
        row.addWidget(self._remove)
        row.addStretch()
        for b in (self._cancel, self._again, self._look, self._save):
            row.addWidget(b)
        col = QVBoxLayout(self)
        col.addWidget(self._table, 1)
        col.addWidget(self._picture)
        col.addWidget(self._bar)
        col.addWidget(self._state)
        col.addLayout(row)
        self.resize(560, 420)
        self._listed.connect(self._on_list)
        self._deleted.connect(self._on_deleted)
        self._fetched.connect(self._on_fetched)
        self._moved.connect(self._on_moved)
        self._drawn.connect(self._on_drawn)
        self._done.connect(self._on_done)
        self._list()

    def _start(self, text, work, cancelled=None):
        """Run work(meter) between two readings, unless `cancelled`, an Event, is set by then."""
        self._busy = True
        self._state.setText(text)
        self._update()
        cancelled = self._cancelled = cancelled or threading.Event()

        def job(meter):
            if self._closed or cancelled.is_set():
                return
            try:
                work(meter)
            except CompanionError as e:
                if not self._closed and not cancelled.is_set():
                    self._done.emit(str(e))
                if e.kind == "link":
                    raise
            except RuntimeError:
                if not self._closed:  # Qt deleted the window while its file was on the way
                    raise

        self._link.do(job)

    def _copy(self, name, then, draw=False):
        """Read a file of the meter and hand it to then(data), on the meter's thread."""

        cancelled = threading.Event()

        def work(meter):
            pace, due = dm40_files.Pace(), 0.0

            def progress(count, total, picture):
                nonlocal due
                if self._closed or self._link.stopping or cancelled.is_set():
                    raise CompanionError("Stopped.")
                if time.monotonic() >= due:  # a piece can take less time than the window needs to show it
                    due = time.monotonic() + 0.1
                    self._moved.emit(pace.text(count, total), count * 1000 // total if total else -1, meter.bluetooth)
                    if draw and picture:
                        self._drawn.emit(picture())

            data = meter.files.read(name, progress)
            if name.endswith(".BMP"):
                self._pictures[name] = data
            if not cancelled.is_set():
                then(data)

        self._partial = False
        if draw and name.endswith(".BMP"):
            self._shown = name
        self._start(f"Reading {name}…", work, cancelled)
        self._bar.setRange(0, 0)
        self._bar.show()
        self._cancel.show()

    def _stop(self):
        """End the copy, not the connection: the piece that is on its way still arrives, unseen."""
        self._cancelled.set()
        self._on_done("Stopped. The picture is not complete." if self._partial else "Stopped")

    def _on_moved(self, text, part, bluetooth):
        if not self._busy or self._cancelled.is_set():
            return
        self._bar.setRange(0, 1000 if part >= 0 else 0)
        self._bar.setValue(max(0, part))
        hint = "\nBluetooth is slow. With a USB cable this takes about a second: cancel, plug it in and choose USB." if bluetooth else ""
        self._state.setText(f"{text}\nThe meter's readings wait until it is done.{hint}")

    def _list(self):
        self._start("Reading the list…", lambda m: self._listed.emit(*m.files.list(), ""))

    def _chosen(self):
        rows = self._table.selectionModel().selectedRows()
        return self._files[rows[0].row()] if rows else None

    def _update(self):
        self._again.setEnabled(not self._busy)
        for b in (self._look, self._save):
            b.setEnabled(not self._busy and self._chosen() is not None)
        self._remove.setEnabled(self._look.isEnabled() and not self._link.bluetooth)
        self._remove.setToolTip(dm40_files.DELETE_NEEDS_USB if self._link.bluetooth else "Delete the chosen file on the meter")

    def _view(self):
        if self._busy or not (f := self._chosen()):
            return
        if f.name in self._pictures:
            self._on_fetched(f.name, self._pictures[f.name])
        else:
            self._copy(f.name, lambda data: self._fetched.emit(f.name, data), draw=True)

    def _choose(self):
        f = self._chosen()
        kinds = "PNG (*.png);;BMP (*.bmp)" if f.picture else "CSV files (*.csv)"
        path, _ = QFileDialog.getSaveFileName(self, "Copy to", str(documents() / dm40_files.suggested(f.name)), kinds)
        if not path:
            return

        def store(data):
            return f"Saved {Path(path).name}, {dm40_files.store(f.name, path, data) / 1000:.0f} kB"

        try:
            dm40_files.target(f.name, path)  # not after minutes of copying
            if f.name in self._pictures:
                self._on_done(store(self._pictures[f.name]))
                return
        except CompanionError as e:
            self._on_done(str(e))
            return
        self._copy(f.name, lambda data: self._done.emit(store(data)))

    def _sure(self, name):
        box = QMessageBox(QMessageBox.Warning, "Delete on the meter", f"Delete {name} on the meter?", parent=self)
        box.setInformativeText("This cannot be undone.")
        delete = box.addButton("Delete", QMessageBox.DestructiveRole)
        box.setDefaultButton(box.addButton(QMessageBox.Cancel))
        box.exec()
        return box.clickedButton() is delete

    def _delete(self):
        name = self._chosen().name
        if not self._sure(name) or self._busy or self._closed:
            return

        def work(meter):
            meter.files.delete(name)
            self._deleted.emit(name)
            self._listed.emit(*meter.files.list(), f"Deleted {name}. ")

        self._start(f"Deleting {name}…", work)

    def _on_deleted(self, name):
        if self._shown == name:
            self._picture.hide()
        self._pictures.pop(name, None)

    def _on_list(self, files, free, done):
        chosen = self._chosen()
        self._files = files
        self._pictures.clear()  # a name can be used again for another picture
        self._table.clearSelection()  # else another file moves into the chosen row
        self._table.setRowCount(len(files))
        for i, f in enumerate(files):
            for j, text in enumerate((f.name, f.kind, f"{f.size / 1000:.1f} kB")):
                self._table.setItem(i, j, QTableWidgetItem(text))
        for i, f in enumerate(files):
            if chosen and f.name == chosen.name:
                self._table.selectRow(i)
        count = "1 file" if len(files) == 1 else f"{len(files)} files"
        self._on_done(done + (f"{count}, {free / 1e6:.1f} MB free" if files else "No recordings or screenshots on the meter"))

    def _on_fetched(self, name, data):
        self._on_done(name)
        if name.endswith(".BMP"):
            self._shown = name
            self._draw(data)
            self._partial = False
            return
        try:
            recorded = csvlog.load(data.decode("utf-8", "replace").splitlines())
        except CompanionError as e:
            self._state.setText(str(e))
            return
        RecordingWindow(recorded, name, self).show()

    def _on_drawn(self, data):
        if self._busy and not self._cancelled.is_set():
            self._draw(data)
            self._partial = True

    def _draw(self, data):
        picture = QPixmap()
        picture.loadFromData(data)
        self._picture.setPixmap(picture)
        if self._picture.isHidden():
            self._picture.setMinimumSize(picture.size())
            self._picture.show()
            self.resize(self.size().expandedTo(self.sizeHint()).expandedTo(QSize(0, 720)))  # with room for the list

    def _on_done(self, text):
        self._busy = False
        self._bar.hide()
        self._cancel.hide()
        self._state.setText(text)
        self._update()

    def lost(self):
        """The meter is gone, and with it what was asked of it."""
        self._on_done("No meter")

    def done(self, result):
        self._closed = True
        super().done(result)

    def closeEvent(self, event):
        self._closed = True
        super().closeEvent(event)
