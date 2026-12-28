"""What the bundled app runs: the window, or the command given to it."""

import os
import sys

if os.getppid() == 1:  # started by macOS, not from a shell, which would be the one asked for Bluetooth
    os.environ["BENCHBUDDY_APP"] = "1"
if len(sys.argv) == 1:
    sys.argv.append("gui")

from benchbuddy.cli import main  # noqa: E402  (bridge.py reads the variable set above)

sys.exit(main())
