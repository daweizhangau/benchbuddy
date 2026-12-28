"""Makes qt-third-party.txt, the notices of the code inside Qt. Run it again for another version of Qt.

    python qt_notices.py qtbase-everywhere-src-6.x.y qtsvg-everywhere-src-6.x.y qtimageformats-everywhere-src-6.x.y > qt-third-party.txt

The folders are Qt's sources, from https://download.qt.io/official_releases/qt/.
"""

import json
import re
import sys
from pathlib import Path

MODULES = {"qtcore", "qtgui", "qtdbus", "qtsvg", "qtimageformats"}  # Widgets has none of its own

folders = [Path(p) for p in sys.argv[1:]]
version = re.search(r"-(\d+\.\d+\.\d+)$", folders[0].name)[1]
print(f"Qt {version}: notices of the third-party code in the parts of Qt that BenchBuddy comes with.")
print("Taken from Qt's own sources. Some of it is only used on other systems than macOS.")
for folder in folders:
    for path in sorted(folder.glob("src/**/qt_attribution.json")):
        found = json.loads(path.read_text(encoding="utf-8"), strict=False)
        for item in found if isinstance(found, list) else [found]:
            if item.get("QDocModule") not in MODULES or item.get("QtParts", ["libs"]) == ["tools"]:
                continue
            texts = item.get("LicenseFiles") or [f for f in [item.get("LicenseFile")] if f]
            files = [path.parent / t for t in texts]
            if not files:
                ids = set(re.split(r" (?:AND|OR|WITH) ", item["LicenseId"]))
                files = [folder / "LICENSES" / f"{i}.txt" for i in sorted(ids)]
            owner = item.get("Copyright", "")
            print("\n" + "=" * 78, item["Name"], item.get("Homepage", ""), f"Licence: {item['LicenseId']}",
                  "\n".join(owner) if isinstance(owner, list) else owner, "", sep="\n")
            for f in files:
                print(f.read_text(encoding="utf-8", errors="replace").strip(), "\n")
