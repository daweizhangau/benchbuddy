# BenchBuddy on a Mac, from the .dmg

The disk image `BenchBuddy-<version>-arm64.dmg` has the whole app: you need no Python and
not this folder. It is for Macs with an Apple chip and macOS 14.4 or newer. It has been
used with real devices on macOS 27 only; GitHub also tries each release on macOS 26, with
simulated devices.

## Install

1. Open the disk image and drag **BenchBuddy** onto **Applications**.
2. Open BenchBuddy from Applications. macOS says that it could not check the app: it is not
   registered with Apple, which costs a yearly fee. Choose **Done**, not **Move to Bin**.
3. Open **System Settings > Privacy & Security**, scroll down to **Security** and choose
   **Open Anyway**. Confirm with your password. The button is there for about an hour after
   step 2 ([Apple's page](https://support.apple.com/guide/mac-help/mh40617/mac)).
4. Allow Bluetooth when macOS asks, for the hot plate and for the meter without a cable. If
   you use Home Assistant, macOS may ask about the local network as well.

Do this only for a file you got from someone you trust. macOS asks for all of it again after
an update, because each build counts as a new app.

## The command line

The app has the `benchbuddy` command inside. Make a short name for it once:

```bash
sudo mkdir -p /usr/local/bin && sudo ln -sf /Applications/BenchBuddy.app/Contents/MacOS/benchbuddy /usr/local/bin/benchbuddy
```

Then the commands in the [README](../README.md#use) work in a new Terminal window, also the
ones over Bluetooth: they start the app in the background.

The [MCP server](ai-guide.md#set-up-the-mcp-server) is in it too. The whole path of the
command is `/Applications/BenchBuddy.app/Contents/MacOS/benchbuddy`.

## Remove

Drag BenchBuddy to the Bin. If you made them, also delete `/usr/local/bin/benchbuddy` and the
hidden folder `.benchbuddy` in your home folder, which has the Home Assistant settings. What the
window remembers is in `Library/Preferences/com.benchbuddy.BenchBuddy.plist` there.

## Build the disk image

```bash
packaging/macos/dmg/build_dmg.sh
```

It needs a Mac with an Apple chip and conda, and makes `dist/BenchBuddy-<version>-arm64.dmg`.
GitHub runs the same script for each [release](../CONTRIBUTING.md#release).
The script tries the app with simulated devices and stops if your home folder, your user name
or a calibration file is in it. Names of your own to look for can follow the command.

- The versions of all packages are fixed in
  [requirements.txt](../packaging/macos/dmg/requirements.txt). After a change of Qt's version,
  make its notices again with [qt_notices.py](../packaging/macos/dmg/qt_notices.py).
- The app comes with Qt and libusb, which are under the LGPL. So it stays a folder of separate
  library files, never a single file, and brings the licences and libusb's source along. The
  text for users is [licences-readme.txt](../packaging/macos/dmg/licences-readme.txt).
- `build_app.sh`, one folder up, makes the small app for development. It needs this folder
  and its Python, so it is of no use on another Mac.
