import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("pyqtgraph")
from PySide6.QtCore import QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QWheelEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from benchbuddy.devices import dl16  # noqa: E402
from benchbuddy.gui import logic as gui_logic  # noqa: E402


@pytest.fixture
def tab():
    app = QApplication.instance() or QApplication([])
    tab = gui_logic.LogicTab(True)
    tab.resize(820, 640)
    tab.show()
    app.processEvents()
    yield tab
    tab.stop()
    tab.close()


def view(tab):
    a, b = tab._plot.getViewBox().viewRange()[0]
    return a, b, b - a


def scroll(tab, dx, dy):
    spot = QPointF(tab._plot.viewport().rect().center())
    QApplication.sendEvent(tab._plot.viewport(), QWheelEvent(
        spot, tab._plot.viewport().mapToGlobal(spot), QPoint(dx, dy), QPoint(), Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False))


SIM = dl16.SimAnalyzer()


def test_a_capture_opens_on_five_cycles(tab):
    tab._on_captured(SIM.capture())  # 100 cycles of 1 kHz
    assert 0.005 <= view(tab)[2] <= 0.006
    tab._fit()
    assert view(tab)[2] == pytest.approx(0.1)


def test_a_repeated_capture_keeps_the_view(tab):
    tab._on_captured(SIM.capture())
    tab._zoom(0.5)
    before = view(tab)
    tab._on_captured(SIM.capture())
    assert view(tab) == pytest.approx(before)


def test_a_signal_after_a_flat_capture_is_shown(tab):
    flat = SIM.capture(channels=(0,))
    rec = SIM.capture(channels=(0,))
    flat.signals[0] = gui_logic.dl16.analysis.Signal(0, [], flat.samples)
    tab._on_captured(flat)
    assert view(tab)[2] == pytest.approx(0.1) and "No channel changes" in tab._state.text()
    tab._on_captured(rec)
    assert view(tab)[2] < 0.01


def test_chosen_channel_and_one_edge():
    rec = SIM.capture(seconds=0.02)
    a, b = gui_logic.interesting(rec, 1)
    assert 0 <= a < b and b - a < 0.001  # a few characters of the serial line
    assert gui_logic.interesting(rec, 5) is None
    one = SIM.capture(rate=1_000_000, seconds=0.0006, channels=(0,))
    a, b = gui_logic.interesting(one)
    assert one.signals[0].nedges == 1 and a < 0.0005 < b


def test_trigger_is_in_view(tab):
    rec = SIM.capture(trigger={0: "rising"}, before=50)
    tab._on_captured(rec)
    a, b, _ = view(tab)
    assert a <= 0 <= b


def test_scrolling(tab):
    tab._on_captured(SIM.capture())
    a, b, width = view(tab)
    scroll(tab, 0, 60)
    assert view(tab)[2] < width
    scroll(tab, 0, -60)
    a, b, width = view(tab)
    scroll(tab, -100, 0)
    assert view(tab)[0] > a and view(tab)[2] == pytest.approx(width)
    scroll(tab, 100_000, 0)
    assert view(tab)[0] == pytest.approx(0) and view(tab)[2] == pytest.approx(width)


def test_double_click_zooms_to_that_trace(tab):
    tab._on_captured(SIM.capture())
    tab._fit()
    spot = tab._plot.mapFromScene(tab._plot.getViewBox().mapViewToScene(QPointF(0.05, 0.35 - 1)))
    QTest.mouseDClick(tab._plot.viewport(), Qt.LeftButton, Qt.NoModifier, spot)
    assert view(tab)[2] < 0.001  # channel 1, the serial line


def test_presets_fit_all_channels(tab):
    for i, (rate, seconds) in enumerate(gui_logic.PRESETS.values()):
        assert seconds <= dl16.longest(rate, 16, before=True)
        tab._use_preset(i)
        assert (tab._rate.currentData(), tab._time.currentData(), tab._preset.currentIndex()) == (rate, seconds, i)
    tab._time.setCurrentIndex(0)
    assert tab._preset.currentText() == "Custom"


def test_record_until_stop(tab, wait):
    tab._channels.setText("0-1")
    tab._time.setCurrentIndex(tab._time.count() - 1)
    assert not tab._trigger.isEnabled() and not tab._repeat.isEnabled() and tab._preset.currentText() == "Custom"
    tab._toggle()
    wait(lambda: tab._live)
    assert "Press Stop" in tab._state.text() and not tab._save.isEnabled()
    assert view(tab)[1] == pytest.approx(tab._rec.seconds)  # follows the newest part
    tab._toggle()
    wait(lambda: not tab._busy)
    assert tab._rec.samples > 0 and tab._rec.problem is None and tab._save.isEnabled()
    tab._time.setCurrentIndex(0)
    assert tab._trigger.isEnabled()


def test_too_fast_to_record_without_an_end(tab, wait):
    tab._rate.setCurrentIndex(tab._rate.findData(250_000_000))
    tab._time.setCurrentIndex(tab._time.count() - 1)
    tab._toggle()
    wait(lambda: not tab._busy)
    assert "continuously" in tab._state.text()
