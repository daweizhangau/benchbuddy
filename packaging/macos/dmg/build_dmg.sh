#!/bin/sh
# Builds dist/BenchBuddy-<version>-arm64.dmg: the app with its own Python and libraries, for
# other Macs with an Apple chip. It needs conda, and an internet connection the first time.
#
#     packaging/macos/dmg/build_dmg.sh [word that must not be in the app ...]
#
# It makes its own conda environment. That is not in the home folder, because conda writes
# the path into the libraries that end up in the app. BENCHBUDDY_BUILD_ENV chooses another.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../../.." && pwd)
env=${BENCHBUDDY_BUILD_ENV:-/Users/Shared/benchbuddy-build/env}
python="$env/bin/python"
libusb=libusb-1.0.30.tar.bz2
libusb_sum=fea36f34f9156400209595e300840767ab1a385ede1dc7ee893015aea9c6dbaf

[ "$(uname -sm)" = "Darwin arm64" ] || { echo "This needs a Mac with an Apple chip." >&2; exit 1; }
if [ ! -x "$python" ]; then
    conda create -y -q -p "$env" --override-channels -c conda-forge python=3.13.18 pip
fi
"$python" -m pip install -q --disable-pip-version-check -r "$here/requirements.txt"
"$python" -m pip install -q --disable-pip-version-check --no-deps --force-reinstall "$root" # the recipe takes its icons from there

cd "$root"
work=build/dmg.noindex # Spotlight skips folders with this ending, so it does not list the copies of the app in it
rm -rf "$work"
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/disk" dist
"$python" -m PyInstaller --noconfirm --clean --log-level ERROR --distpath "$work/out" --workpath "$work/work" "$here/benchbuddy.spec"
app="$work/out/BenchBuddy.app"

"$python" "$here/check_app.py" "$app" "$@" &
check=$!
"$here/smoke_test.sh" "$app" &
smoke=$!
codesign --verify --deep --strict "$app"
wait "$check"
wait "$smoke"

# The LGPL wants the source of libusb to come from where the app comes from.
[ -f "build/$libusb" ] || curl -fsSL -o "build/$libusb" "https://github.com/libusb/libusb/releases/download/v1.0.30/$libusb"
echo "$libusb_sum  build/$libusb" | shasum -a 256 -c - >/dev/null || { echo "build/$libusb is not the expected file." >&2; exit 1; }

version=$(/usr/libexec/PlistBuddy -c 'Print CFBundleShortVersionString' "$app/Contents/Info.plist")
disk="$work/disk"
ditto "$app" "$disk/BenchBuddy.app"
ln -s /Applications "$disk/Applications"
sed "s/{version}/$version/" "$here/read-me-first.txt" > "$disk/Read me first.txt"
cp "build/$libusb" "$disk/"
dmg="dist/BenchBuddy-$version-arm64.dmg"
rm -f "$dmg"
image() { hdiutil create -quiet -ov -volname BenchBuddy -srcfolder "$disk" -fs HFS+ -format UDZO "$dmg"; }
image || { sleep 10; image; } # it can fail once with "Resource busy"
hdiutil verify -quiet "$dmg"
shasum -a 256 "$dmg"
