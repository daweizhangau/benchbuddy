"""The window as a whole, with the Scope and Generator tabs, on simulated devices."""

import os
import threading
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("pyqtgraph")
from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from benchbuddy.devices import dm40
from benchbuddy.errors import DeviceNotFound, TransportError
from benchbuddy.gui.memory import Memory
from benchbuddy.gui.settings import SettingsDialog
from benchbuddy.gui.window import Window, icon
from benchbuddy.transports.sim import SimDm40


@pytest.fixture
def sim():
    return SimDm40(0.01)


@pytest.fixture
def window(monkeypatch, wait, sim):
    QApplication.instance() or QApplication([])
    monkeypatch.setattr(dm40, "open_device", lambda **k: dm40.Dm40(sim, bluetooth=k["bluetooth"]))
    w = Window(simulate=True)
    w.show()
    wait(lambda: w._meter_tab._last)
    yield w
    w.close()


def choose(box, value):
    """As if the person picked it."""
    i = box.findData(value)
    box.setCurrentIndex(i)
    box.activated.emit(i)


def test_tabs_and_connection(window, wait):
    assert "over USB" in window._status.text() and window._scope_tab.isEnabled()
    for i, view in enumerate(("meter", "scope", "generator", "logic", "plate")):
        window._tabs.setCurrentIndex(i)
        assert window.link.view == view and window._foot.isHidden() == (i > 2)
    window._tabs.setCurrentIndex(0)
    window._connection.setCurrentIndex(1)
    window._connection.activated.emit(1)
    wait(lambda: "over Bluetooth" in window._status.text())
    assert not window._scope_tab._auto.isEnabled()
    QApplication.sendEvent(window, QEvent(QEvent.PaletteChange))


def test_a_lost_meter_comes_back(window, wait, monkeypatch, sim):
    tab, ask = window._meter_tab, sim.query_bytes

    def gone(*_):
        raise TransportError("Lost the USB connection to the meter.")

    sim.query_bytes = gone
    monkeypatch.setattr(dm40, "open_device", lambda **k: (_ for _ in ()).throw(DeviceNotFound("none")))
    wait(lambda: "Looking for a DM40" in window._status.text())
    assert tab._number.text() == "----" and not tab._range.isEnabled() and not window._gen_tab.isEnabled()
    sim.query_bytes = ask
    monkeypatch.setattr(dm40, "open_device", lambda **k: dm40.Dm40(sim))
    wait(lambda: tab._last)
    assert tab._range.isEnabled() and window._scope_tab.isEnabled()


def test_record(window, wait, monkeypatch, tmp_path):
    tab, path, said = window._meter_tab, tmp_path / "r.csv", []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a: said.append(a[1]))
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: ("", ""))
    tab._record.click()
    assert tab._log is None
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (str(path), ""))
    tab._record.click()
    window._tabs.setCurrentIndex(1)  # goes on under another tab
    wait(lambda: tab._log.rows >= 3)
    tab._record.click()
    assert "Saved" in window._status.text() and len(path.read_text().splitlines()) >= 4
    tab._record.click()
    assert said == ["File exists"]
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (str(tmp_path / "none" / "r.csv"), ""))
    tab._record.click()
    assert said[1:] == ["Cannot record"] and tab._log is None


def test_a_full_disk_ends_the_recording(window, wait, monkeypatch, tmp_path):
    tab = window._meter_tab
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (str(tmp_path / "r.csv"), ""))
    tab._record.click()

    def full(_):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(tab._log, "add", full)
    wait(lambda: tab._log is None)
    assert "Recording stopped: No space" in window._status.text() and not window.link.recording


def test_range_rate_and_alert(window, wait, sim):
    tab = window._meter_tab
    choose(tab._range, 60.0)
    wait(lambda: tab._last.autorange is False and tab._badge.text() == "Range 60 V")
    choose(tab._rate, dm40.RATES["fast"])
    wait(lambda: tab._last and dm40.Dm40(sim).rate() == dm40.RATES["fast"])
    window.link.do(lambda m: m.set_power("ac"))
    wait(lambda: window._foot.currentMessage())
    ask = sim.query_bytes
    sim.query_bytes = lambda m, t=8.0: (r := ask(m, t)) and r.replace(b";NONE;", b";AJACK;")
    wait(lambda: tab._message.text() == dm40.ALERTS["AJACK"])
    sim.query_bytes = ask
    wait(lambda: tab._message.text() == " ")


