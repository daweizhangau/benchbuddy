"""The Settings window."""

import threading

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

from .. import homeassistant as ha
from ..errors import CompanionError


class SettingsDialog(QDialog):
    """Asks for the MQTT broker, and tries it before anything is saved. `config` has the answer; None is remove.

    `state` tells how the connection is now. Without `allowed`, the fields only show what is set.
    """

    _tried = Signal(object, str, bool)  # the Config that was tried, what was wrong with it, whether to save it

    def __init__(self, config, parent=None, state="", allowed=True):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.config = self._old = config
        about = QLabel(
            "Shows the hot plate in Home Assistant, so lights, air filter and ventilation can follow it. "
            "Home Assistant can only watch the plate, not control it.")
        self._host = QLineEdit(config.host if config else "homeassistant.local")
        self._user = QLineEdit(config.user if config else "")
        self._password = QLineEdit(config.password if config else "")
        self._password.setEchoMode(QLineEdit.Password)
        self._port = QSpinBox()
        self._port.setRange(1, 65535)
        self._port.setValue(config.port if config else ha.PORT)
        self._tls = QCheckBox("Encrypted (TLS)")
        self._tls.setChecked(bool(config and config.tls))
        self._tls.toggled.connect(self._other_port)
        port = QHBoxLayout()
        port.addWidget(self._port)
        port.addWidget(self._tls)
        port.addStretch(1)
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        for label, field in (("MQTT broker", self._host), ("User name", self._user), ("Password", self._password), ("Port", port)):
            form.addRow(label, field)
        self._host.setToolTip("Usually the address of Home Assistant itself")
        login = QLabel("The user name and password are those of the MQTT broker. They are kept in a file that only you can read.")
        self._note = QLabel(state)
        for label in (about, login, self._note):
            label.setWordWrap(True)
        self._remove = QPushButton("Remove")
        self._remove.setToolTip("Take the plate out of Home Assistant and forget these settings")
        self._remove.setVisible(config is not None)
        self._remove.setAutoDefault(False)
        self._remove.clicked.connect(self._choose_remove)
        cancel = QPushButton("Cancel")
        cancel.setAutoDefault(False)
        cancel.clicked.connect(self.reject)
        self._test = QPushButton("Test connection")
        self._test.setAutoDefault(False)
        self._test.clicked.connect(lambda: self._try(save=False))
        self._save = QPushButton("Save")
        self._save.setToolTip("Tries the connection first, and saves only what works")
        self._save.setDefault(True)
        self._save.clicked.connect(lambda: self._try(save=True))
        own = QHBoxLayout()
        own.addWidget(self._test)
        own.addWidget(self._remove)
        own.addStretch(1)
        box = QGroupBox("Home Assistant (MQTT)")
        box.setEnabled(allowed)
        inside = QVBoxLayout(box)
        inside.setSpacing(12)
        inside.addWidget(about)
        inside.addLayout(form)
        inside.addWidget(login)
        inside.addLayout(own)
        self._save.setEnabled(allowed)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(cancel)
        buttons.addWidget(self._save)
        col = QVBoxLayout(self)
        col.setSpacing(12)
        col.addWidget(box)
        col.addWidget(self._note)
        col.addLayout(buttons)
        self.setMinimumWidth(480)
        self._tried.connect(self._on_tried)

    def _other_port(self, tls):
        if self._port.value() in (ha.PORT, ha.TLS_PORT):
            self._port.setValue(ha.TLS_PORT if tls else ha.PORT)

    def _busy(self, busy):
        for button in (self._test, self._save, self._remove):
            button.setEnabled(not busy)

    def _try(self, save):
        host = self._host.text().strip()
        if not host:
            self._note.setText("Fill in the address of the MQTT broker.")
            return
        same = {"id": self._old.id} if self._old else {}
        config = ha.Config(host, self._port.value(), self._user.text().strip(), self._password.text(), self._tls.isChecked(), **same)
        self._busy(True)
        self._note.setText("Connecting…")

        def work():
            problem = ""
            try:
                ha.test(config)
            except CompanionError as e:
                problem = str(e)
            try:
                self._tried.emit(config, problem, save)
            except RuntimeError:
                pass  # the dialog was closed meanwhile

        threading.Thread(target=work, daemon=True).start()

    def _on_tried(self, config, problem, save):
        self._busy(False)
        if problem:
            self._note.setText(problem)
        elif not save:
            self._note.setText("The connection works. Choose Save to use it.")
        elif self.isVisible():
            self.config = config
            self.accept()

    def _choose_remove(self):
        self.config = None
        self.accept()
