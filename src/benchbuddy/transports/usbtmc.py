"""USBTMC (USB Test & Measurement Class) over libusb.

Claims only the instrument interface. A meter that also shows up as a USB disk
keeps its disk: this module never sets the configuration, resets the device or
touches another interface.
"""

import errno
import random
import struct
import sys

import usb.core
import usb.util

from ..errors import DeviceBusy, DeviceNotFound, TransportError
from . import Transport, wants_reply
from .fairlock import FairLock

_MSG_OUT, _REQUEST_IN = 1, 2
_CHUNK = 1 << 16
_INITIATE_CLEAR, _CHECK_CLEAR = 5, 6
_PENDING = 2


def _backend():
    import libusb_package

    return libusb_package.get_libusb1_backend()


def find(vid, pid):
    """All connected devices with these IDs."""
    return list(usb.core.find(find_all=True, idVendor=vid, idProduct=pid, backend=_backend()) or [])


class UsbTmc(Transport):
    def __init__(self, dev):
        self._dev = dev
        self._lock = FairLock()
        self._tag = random.randrange(255)  # so a leftover reply is unlikely to have our tag
        self._detached = False
        self._closed = False
        try:
            cfg = dev.get_active_configuration()
        except usb.core.USBError as e:
            raise TransportError(f"USB error: {e}") from e
        intf = usb.util.find_descriptor(
            cfg, custom_match=lambda i: i.bInterfaceClass == 0xFE and i.bInterfaceSubClass == 3
        )
        if intf is None:
            raise DeviceNotFound("The device has no USB instrument interface.")
        self._intf = intf.bInterfaceNumber
        for ep in intf:
            if usb.util.endpoint_type(ep.bmAttributes) != usb.util.ENDPOINT_TYPE_BULK:
                continue
            if usb.util.endpoint_direction(ep.bEndpointAddress) == usb.util.ENDPOINT_IN:
                self._ep_in = ep.bEndpointAddress
            else:
                self._ep_out = ep.bEndpointAddress
        self._claim()

    def _claim(self):
        try:
            # Linux binds its own usbtmc driver. Elsewhere detaching would take
            # the whole device, disk included, so it is never tried.
            if sys.platform.startswith("linux") and self._dev.is_kernel_driver_active(self._intf):
                self._dev.detach_kernel_driver(self._intf)
                self._detached = True
            usb.util.claim_interface(self._dev, self._intf)
        except usb.core.USBError as e:
            self._release()
            if e.errno == errno.EACCES and sys.platform.startswith("linux"):
                raise TransportError("No permission to open the meter. See 'Linux' in the README for the udev rule.") from e
            if e.errno in (errno.EBUSY, errno.EACCES):
                raise DeviceBusy("Another program is using the meter.") from e
            raise TransportError(f"USB error: {e}") from e

    def _next_tag(self):
        self._tag = self._tag % 255 + 1
        return self._tag

    def query_bytes(self, message, timeout=8.0):
        data = message.encode("ascii")
        ms = int(timeout * 1000)
        with self._lock:
            if self._closed:
                raise TransportError("The connection is closed.")
            try:
                tag = self._next_tag()
                out = struct.pack("<BBBxIB3x", _MSG_OUT, tag, tag ^ 0xFF, len(data), 1) + data
                self._dev.write(self._ep_out, out + bytes(-len(out) % 4), ms)
                return self._read(ms).removesuffix(b"\n") if wants_reply(message) else None
            except usb.core.USBTimeoutError as e:
                self._clear()
                raise TransportError("The meter did not answer in time.") from e
            except usb.core.USBError as e:
                raise TransportError(f"Lost the USB connection to the meter ({e.strerror or e}).") from e

    def _read(self, ms):
        reply = b""
        while True:
            tag = self._next_tag()
            self._dev.write(self._ep_out, struct.pack("<BBBxIB3x", _REQUEST_IN, tag, tag ^ 0xFF, _CHUNK, 0), ms)
            # A program killed while it was reading leaves a packet of its reply
            # in the meter's USB buffer: skip what does not carry our tag.
            for _ in range(4):
                raw = bytes(self._dev.read(self._ep_in, _CHUNK + 512, ms))
                if len(raw) >= 12 and raw[0] == _REQUEST_IN and raw[1] == tag and raw[2] == tag ^ 0xFF:
                    break
            else:
                self._clear()
                raise TransportError("Got a garbled reply from the meter.")
            size = struct.unpack_from("<I", raw, 4)[0]
            reply += raw[12 : 12 + size]
            if raw[8] & 1:
                return reply

    def _clear(self):
        """USBTMC device clear: forget a half-finished exchange (no settings change)."""
        try:
            self._dev.ctrl_transfer(0xA1, _INITIATE_CLEAR, 0, self._intf, 1, 1000)
            for _ in range(20):
                status = self._dev.ctrl_transfer(0xA1, _CHECK_CLEAR, 0, self._intf, 2, 1000)
                if status[0] != _PENDING:
                    break
                if status[1] & 1:
                    self._dev.read(self._ep_in, 512, 200)
            self._dev.clear_halt(self._ep_out)
        except usb.core.USBError:
            pass

    def _release(self):
        try:
            usb.util.release_interface(self._dev, self._intf)
        except usb.core.USBError:
            pass
        if self._detached:
            try:
                self._dev.attach_kernel_driver(self._intf)
            except usb.core.USBError:
                pass
            self._detached = False
        usb.util.dispose_resources(self._dev)

    def close(self):
        with self._lock:
            if not self._closed:
                self._closed = True
                self._release()
