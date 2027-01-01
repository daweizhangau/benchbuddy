#!/bin/sh
# Builds "dist/BenchBuddy.app", a small launcher for the Python that BenchBuddy is
# installed in: the one given as the first argument, or else this folder's .venv.
# Rebuild it only when the folder or that Python moves or changes: a rebuilt app
# has to ask for Bluetooth permission again.
set -eu
root=$(cd "$(dirname "$0")/../.." && pwd)
python=${1:-$root/.venv/bin/python}
"$python" -c 'import benchbuddy.gui' || { echo "Install BenchBuddy with its window first, or give the Python it is in. See the README." >&2; exit 1; }
python=$("$python" -c 'import sys; print(sys.executable)')
base=$("$python" -c 'import sys; print(sys.base_prefix)')
config=$("$python" -c 'import sys, sysconfig; print(f"{sys.base_prefix}/bin/python{sysconfig.get_python_version()}-config")')
app="$root/dist/BenchBuddy.app"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources"
cp "$root/packaging/macos/benchbuddy.icns" "$app/Contents/Resources/"
cat > "$app/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleIdentifier</key><string>local.benchbuddy</string>
<key>CFBundleName</key><string>BenchBuddy</string>
<key>CFBundleExecutable</key><string>benchbuddy</string>
<key>CFBundleIconFile</key><string>benchbuddy</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleShortVersionString</key><string>0.2.0</string>
<key>LSMinimumSystemVersion</key><string>12.0</string>
<key>LSUIElement</key><true/>
<key>NSHighResolutionCapable</key><true/>
<key>NSBluetoothAlwaysUsageDescription</key><string>BenchBuddy connects to your DM40 multimeter and HP15 hot plate over Bluetooth.</string>
<key>NSLocalNetworkUsageDescription</key><string>BenchBuddy tells Home Assistant about your hot plate, if you set that up.</string>
</dict></plist>
PLIST
# shellcheck disable=SC2046
cc -O2 -DPYTHON="\"$python\"" -o "$app/Contents/MacOS/benchbuddy" "$root/packaging/macos/launcher.c" $("$config" --embed --cflags --ldflags) -L"$base/lib" -Wl,-rpath,"$base/lib"
codesign --force --sign - "$app"
echo "Built $app"
