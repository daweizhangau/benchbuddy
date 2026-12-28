import time

import pytest


@pytest.fixture(autouse=True)
def own_folder(monkeypatch, tmp_path_factory):
    """No test sees the user's Home Assistant settings, or a program that is running."""
    monkeypatch.setenv("BENCHBUDDY_DIR", str(tmp_path_factory.mktemp("bb")))


@pytest.fixture(autouse=True)
def silent(monkeypatch, tmp_path):
    """No test makes a noise or changes the user's settings."""
    try:
        from PySide6.QtCore import QSettings

        from benchbuddy.gui import memory, sounds
    except ImportError:
        return

    class Stream:
        def __init__(self, render):
            self.render = render

        def close(self):
            pass

    monkeypatch.setattr(sounds, "open_stream", Stream)
    monkeypatch.setattr(memory, "settings", lambda: QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat))


@pytest.fixture
def wait():
    """Let Qt run until something is true. (QTest.qWait would hold up the other threads.)"""
    from PySide6.QtCore import QEventLoop, QTimer

    def until(happened, seconds=8):
        end = time.monotonic() + seconds
        while not happened():
            assert time.monotonic() < end, "did not happen in time"
            loop = QEventLoop()
            QTimer.singleShot(20, loop.quit)
            loop.exec()

    return until
