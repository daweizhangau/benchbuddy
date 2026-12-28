"""The window: the tabs, and the line and the warning bar under them."""

import os
import sys
import time
from pathlib import Path

from PySide6.QtCore import QByteArray, QEventLoop, QTranslator
from PySide6.QtGui import QAction, QIcon, QKeySequence
from PySide6.QtWidgets import QApplication, QComboBox, QLabel, QMainWindow, QStatusBar, QTabWidget, QVBoxLayout, QWidget

from .bench import GeneratorTab, ScopeTab
from .link import Link
from .logic import LogicTab
from .memory import Memory
from .meter import MeterTab
from .plate import PlateTab

LET_GO = 3  # s for all devices together when the window closes


class Window(QMainWindow):
    def __init__(self, simulate=False, bluetooth=False):
        super().__init__()
        self.setWindowTitle("BenchBuddy" + (" (simulated)" if simulate else ""))
        self._closed = False
        self._memory = Memory(simulate)
        self.link = Link(simulate, bluetooth or self._memory.flag("window/bluetooth"))
        self._build()
        self._restore()
        self._set_live(False)
        self._meter_tab.status.connect(self._status.setText)
        self.link.connected.connect(self._on_connected)
        self.link.disconnected.connect(self._on_disconnected)
        for message in (self.link.failed, self._scope_tab.message, self._gen_tab.message):
            message.connect(lambda text: self._foot.showMessage(text, 10_000))
        self.link.start()

    def _build(self):
        self._tabs = QTabWidget()
        self._tabs.setDocumentMode(True)
        self._meter_tab = MeterTab(self.link)
        self._scope_tab, self._gen_tab = ScopeTab(self.link), GeneratorTab(self.link)
        self._logic_tab = LogicTab(self.link.simulate)
        self._plate_tab = PlateTab(self.link.simulate)
        for name, tab in (
            ("Meter", self._meter_tab), ("Scope", self._scope_tab), ("Generator", self._gen_tab), ("Logic", self._logic_tab),
            ("Hot plate", self._plate_tab),
        ):
            self._tabs.addTab(tab, name)
        self._tabs.currentChanged.connect(self._show_tab)
        self._foot = QStatusBar()  # not the window's own, which would be under the warning bar
        self._foot.setSizeGripEnabled(False)
        whole = QWidget()
        rows = QVBoxLayout(whole)
        rows.setContentsMargins(0, 0, 0, 0)
        rows.setSpacing(0)
        rows.addWidget(self._tabs, 1)
        rows.addWidget(self._foot)
        rows.addWidget(self._plate_tab.bar)
        self.setCentralWidget(whole)
        self._status = QLabel()
        self._foot.addWidget(self._status, 1)
        self._connection = QComboBox()
        self._connection.addItems(["USB", "Bluetooth"])
        self._connection.setCurrentIndex(int(self.link.bluetooth))
        self._connection.setAccessibleName("Connection")
        self._connection.setToolTip("Bluetooth needs no cable and no pairing. It is slower, and Auto and full captures need USB.")
        self._connection.activated.connect(self._choose_connection)
        self._foot.addPermanentWidget(self._connection)
        self._build_menu()
        self.resize(840, 780)

    def _remembered(self):
        return {"meter": self._meter_tab, "logic": self._logic_tab, "hot_plate": self._plate_tab}

    def _restore(self):
        """As it was left. This changes nothing on a device."""
        if isinstance(place := self._memory.get("window/geometry"), QByteArray):
            self.restoreGeometry(place)
        for name, tab in self._remembered().items():
            self._memory.restore(name, tab.choices())
        if (index := self._memory.number("window/tab", 0, self._tabs.count() - 1)) is not None:
            self._tabs.setCurrentIndex(index)
        if self._memory.flag("hot_plate/connected"):
            self._plate_tab.resume()

    def _remember(self):
        self._memory.set("window/geometry", self.saveGeometry())
        self._memory.set("window/tab", self._tabs.currentIndex())
        self._memory.set("hot_plate/connected", self._plate_tab.connected)
        for name, tab in self._remembered().items():
            self._memory.keep(name, tab.choices())

    def _build_menu(self):
        """On a Mac both go to the menu that macOS makes for the app."""
        menu = self.menuBar().addMenu("BenchBuddy")
        for text, keys, role, do in (
            ("Settings…", "Ctrl+,", QAction.MenuRole.PreferencesRole, self._plate_tab.open_settings),  # Ctrl is ⌘ on a Mac
            ("Quit", QKeySequence.StandardKey.Quit, QAction.MenuRole.QuitRole, self.close),
        ):
            action = menu.addAction(text)
            action.setShortcut(QKeySequence(keys))
            action.setMenuRole(role)
            action.triggered.connect(do)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == event.Type.PaletteChange and hasattr(self, "_status"):
            self._meter_tab.theme()
            self._scope_tab.theme()
            self._logic_tab.theme()
            self._plate_tab.theme()

    def _show_tab(self, index):
        self.link.view = ("meter", "scope", "generator", "logic", "plate")[index]
        self._plate_tab.show_tab(self.link.view == "plate")
        self._foot.setVisible(index < 3)  # it is about the meter
        self._meter_tab.gap()  # the trend is not read while another tab is shown

    def _choose_connection(self, index):
        self.link.bluetooth = bool(index)
        self._memory.set("window/bluetooth", bool(index))

    def _set_live(self, live):
        for tab in (self._scope_tab, self._gen_tab):
            tab.setEnabled(live)

    def _on_connected(self, info, shared):
        self._set_live(True)
        bluetooth = info["connection"] == "bluetooth"
        self._scope_tab.set_bluetooth(bluetooth)
        self._status.setText(
            f"{info['model']}, {info['firmware']}, over {'Bluetooth' if bluetooth else 'USB'}"
            + (", shared through another program" if shared and not bluetooth else ""))

    def _on_disconnected(self, why):
        self._set_live(False)
        self._status.setText(why)
        self._scope_tab.lost()
        self._gen_tab.lost()

    def closeEvent(self, event):
        if not self._closed:
            self._closed = True
            self._remember()
            self.hide()
            QApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)  # it is gone before the waiting begins
            self._let_go()
        super().closeEvent(event)

    def _let_go(self):
        """Close files and release the devices, all at once. A device that does not answer must not hold up the end."""
        end = time.monotonic() + LET_GO
        self._meter_tab.stop()
        links = self.link, self._logic_tab, self._plate_tab
        for link in links:
            link.stop(0)
        for link in links:
            link.stop(max(0, end - time.monotonic()))


def icon():
    """Every size: the small ones are drawn simpler."""
    icon = QIcon()
    for path in (Path(__file__).parent / "icons").glob("*.png"):
        icon.addFile(str(path))
    return icon


class MacWords(QTranslator):
    """Qt names the entry in the Mac's app menu itself, by its old name."""

    def translate(self, context, text, note=None, n=-1):
        return "Settings…" if context == "MAC_APPLICATION_MENU" and text.startswith("Preferences") else None


def run(simulate=False, bluetooth=False):
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("BenchBuddy")
    app.setApplicationDisplayName("BenchBuddy")
    if "BENCHBUDDY_APP" not in os.environ:  # the Mac app has its own
        app.setWindowIcon(icon())
    words = MacWords()
    app.installTranslator(words)
    window = Window(simulate, bluetooth)
    window.show()
    if app.platformName() == "cocoa":  # not when it is tried without a screen
        # The app starts without a Dock icon, for the Bluetooth bridge.
        import AppKit

        AppKit.NSApp.setActivationPolicy_(AppKit.NSApplicationActivationPolicyRegular)
        AppKit.NSApp.activateIgnoringOtherApps_(True)
    return app.exec()
