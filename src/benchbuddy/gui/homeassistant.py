"""The Home Assistant button of the Hot plate tab. It opens the settings."""

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QPushButton

from .. import homeassistant as ha
from ..errors import CompanionError
from .settings import SettingsDialog

RETRY = 15_000  # ms


class HomeAssistantButton(QPushButton):
    """Passes the readings on when set up; its text shows whether that works."""

    changed = Signal()  # `on` may be different now
    _news = Signal(object, bool, str)

    def __init__(self, simulate):
        super().__init__("Home Assistant…")
        self._simulate = simulate
        self._publisher = self._config = None
        self._news.connect(self._on_news)
        self._again = QTimer(self, singleShot=True, interval=RETRY)  # until another BenchBuddy lets go
        self._again.timeout.connect(self._publish)
        self.clicked.connect(self.open_settings)
        self._show()

    @property
    def on(self):
        return self._publisher is not None

    def start(self):
        """Go on with what was set up before."""
        if self._simulate:
            self.setEnabled(False)
            self.setToolTip("Not with a simulated hot plate")
            return
        try:
            self._config = ha.load()
        except CompanionError as e:
            self._show(False, str(e))
            return
        self._publish()

    def status(self, s):
        if self._publisher:
            self._publisher.status(s)

    def lost(self):
        if self._publisher:
            self._publisher.lost()

    def stop(self):
        self._again.stop()
        if self._publisher:
            self._publisher.close()
            self._publisher = None

    def _publish(self):
        if self._config:
            try:
                publisher = ha.Publisher(self._config, lambda ok, text: self._news.emit(publisher, ok, text))
            except CompanionError as e:
                self._show(False, str(e))
                self._again.start()
            else:
                self._publisher = publisher
                self._show(False, "Connecting…")
                publisher.start()
        else:
            self._show()
        self.changed.emit()

    def _on_news(self, publisher, ok, text):
        if publisher is self._publisher:  # not one that was replaced
            self._show(ok, text)

    def _show(self, ok=None, text="Let lights, air filter and ventilation follow the hot plate"):
        self._state = ok
        self.setText({None: "Home Assistant…", True: "Home Assistant: on", False: "Home Assistant: waiting"}[ok])
        self.setToolTip(text)

    def open_settings(self):
        """The settings window, also for the menu."""
        state = self.toolTip() if self._simulate or self._state is not None else ""
        dialog = SettingsDialog(self._config, self.window(), state, not self._simulate)
        dialog.setAttribute(Qt.WA_DeleteOnClose, False)
        if not dialog.exec():
            return
        self.apply(dialog.config)

    def apply(self, config):
        """Use this Config from now on; None removes the plate from Home Assistant."""
        old, self._config = self._config, config
        self.stop()
        text = None
        try:
            if config:
                ha.save(config)
            else:
                text = ha.switch_off(old)
        except (CompanionError, OSError) as e:
            self._config = old
            self._publish()
            self._show(False, f"Not changed. {e}")
            return
        self._publish()
        if text:
            self.setToolTip(text)