def test_scope(window, wait, monkeypatch, tmp_path):
    tab = window._scope_tab
    window._tabs.setCurrentIndex(1)
    wait(lambda: "Vpp" in tab._measures.text() and tab._curve.xData is not None)
    choose(tab._time, 0.001)
    wait(lambda: tab._time.currentData() == 0.001 and tab._low_high[1] - tab._low_high[0] == pytest.approx(0.01, rel=0.05))
    choose(tab._slope, "falling")
    tab._level.setValue(0.25)
    wait(lambda: tab._level_line.value() == pytest.approx(0.25))
    assert tab._slope.currentData() == "falling"
    tab._run.click()
    wait(lambda: tab._run.text() == "Run")
    tab._run.click()
    wait(lambda: tab._run.text() == "Stop")
    path = tmp_path / "w.csv"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (str(path), ""))
    tab._save.click()
    assert tab._save.text() == "Saving…"
    wait(lambda: "44032 points" in window._foot.currentMessage())  # in the window's own line
    assert path.exists() and tab._save.isEnabled()
    tab._save.click()
    wait(lambda: "already exists" in window._foot.currentMessage())
    tab.capture_to(tmp_path / "none" / "w.csv")
    wait(lambda: "Cannot write" in window._foot.currentMessage())


def test_scope_waiting_for_a_trigger(window, wait, sim):
    tab = window._scope_tab
    window._tabs.setCurrentIndex(1)
    wait(lambda: "Vpp" in tab._measures.text())
    sim.waiting = True
    wait(lambda: "No measurements" in tab._measures.text() and "previous" in tab._state.text())
    assert "Vpp" not in tab._measures.text() and tab._curve.opacity() < 0.5
    sim.waiting = False
    wait(lambda: "Vpp" in tab._measures.text() and tab._state.text() == "Triggered")
    assert tab._curve.opacity() == 1


def test_a_step_that_is_not_in_the_list(window):
    box = window._scope_tab._volts
    window._scope_tab._select(box, 0.123, lambda v: f"{v} V")
    assert box.currentText() == "0.123 V" and box.currentData() == 0.123


def test_generator(window, wait):
    tab = window._gen_tab
    window._tabs.setCurrentIndex(2)
    wait(lambda: tab._freq.text())
    assert tab._switch.text() == "Turn output on" and not tab._apply.isEnabled()
    choose(tab._wave, "square")
    tab._freq.setText("a lot")
    tab._freq.textEdited.emit("a lot")
    tab._apply.click()
    wait(lambda: "Type the frequency" in window._foot.currentMessage())
    tab._freq.setText("2k")
    tab._vpp.setValue(2)
    tab._auto.setChecked(True)
    tab._switch.click()
    wait(lambda: tab._on and not tab._edited)
    assert tab._switch.text() == "Turn output off" and "2" in tab._state.text() and tab._duty.isEnabled()
    tab._freq.setText("rubbish")  # does not keep it from being switched off
    tab._switch.click()
    wait(lambda: not tab._on)


def test_a_refused_generator_setting_stays_in_the_form(window, wait):
    tab = window._gen_tab
    window._tabs.setCurrentIndex(2)
    wait(lambda: tab._freq.text())
    choose(tab._wave, "square")
    tab._freq.setText("1M")
    tab._vpp.setValue(1)
    tab._apply.click()
    wait(lambda: window._foot.currentMessage())
    assert tab._edited and tab._freq.text() == "1M" and not tab._on


def test_menu_opens_the_settings(window, monkeypatch):
    shown = []
    monkeypatch.setattr(SettingsDialog, "exec", lambda self: shown.append(self) and 0)
    settings, leave = window.menuBar().actions()[0].menu().actions()
    assert settings.shortcut().toString() == "Ctrl+,"
    settings.trigger()
    assert "simulated" in shown[0]._note.text() and not shown[0]._save.isEnabled()
    leave.trigger()
    assert not window.isVisible()


def test_icon_has_every_size():
    QApplication.instance() or QApplication([])
    assert sorted(s.width() for s in icon().availableSizes()) == [16, 22, 24, 32, 48, 64, 128, 256, 512]


