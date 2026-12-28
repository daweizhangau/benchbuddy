BenchBuddy itself is under the MIT licence (LICENSE). This app also contains the
work of others. Their licences are in this folder.

LIBRARIES UNDER THE LGPL

BenchBuddy uses these libraries, and they are covered by the LGPL:

- Qt {qt} and Qt for Python (PySide6, Shiboken) {qt}, LGPL version 3.
  Copyright (C) The Qt Company Ltd. and other contributors.
  Not changed. Texts: LGPL-3.0-only.txt, GPL-3.0-only.txt.
  Source: https://download.qt.io/official_releases/qt/{short}/{qt}/submodules/
  (qtbase, qtsvg, qtimageformats) and
  https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-{qt}-src/
  The code of others inside Qt: qt-third-party.txt.
- libusb {libusb}, LGPL version 2.1 or later. Not changed. Text: LGPL-2.1.txt.
  Its source is on the disk image that BenchBuddy came on, as libusb-{libusb}.tar.bz2.
- python-libusb1 {libusb1}, LGPL version 2.1 or later. Not changed. Text: LGPL-2.1.txt.
  Its source is in the app itself: Contents/Resources/usb1.

You may change these libraries and use your own version with BenchBuddy, and take the
app apart to find mistakes in such a change. They are separate files in
Contents/Frameworks (PySide6, shiboken6, libusb-1.0.dylib) and Contents/Resources/usb1.
Replace the file, then sign the app again on your Mac:

    codesign --force --deep --sign - /Applications/BenchBuddy.app

EVERYTHING IN THE APP

{packages}
PyInstaller's start program: GPL-2.0 with an exception for apps made with it (PyInstaller.txt)
