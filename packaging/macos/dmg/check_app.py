"""Stops the build when the app contains something private, or a library that must not be in it.

    python check_app.py BenchBuddy.app [another word to look for ...]

It also looks into the compressed Python modules inside the program. Prints nothing it finds
but the name and the place. On GitHub the home folder is nobody's, and libraries that were
built there have its name in them, so only the words given are looked for.
"""

import os
import re
import sys
import zlib
from pathlib import Path

from PyInstaller.archive.readers import CArchiveReader

app = Path(sys.argv[1])
home = Path.home()
own = [] if os.environ.get("GITHUB_ACTIONS") else [str(home), f"/Users/{home.name}/", home.name]
words = [*own, *sys.argv[2:]]
private = re.compile("|".join(re.escape(w) for w in words).encode() or rb"(?!)", re.I)  # without words: never found
FILES = re.compile(r"(^|/)(backups?|tmp)/|\.env$|CALIB|BOOTDATA|homeassistant\.json$|\.img$|\.csv$", re.I)
GPL = re.compile(r"(^|/)(lib)?readline|libgdbm|QtCharts|QtDataVis|VirtualKeyboard", re.I)

problems = []


def search(place, data):
    for word in sorted({m[0].decode() for m in private.finditer(data)}):
        problems.append(f"{place}: contains {word!r}")


def compressed(path):
    """The Python modules, unpacked, and whatever else is attached to the program."""
    program = CArchiveReader(str(path))
    for name, entry in program.toc.items():
        if entry[-1] == "z":
            modules = program.open_embedded_archive(name)
            with open(path, "rb") as f:
                for module, (_, at, length) in modules.toc.items():
                    f.seek(modules._start_offset + at)
                    raw = f.read(length)
                    yield module, zlib.decompress(raw) if raw else b""
        else:
            yield name, program.extract(name)


count = 0
for path in sorted(app.rglob("*")):
    name = str(path.relative_to(app))
    if path.is_symlink():
        search(name, os.readlink(path).encode())
        if not path.resolve().is_relative_to(app.resolve()):
            problems.append(f"{name}: links out of the app")
        continue
    if FILES.search(name) or GPL.search(name):
        problems.append(f"{name}: must not be in the app")
    if path.is_file():
        count += 1
        data = path.read_bytes()
        if name == "Contents/Resources/Licenses/LICENSE":  # the author's name is meant to be there
            data = b"\n".join(line for line in data.splitlines() if not line.startswith(b"Copyright"))
        search(name, data)
modules = 0
for name, data in compressed(app / "Contents/MacOS/benchbuddy"):
    modules += 1
    search(f"module {name}", data)
    if GPL.search(name):
        problems.append(f"module {name}: must not be in the app")
if problems:
    sys.exit("Not fit to give away:\n" + "\n".join(problems))
if modules < 500:
    sys.exit(f"Only {modules} modules were looked at, so this check did not work.")
print(f"Nothing private in {count} files and {modules} Python modules.")