def test_window_is_remembered(window, sim, wait):
    window.resize(790, 760)  # fits on the small screen of the tests
    size = window.size()
    for box, text in ((window._meter_tab._span, window._meter_tab._span.itemText(2)), (window._logic_tab._time, "1 s"),
                      (window._logic_tab._rate, "50 MHz"), (window._logic_tab._trigger, "Channel 3"), (window._plate_tab._chart, "Power")):
        assert box.findText(text) >= 0
        box.setCurrentText(text)
    window._logic_tab._channels.setText("0-3")
    window._logic_tab._threshold.setValue(2.5)
    window._connection.setCurrentIndex(1)
    window._connection.activated.emit(1)
    window._tabs.setCurrentIndex(3)
    window.close()
    sent = []
    ask = sim.query_bytes
    sim.query_bytes = lambda message, timeout=8.0: sent.append(message) or ask(message, timeout)
    again = Window(simulate=True)
    again.show()
    try:
        logic = again._logic_tab
        assert again._tabs.currentIndex() == 3 and again.link.view == "logic" and again.size() == size != (840, 780)
        assert again.link.bluetooth and again._connection.currentText() == "Bluetooth"
        assert (logic._time.currentData(), logic._rate.currentData(), logic._trigger.currentData()) == (1, 50_000_000, 3)
        assert logic._channels.text() == "0-3" and logic._threshold.value() == 2.5 and logic._preset.currentText() == "Custom"
        assert again._meter_tab._span.currentIndex() == 2 and again._plate_tab._chart.currentText() == "Power"
        assert not again._plate_tab.link._wanted.is_set()  # it was not connected
        wait(lambda: "over" in again._status.text())
        assert sent and all("?" in m or m.startswith("*CLS") for m in sent), sent  # it only asks
    finally:
        again.close()
    real = Memory(simulate=False)
    assert real.get("window/tab") is None and not real.flag("window/bluetooth")  # trying the simulated one changes nothing here


def test_a_connected_plate_is_found_again(window, wait):
    window._tabs.setCurrentIndex(4)
    wait(lambda: window._plate_tab.connected)
    window._tabs.setCurrentIndex(0)  # it is hot, so it stays connected
    window.close()
    again = Window(simulate=True)
    try:
        assert again._tabs.currentIndex() == 0
        wait(lambda: again._plate_tab.connected)
        again._plate_tab._last = None
        again._plate_tab._want()
        assert not again._plate_tab.link._wanted.is_set()  # let go once it is cool
    finally:
        again.close()


def test_plate_is_not_looked_for_for_long(window, monkeypatch):
    plate = window._plate_tab
    monkeypatch.setattr(plate.link, "want", lambda on: wanted.append(on))
    wanted = []
    plate.resume()
    plate._resume_until = 1
    plate._on_disconnected("No hot plate found")
    assert wanted == [True, False]


def test_a_damaged_memory_does_no_harm(window):
    memory = window._memory
    window.close()
    for name, value in {"window/tab": "x", "window/geometry": "x", "logic/threshold": "x", "logic/rate": "7 MHz", "logic/wait": "99999"}.items():
        memory.set(name, value)
    again = Window(simulate=True)
    try:
        assert again._tabs.currentIndex() == 0 and again._logic_tab._threshold.value() == 1.6
        assert again._logic_tab._rate.currentData() == 20_000_000 and again._logic_tab._wait.value() == 3600
    finally:
        again.close()


def test_closing_does_not_wait_for_a_device(window, monkeypatch):
    """The window is gone at once, and a device that never answers holds up the end only for a moment."""
    from benchbuddy.gui import window as gui_window

    monkeypatch.setattr(gui_window, "LET_GO", 0.5)
    hang, seen = threading.Event(), []
    window.link.do(lambda meter: seen.append("asked") or hang.wait(20))
    let_go = window._let_go
    monkeypatch.setattr(window, "_let_go", lambda: seen.append(window.isVisible()) or let_go())
    start = time.monotonic()
    window.close()
    took = time.monotonic() - start
    hang.set()
    window.link.stop()
    assert took < 2 and False in seen and True not in seen
    window.close()  # again, as when the app is quit too
    assert seen.count(False) == 1


def test_closing_keeps_a_recording(window, wait, tmp_path, monkeypatch):
    path = tmp_path / "bench.csv"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(path), ""))
    window._meter_tab._toggle_record()
    wait(lambda: window._meter_tab._log and window._meter_tab._log.rows >= 3)
    window.close()
    lines = path.read_text().splitlines()
    assert len(lines) >= 4 and lines[-1].count(",") == lines[0].count(",")
