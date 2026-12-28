"""The Meter tab, the files on the meter and the recording viewer, on a simulated meter."""

import os
import threading
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("pyqtgraph")
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QMessageBox  # noqa: E402

from benchbuddy import csvlog  # noqa: E402
from benchbuddy.devices import dm40  # noqa: E402
from benchbuddy.gui import meter as gui_meter  # noqa: E402
from benchbuddy.gui import records as gui_records  # noqa: E402
from benchbuddy.gui.window import Window  # noqa: E402
from benchbuddy.transports import sim  # noqa: E402


@pytest.fixture
def tab(monkeypatch, wait):
    QApplication.instance() or QApplication([])
    link = sim.SimDm40(0.01)
    monkeypatch.setattr(dm40, "open_device", lambda **k: dm40.Dm40(link))
    w = Window(simulate=True)
    w.show()
    tab = w._meter_tab
    tab.sim = link
    wait(lambda: tab._last)
    yield tab
    w.close()


def test_power_panel_shows_only_for_power(tab, wait):
    assert tab._power.isHidden() and tab._sensor.isHidden()
    tab._choose("power")
    wait(lambda: not tab._power.isHidden())
    shown = {n: x.text() for n, x in tab._power_values.items()}
    assert (shown["Voltage"], shown["Frequency"]) == ("12.000 V", "----")
    tab._set_power(coupling="ac", reset_energy=True)
    wait(lambda: tab._coupling.currentData() == "ac")
    tab._choose("dcv")
    wait(lambda: tab._power.isHidden())


def test_sensor_choice(tab, wait):
    tab._choose("temp")
    wait(lambda: not tab._sensor.isHidden())
    tab._choose_sensor(tab._sensor.findData("pt100"))
    wait(lambda: tab._last.sensor == "pt100" and tab._sensor.currentData() == "pt100")


def test_relative(tab, wait):
    tab._relative.click()
    wait(lambda: "difference to" in tab._title.text())
    assert abs(float(tab._number.text())) < 0.5  # around 0, not 3.3
    tab._choose("res")
    wait(lambda: tab._last.function == "res")
    assert not tab._relative.isChecked() and "difference" not in tab._title.text()


def test_limits(tab, wait, monkeypatch):
    def fill(dialog):
        dialog._upper.setText("500m")
        dialog._check()
        return QDialog.Accepted

    monkeypatch.setattr(gui_meter.LimitsDialog, "exec", fill)
    tab._choose_limits()
    wait(lambda: tab._message.text() == "Above the limit")
    assert tab._limit_lines[1].isVisible() and not tab._limit_lines[0].isVisible()
    monkeypatch.setattr(gui_meter.LimitsDialog, "exec", lambda d: (d._clear(), QDialog.Accepted)[1])
    tab._choose_limits()
    wait(lambda: tab._last.limit is None and tab._message.text() == " ")


@pytest.mark.parametrize("lower,upper,why", [("x", "", "not a number"), ("2", "1", "must be below")])
def test_limits_that_make_no_sense(tab, lower, upper, why):
    dialog = gui_meter.LimitsDialog(tab._last, tab)
    dialog._lower.setText(lower)
    dialog._upper.setText(upper)
    dialog._check()
    assert why in dialog._why.text() and dialog.values is None


def test_files(tab, wait, monkeypatch, tmp_path):
    tab._show_files()
    files = tab._files
    wait(lambda: files._table.rowCount() == 3)
    assert not files._look.isEnabled()
    files._table.selectRow(0)
    files._view()
    wait(lambda: not files._picture.isHidden())
    assert files._picture.pixmap().width() == 480
    files._table.selectRow(1)
    files._view()
    wait(lambda: files.findChildren(gui_records.RecordingWindow))
    path = tmp_path / "a.csv"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (str(path), ""))
    files._choose()
    wait(lambda: "Saved" in files._state.text())
    assert path.read_bytes() == sim._LOG_CSV
    files._choose()
    wait(lambda: "already exists" in files._state.text())
    files.close()
    wait(lambda: tab._files is None)
    assert tab._last  # readings go on


def test_closing_stops_a_copy(tab, wait, monkeypatch):
    """At 5 ms or more for each of its 5000 pieces, the copy cannot end by itself during the test."""
    ask = tab.sim.query_bytes

    def slow(message, timeout=8.0):
        if message.startswith("MMEM:DATA?"):
            time.sleep(0.005)
        return ask(message, timeout)

    monkeypatch.setattr(tab.sim, "query_bytes", slow)
    tab._show_files()
    files = tab._files
    wait(lambda: not files._busy)
    tab.sim.csv["LOGS/LOG001.CSV"] = bytes(30_000_000)
    files._table.selectRow(1)
    files._view()
    wait(lambda: " kB" in files._state.text())
    assert "USB" not in files._state.text()  # it is the way already
    files.close()
    tab._last = None
    wait(lambda: tab._last, 3)


def slow_files(tab, monkeypatch, seconds):
    ask = tab.sim.query_bytes

    def slow(message, timeout=8.0):
        if message.startswith("MMEM:DATA?"):
            time.sleep(seconds)
        return ask(message, timeout)

    monkeypatch.setattr(tab.sim, "query_bytes", slow)


