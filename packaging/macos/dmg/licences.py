"""Collects the licence of everything PyInstaller put into the app, and stops when one is missing."""

import importlib.metadata as md
import json
import sys
from pathlib import Path

here = Path(__file__).parent
root = here.parents[2]
prefix = Path(sys.prefix)

# These packages come without the text of their licence.
SAME_AS = {"pyobjc-core": "pyobjc-framework-Cocoa", "pyobjc-framework-libdispatch": "pyobjc-framework-Cocoa"}
QT = {"PySide6_Essentials", "shiboken6"}


def _texts(name):
    files = md.files(SAME_AS.get(name, name)) or []
    return [f.locate() for f in files if ".dist-info" in str(f) and any(w in f.name.upper() for w in ("LICEN", "COPYING", "NOTICE", "AUTHORS"))]


def _library_packages(sources):
    """The conda packages that these files belong to, each with the folder of its licences."""
    found = {}
    for file in (prefix / "conda-meta").glob("*.json"):
        package = json.loads(file.read_text())
        if {str((prefix / f).resolve()) for f in package["files"]} & sources:
            found[package["name"]] = (package, Path(package["extracted_package_dir"]) / "info/licenses")
    return found


def collect(pure, binaries, datas, out):
    """Fills the folder `out` and returns it as PyInstaller's datas."""
    out.mkdir(parents=True, exist_ok=True)
    for old in out.iterdir():
        old.unlink()
    sources = {str(Path(src).resolve()) for _, src, _ in [*pure, *binaries, *datas] if src and src != "-"}
    owner = {str(Path(f.locate()).resolve()): d.name for d in md.distributions() for f in d.files or []}
    names = sorted({owner[s] for s in sources if s in owner} - {"benchbuddy", "pyinstaller", "pyinstaller-hooks-contrib"}, key=str.lower)
    lines, missing = [], []

    def add(name, version, licence, files):
        if not files:
            missing.append(name)
        lines.append(f"{name} {version}: {licence}")
        text = "\n\n".join(f.read_text(encoding="utf-8", errors="replace").strip() for f in files)
        (out / f"{name}.txt").write_text(f"{name} {version}\n\n{text}\n", encoding="utf-8")

    for name in names:
        meta = md.metadata(name)
        licence = meta["License-Expression"] or (meta["License"] or "see its text").splitlines()[0]
        if name in QT:
            lines.append(f"{name} {meta['Version']}: LGPL-3.0-only (see LGPL-3.0-only.txt)")
        else:
            add(name, meta["Version"], licence, _texts(name))
    for name, (package, folder) in sorted(_library_packages(sources).items()):
        if name == "readline" or package["license"].startswith("GPL"):
            sys.exit(f"{name} is under the GPL and must not be in the app.")
        add(f"library {name}", package["version"], package["license"], sorted(f for f in folder.rglob("*") if f.is_file()))
    if missing:
        sys.exit("No licence text found for: " + ", ".join(missing))

    qt = md.version("PySide6_Essentials")
    libusb = ".".join(md.version("libusb-package").split(".")[:3])
    notices = (here / "qt-third-party.txt").read_text(encoding="utf-8")
    if not notices.startswith(f"Qt {qt}:"):
        sys.exit(f"qt-third-party.txt is not that of Qt {qt}. Make it again with qt_notices.py.")
    (out / "qt-third-party.txt").write_text(notices, encoding="utf-8")
    for file in [*(here / "texts").iterdir(), root / "LICENSE", root / "THIRD_PARTY_NOTICES.md"]:
        (out / file.name).write_bytes(file.read_bytes())
    # PyInstaller's start program is GPL with an exception that lets any app use it.
    (out / "PyInstaller.txt").write_text("\n\n".join(f.read_text(encoding="utf-8") for f in _texts("pyinstaller")), encoding="utf-8")
    (out / "READ ME.txt").write_text((here / "licences-readme.txt").read_text(encoding="utf-8").format(
        qt=qt, short=qt.rpartition(".")[0], libusb=libusb, libusb1=md.version("libusb1"), packages="\n".join(lines)), encoding="utf-8")
    return [(f"Licenses/{f.name}", str(f), "DATA") for f in sorted(out.iterdir())]
