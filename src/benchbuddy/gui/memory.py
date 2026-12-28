"""What the window remembers until the next start.

Only choices made on this computer. What a device is set to is read from the device,
so opening the window never changes one.
"""

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QComboBox, QDoubleSpinBox, QLineEdit


def settings():
    return QSettings("BenchBuddy", "BenchBuddy")


class Memory:
    """The simulated window has its own, so that trying it changes nothing in the real one."""

    def __init__(self, simulate):
        self._settings, self._group = settings(), "simulated/" if simulate else ""

    def get(self, name, default=None):
        return self._settings.value(self._group + name, default)

    def set(self, name, value):
        self._settings.setValue(self._group + name, value)

    def flag(self, name):
        return str(self.get(name)).lower() == "true"  # some systems store it as text

    def number(self, name, low, high):
        """A whole number, or None if there is none that fits."""
        try:
            n = int(self.get(name))
        except (TypeError, ValueError):
            return None
        return n if low <= n <= high else None

    def keep(self, group, fields):
        """Store what these {name: field} show."""
        for name, field in fields.items():
            if isinstance(field, QComboBox):
                value = field.currentText()
            elif isinstance(field, QDoubleSpinBox):
                value = field.value()
            else:
                value = field.text()
            self.set(f"{group}/{name}", value)

    def restore(self, group, fields):
        """Show it again, in the order of `fields`. What no longer fits is left as it is."""
        for name, field in fields.items():
            value = self.get(f"{group}/{name}")
            if value is None:
                continue
            if isinstance(field, QComboBox):
                if (i := field.findText(str(value))) >= 0:
                    field.setCurrentIndex(i)
            elif isinstance(field, QDoubleSpinBox):
                try:
                    field.setValue(float(value))
                except (TypeError, ValueError):
                    pass
            elif isinstance(field, QLineEdit):
                field.setText(str(value))
