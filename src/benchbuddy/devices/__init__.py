"""Supported instruments.

Each device module offers `NAME`, `TITLE`, `list_connected()` and `open_device()`.
Add a module here to support another instrument.
"""

from . import dl16, dm40, hp15

DEVICES = {dm40.NAME: dm40, dl16.NAME: dl16, hp15.NAME: hp15}