def test_cancel_a_copy(tab, wait, monkeypatch):
    """At 50 ms for each of its 321 pieces, the copy cannot end by itself during the test."""
    slow_files(tab, monkeypatch, 0.05)
    lost = []
    tab.link.disconnected.connect(lost.append)
    tab._show_files()
    files = tab._files
    wait(lambda: not files._busy)
    tab.link.do(lambda m: setattr(m, "bluetooth", True))
    assert files._cancel.isHidden() and files._bar.isHidden()
    files._table.selectRow(0)
    files._view()
    wait(lambda: "kB/s, about" in files._state.text() and not files._picture.isHidden())
    assert not files._cancel.isHidden() and files._bar.maximum() == 1000 and files._bar.value() > 0
    assert files._picture.pixmap().height() == 320  # rough, but there
    assert "With a USB cable" in files._state.text()
    tab._last = None
    files._cancel.click()
    assert files._cancel.isHidden() and files._bar.isHidden() and "not complete" in files._state.text()
    assert files.isVisible() and files._look.isEnabled() and not files._pictures
    files._table.selectRow(1)
    files._view()  # at once: what was cancelled does not end this one
    wait(lambda: files.findChildren(gui_records.RecordingWindow))
    wait(lambda: tab._last)  # readings go on
    assert not lost


def test_cancel_before_it_began(tab, wait):
    tab._show_files()
    files = tab._files
    wait(lambda: not files._busy)
    hold = threading.Event()
    tab.link.do(lambda m: hold.wait(5))
    files._table.selectRow(0)
    files._view()
    files._cancel.click()
    asked = len(tab.sim.sent)
    hold.set()
    tab._last = None
    wait(lambda: tab._last)
    assert not any(m.startswith("MMEM") for m in tab.sim.sent[asked:]) and files._state.text() == "Stopped"


def test_a_picture_is_copied_once(tab, wait, monkeypatch, tmp_path):
    tab._show_files()
    files = tab._files
    wait(lambda: not files._busy)
    files._table.selectRow(0)
    files._view()
    wait(lambda: not files._busy)

    def copies():
        return sum(m.startswith("MMEM:DATA") for m in tab.sim.sent)

    before, path = copies(), tmp_path / "a.png"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (str(path), ""))
    files._view()
    files._choose()
    assert "Saved a.png" in files._state.text() and path.exists()
    files._choose()
    assert "already exists" in files._state.text() and copies() == before
    files._list()  # the name can be another picture's by now
    wait(lambda: not files._busy)
    files._view()
    wait(lambda: not files._busy)
    assert copies() > before


def test_delete_a_file(tab, wait, monkeypatch):
    tab._show_files()
    files = tab._files
    wait(lambda: not files._busy)
    assert not files._remove.isEnabled()
    files._table.selectRow(0)
    files._view()
    wait(lambda: not files._busy)
    asked, answer = [], False
    monkeypatch.setattr(files, "_sure", lambda name: asked.append(name) or answer)
    files._remove.click()
    assert asked == ["SHOTS/S000.BMP"] and not files._busy and not files._picture.isHidden()
    answer = True
    files._remove.click()
    wait(lambda: not files._busy)
    assert "Deleted SHOTS/S000.BMP. 2 files" in files._state.text() and "SHOTS/S000.BMP" not in tab.sim.files
    assert files._table.rowCount() == 2 and files._picture.isHidden() and not files._pictures
    assert files._chosen() is None and not files._remove.isEnabled()  # no second one by a second click


def test_delete_asks_with_cancel_chosen(tab, wait, monkeypatch):
    tab._show_files()
    seen = []
    monkeypatch.setattr(QMessageBox, "exec", lambda box: seen.append((box.text(), box.informativeText(), box.defaultButton().text())))
    assert not tab._files._sure("SHOTS/S000.BMP")
    assert "S000.BMP" in seen[0][0] and "undone" in seen[0][1] and "Cancel" in seen[0][2]


def test_no_delete_over_bluetooth(tab, wait, monkeypatch):
    tab._show_files()
    files = tab._files
    wait(lambda: not files._busy)
    monkeypatch.setattr(tab.link, "bluetooth", True)
    files._table.selectRow(0)
    files._update()
    assert files._look.isEnabled() and not files._remove.isEnabled() and "USB" in files._remove.toolTip()


def test_recording_window():
    QApplication.instance() or QApplication([])
    recorded = csvlog.load(["time,elapsed_s,temperature,unit,target,heater_w", "2026-01-02T03:04:05,0,20,°C,,0", "x,1,30,°C,200,90"])
    w = gui_records.RecordingWindow(recorded, "a.csv")
    assert [w._choice.itemText(i) for i in range(w._choice.count())] == ["Temperature", "Target", "Heater w"]
    assert "min 20.0 °C" in w._stats.text() and "2 readings" in w._stats.text()
    w._choice.setCurrentIndex(2)
    assert "90.000 W" in w._stats.text()
    w._plot.setXRange(0.5, 2)
    assert "1 readings" in w._stats.text()


def test_open_recording(monkeypatch, tmp_path):
    QApplication.instance() or QApplication([])
    said = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: said.append(a[2]))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: ("", ""))
    assert gui_records.open_recording(None) is None
    (tmp_path / "a.csv").write_text("a,b\n1,2\n")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a: (str(tmp_path / "a.csv"), ""))
    assert gui_records.open_recording(None) is None and "not a recording" in said[0]
    (tmp_path / "a.csv").write_text("time_s,volts\n0,1\n1,2\n")
    assert gui_records.open_recording(None).windowTitle() == "a.csv"
