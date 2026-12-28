"""A background program that holds the Bluetooth connection on a Mac.

macOS lets an app use Bluetooth, not a command: a plain `benchbuddy` command is
stopped by the system. So on a Mac commands go through the app, which stays connected for a
minute after the last one: the one in dist/ (see packaging/macos), or BenchBuddy.app itself
when the command is the one inside it.
"""

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from .errors import BY_KIND, CompanionError, DeviceBusy, TransportError
from .transports import share

IDLE = 60  # s without a program using it
BUNDLED = getattr(sys, "frozen", False)  # running from the app that has everything in it
APP = Path(sys.executable).resolve().parents[2] if BUNDLED else Path(__file__).parents[2] / "dist" / "BenchBuddy.app"

# The app's launcher sets it when macOS started the app itself.
NEEDED = sys.platform == "darwin" and "BENCHBUDDY_APP" not in os.environ


def connect(path, device="dm40"):
    """Start the app in the background and return a link through it."""
    if not APP.exists():
        raise TransportError("Bluetooth on a Mac needs the app: run packaging/macos/build_app.sh once.")
    with tempfile.NamedTemporaryFile("r", prefix="benchbuddy-", suffix=".log") as log:
        subprocess.run(
            ["open", "-n", "-g", "--stdout", log.name, "--stderr", log.name, str(APP), "--args", device, "bluetooth-bridge", "--json"],
            check=True,
        )
        end = time.monotonic() + 60
        while time.monotonic() < end:
            time.sleep(0.2)
            try:
                return share.SharedLink(path)
            except DeviceBusy:
                pass
            log.seek(0)
            for line in log.read().splitlines():
                try:
                    answer = json.loads(line)
                except ValueError:
                    continue
                raise BY_KIND.get(answer.get("error"), CompanionError)(answer.get("message", "Bluetooth failed."))
    raise TransportError("The Bluetooth connection did not start. Is macOS asking for permission?")


def serve(meter):
    """Hold `meter` until no program has used it for a while."""
    last = time.monotonic()
    while meter.alive and time.monotonic() - last < IDLE:
        if meter.in_use:
            last = time.monotonic()
        time.sleep(0.5)
