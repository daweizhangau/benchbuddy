"""The Hot plate tab and its warning bar, on a simulated plate."""

from datetime import datetime

import pytest

from benchbuddy.devices import hp15


def test_tab(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("pyqtgraph")
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtWidgets import QApplication

    from benchbuddy.gui.plate import PlateTab, SettingsBox

    app = QApplication.instance() or QApplication([])
    tab = PlateTab(simulate=True)
    assert "may be hot" in tab._hot.text() and not tab._flashing  # nothing read yet
    played = []
    tab._sounds.play = played.append

    def wait():
        loop = QEventLoop()
        QTimer.singleShot(700, loop.quit)
        loop.exec()

    try:
        tab.show_tab(True)
        wait()
        assert tab._number.text().endswith("°C") and tab._record.isEnabled()
        assert tab._settings._stages["soldering"][1].value() == 120 and tab._doing.text().startswith("Heating to 220 °C (T1)")
        assert tab._hot.text().startswith("Heating, ") and not tab._settings._presets[1].isEnabled()
        tab._on_status(hp15.parse_status(hp15.struct.pack("<HBBBBHH", 180, 100, 200, 25, 0, 0, 0), datetime.now()))
        assert tab._hot.text().startswith("STILL HOT") and tab._settings._presets[1].isEnabled()
        for i, shown in enumerate(((True, False), (False, True), (True, True))):
            tab._chart.setCurrentIndex(i)
            assert (not tab._plot.isHidden(), not tab._power.isHidden()) == shown
        tab.link.status.disconnect(tab._on_status)
        tab.show_tab(False)
        assert tab.link._wanted.is_set()  # still hot: it keeps watching
        tab._on_disconnected("Lost")
        assert tab._number.text() == "----" and "180 °C" in tab._hot.text() and tab._flashing and app

        def read(temperature, state=0, heater=0):
            tab._on_status(hp15.parse_status(hp15.struct.pack("<HBBBBHH", temperature, 100, 200, 25, heater, state, 0), datetime.now()))

        heat = 2 << 12 | 220
        assert tab._sounds._tone._stream is None  # lost: a tone would claim a temperature
        read(30)
        assert tab._hot.text() == "Hot plate not hot" and not tab._flashing and not tab.link._wanted.is_set()  # lets go
        played.clear()
        read(30, heat, 90)
        assert "Heating" in tab._hot.text() and played == []
        colors = []
        for t in (45, 59):
            read(t, heat, 90)
            assert tab._hot.text() == f"Heating, {t} °C" and not tab._flashing and tab.link._wanted.is_set()
            assert played == [] and tab._sounds._tone._stream is None and tab.bar.isHidden()
        for t in (59, 60, 100, 150, 216, 217, 220, 223, 218):
            read(t, heat, 90)
            colors.append(tab._color.name())
        assert tab._sounds._celsius == 218 and tab._sounds._tone._stream
        assert played == ["hot", "target"] and tab._flashing and len(set(colors[1:5])) == 4
        tab._read_at -= 10  # no reading for a while
        tab._tick()
        tab._tick()
        assert played == ["hot", "target", "hot"] and tab._number.text() == "----" and "may be hot: it was 218 °C at" in tab._hot.text()
        for t in (100, 62, 60, 59, 60, 61, 59, 58):  # one sound, although it goes to and fro
            read(t)
            assert tab._flashing == (t >= 60) and tab.bar.isHidden() == (t < 60)
        assert tab._hot.text() == "Warm, 58 °C" and tab._sounds._tone._stream is None
        assert played == ["hot", "target", "hot", "cool"]
        read(44)
        assert tab._sounds._tone._stream is None
        tab._volume.setValue(60)
        assert tab._sounds._tone._stream and tab._sample.isActive()  # a sample, although it is cold
        read(40)
        assert tab._sounds._tone._stream
        tab._hum()
        assert tab._sounds._tone._stream is None
        assert played == ["hot", "target", "hot", "cool"] and tab._hot.text() == "Hot plate not hot"
        tab._read_at -= 10
        tab._tick()
        assert "may be hot" in tab._hot.text() and tab._color.name() == "#5c5c5c"  # not the cool colour
        box, saved = SettingsBox(), []
        box.save.connect(lambda *c: saved.append(c))
        info = hp15.Hp15(hp15.SimHp15(cold=True)).info()
        box.show_info(info)
        box.allow(True)
        assert not box.changed and not box._save.isEnabled()
        box._presets[2].setValue(240)
        box._stages["soldering"][1].setValue(90)
        box._save.click()
        assert saved == [({2: 240}, {"soldering": (230, 90)})]
        box.allow(False)
        assert not box._save.isEnabled()
        box.allow(True)
        box._undo.click()
        assert not box.changed and box._presets[2].value() == 250
        info["presets_c"]["T1"] = 60  # outside the limits: shown as it is
        box.show_info(info)
        assert box._presets[1].value() == 60
    finally:
        tab.stop()
    assert not tab._sounds.on  # closing the window makes no noise


def test_warning_under_every_tab(monkeypatch):
    pytest.importorskip("PySide6")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from benchbuddy.gui import plate as gui_plate
    from benchbuddy.gui.window import Window

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(gui_plate.Sounds, "play", lambda *a: None)
    monkeypatch.setattr(gui_plate.PlateLink, "want", lambda *a: None)
    w = Window(simulate=True)

    def read(temperature, heater=0):
        plate._on_status(hp15.parse_status(hp15.struct.pack("<HBBBBHH", temperature, 100, 200, 25, heater, 0, 0), datetime.now()))

    try:
        plate = w._plate_tab
        w.show()
        assert not plate.bar.isVisible()  # nothing known, and it is not about this tab
        w._tabs.setCurrentWidget(plate)
        assert plate.bar.isVisible() and "unknown" in plate._hot.text()
        read(180)
        for i in range(w._tabs.count()):
            w._tabs.setCurrentIndex(i)
            app.processEvents()
            assert plate.bar.isVisible() and plate._mute.isVisible() and "180 °C" in plate._hot.text()
            assert plate.bar.mapTo(w, plate.bar.rect().bottomLeft()).y() == w.height() - 1  # the very bottom
        w._tabs.setCurrentIndex(0)
        plate._on_disconnected("Lost")
        plate._on_disconnected("Looking")
        assert plate.bar.isVisible() and plate._flashing and plate._hot.text().count(" at ") == 1
        plate._watch_until = 0
        plate._tick()
        assert plate.bar.isVisible() and not plate._flashing
        read(30)
        assert not plate.bar.isVisible()
        read(50, 90)
        assert not plate.bar.isVisible()  # below 60 °C, no warning
        plate._on_disconnected("Lost")
        assert plate.bar.isVisible() and "may be hot: it was heating, 50 °C at" in plate._hot.text()  # and it may go on
    finally:
        w.close()
