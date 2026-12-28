"""Takes the README's pictures of the window, with simulated instruments and without showing it.

    python tools/screenshots.py docs/images

Each tab has its own process, so together they take as long as the slowest.
"""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

TABS = {"meter": 20, "scope": 3, "logic": 4, "plate": 25}  # seconds until there is something to see
if len(sys.argv) == 2:
    jobs = [subprocess.Popen([sys.executable, __file__, sys.argv[1], name]) for name in TABS]
    sys.exit(max([job.wait() for job in jobs]))

os.environ["BENCHBUDDY_DIR"] = tempfile.mkdtemp()  # not the settings of whoever runs this
from PySide6.QtCore import QEventLoop, QSettings, Qt, QTimer
from PySide6.QtWidgets import QApplication

from benchbuddy.gui import memory, sounds
from benchbuddy.gui.window import Window


class Silent:
    def __init__(self, render):
        pass

    def close(self):
        pass


def run(seconds):
    loop = QEventLoop()
    QTimer.singleShot(int(seconds * 1000), loop.quit)
    loop.exec()


out = Path(sys.argv[1])
out.mkdir(parents=True, exist_ok=True)
sounds.open_stream = Silent
memory.settings = lambda: QSettings(os.environ["BENCHBUDDY_DIR"] + "/settings.ini", QSettings.IniFormat)
app = QApplication([])
app.styleHints().setColorScheme(Qt.ColorScheme.Light)
window = Window(simulate=True)
window.setAttribute(Qt.WA_DontShowOnScreen)
window.show()
name = sys.argv[2]
window._tabs.setCurrentIndex(["meter", "scope", "generator", "logic", "plate"].index(name))
run(1)
if name == "logic":
    window._logic_tab._go.click()
run(TABS[name])
window.grab().save(str(out / f"{name}.png"))
window.close()
