# PyInstaller's recipe for the app with everything in it. build_dmg.sh runs it.
import sys
import tomllib
from pathlib import Path

import libusb_package
from PyInstaller.utils.hooks import collect_data_files

sys.path.insert(0, SPECPATH)
import licences

root = Path(SPECPATH).parents[2]
version = tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]

a = Analysis(
    ["start.py"],
    pathex=[str(root / "src")],
    datas=collect_data_files("benchbuddy", excludes=["**/README.md", "**/LICENSE"]),  # both are in Licenses
    binaries=[(str(libusb_package.get_library_path()), "libusb_package")],  # where that package looks
    hiddenimports=["AppKit", "benchbuddy.mcp_server"],
    # Libraries under the LGPL stay separate files that a user can replace, so libusb1 comes as its source.
    module_collection_mode={"usb1": "py"},
    # readline is under the GPL, which this app is not. The others are not used.
    excludes=["readline", "curses", "_curses", "tkinter", "sqlite3", "PySide6.QtNetwork", "PySide6.QtTest",
              "pyqtgraph.opengl", "pyqtgraph.examples", "IPython", "matplotlib", "pip", "setuptools"],
)
# The window is in English, and its plots use none of pyqtgraph's colour maps.
a.datas = [d for d in a.datas if "/translations/" not in d[0] and not d[0].startswith("pyqtgraph/colors/")]
# A second copy, from that package's own hook, and a plugin for touch screens with the network library only it needs.
a.binaries = [b for b in a.binaries if b[0] != "libusb-1.0.dylib" and "qtuiotouch" not in b[0] and "QtNetwork" not in b[0]]
a.datas = [d for d in a.datas if "QtNetwork" not in d[0]]
a.datas += licences.collect(a.pure, a.binaries, a.datas, Path(workpath) / "Licenses")

exe = EXE(PYZ(a.pure), a.scripts, exclude_binaries=True, name="benchbuddy", console=False, target_arch="arm64")
BUNDLE(
    COLLECT(exe, a.binaries, a.datas, name="benchbuddy"),
    name="BenchBuddy.app",
    icon=str(root / "packaging/macos/benchbuddy.icns"),
    bundle_identifier="local.benchbuddy.app",  # not that of build_app.sh, whose Bluetooth permission is its own
    version=version,
    info_plist={
        "CFBundleVersion": version,
        "LSMinimumSystemVersion": "14.4",  # that of Qt
        "LSUIElement": True,  # the window makes its own Dock icon, and the Bluetooth bridge has none
        "NSHighResolutionCapable": True,
        "NSHumanReadableCopyright": "MIT licence. Uses Qt under the LGPL. See Contents/Resources/Licenses.",
        "NSBluetoothAlwaysUsageDescription": "BenchBuddy connects to your DM40 multimeter and HP15 hot plate over Bluetooth.",
        "NSLocalNetworkUsageDescription": "BenchBuddy tells Home Assistant about your hot plate, if you set that up.",
    },
)
