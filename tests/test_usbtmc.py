"""USBTMC against a fake USB device that speaks the protocol."""

import errno
import struct
import sys
from types import SimpleNamespace

import pytest
import usb.core

from benchbuddy.devices import dm40
from benchbuddy.errors import DeviceBusy, DeviceNotFound, TransportError
from benchbuddy.transports import share, usbtmc
from benchbuddy.transports.sim import SimDm40


class Interface:
    bInterfaceClass, bInterfaceSubClass, bInterfaceNumber = 0xFE, 3, 2

    def __iter__(self):
        return iter([SimpleNamespace(bEndpointAddress=a, bmAttributes=t) for a, t in ((0x83, 3), (0x02, 2), (0x82, 2))])


class FakeUsb:
    """Answers with `reply`, `piece` bytes at a time."""

    bus, address = 1, 2

    def __init__(self, reply=b"1.5\n", piece=1 << 16, stale=0):
        self.reply, self.piece, self.stale = reply, piece, stale
        self.left, self.messages, self.controls, self.detached, self.released = b"", [], [], [], 0
        self.fail, self.tag = None, 0

    def get_active_configuration(self):
        return self

    def write(self, ep, data, ms):
        assert ep == 0x02
        if self.fail:
            raise self.fail
        kind, self.tag, inverse, size, _ = struct.unpack("<BBBxIB3x", data[:12])
        assert inverse == self.tag ^ 0xFF
        if kind == 1:
            assert len(data) % 4 == 0
            self.messages.append(data[12 : 12 + size].decode())
            self.left = self.reply

    def read(self, ep, size, ms):
        assert ep == 0x82
        if self.stale:
            self.stale -= 1
            return b"left over from someone else"
        part, self.left = self.left[: self.piece], self.left[self.piece :]
        return struct.pack("<BBBxIB3x", 2, self.tag, self.tag ^ 0xFF, len(part), not self.left) + part + b"\0"

    def ctrl_transfer(self, kind, request, value, index, size, ms):
        assert index == 2  # the instrument, not the disk
        self.controls.append(request)
        return [2, 1] if self.controls.count(6) == 1 else [1, 0]

    def clear_halt(self, ep):
        self.controls.append("halt")

    def is_kernel_driver_active(self, n):
        return True

    def detach_kernel_driver(self, n):
        self.detached.append(n)

    def attach_kernel_driver(self, n):
        self.detached.remove(n)


@pytest.fixture(autouse=True)
def usb_library(monkeypatch):
    claimed = []
    monkeypatch.setattr(usbtmc.usb.util, "find_descriptor", lambda cfg, custom_match: Interface() if custom_match(Interface()) else None)
    monkeypatch.setattr(usbtmc.usb.util, "claim_interface", lambda dev, n: claimed.append(n))
    monkeypatch.setattr(usbtmc.usb.util, "release_interface", lambda dev, n: claimed.remove(n))
    monkeypatch.setattr(usbtmc.usb.util, "dispose_resources", lambda dev: None)
    return claimed


@pytest.mark.parametrize("piece,stale", [(1 << 16, 0), (3, 0), (1 << 16, 2)])
def test_query(piece, stale):
    dev = FakeUsb(b"DM40C,1.2\n", piece, stale)
    link = usbtmc.UsbTmc(dev)
    assert link.query("*IDN?") == "DM40C,1.2"
    assert link.query("RATE SLOW") is None and dev.messages == ["*IDN?", "RATE SLOW"]


def test_tags_never_become_zero():
    link = usbtmc.UsbTmc(FakeUsb())
    assert {link._next_tag() for _ in range(300)} == set(range(1, 256))


def test_garbled_reply_clears_only_the_exchange():
    dev = FakeUsb(stale=9)
    link = usbtmc.UsbTmc(dev)
    with pytest.raises(TransportError, match="garbled"):
        link.query("READ?")
    assert dev.controls == [5, 6, 6, "halt"]
    dev.stale = 0
    assert link.query("READ?") == "1.5"


@pytest.mark.parametrize("error,why", [
    (usb.core.USBTimeoutError("slow"), "in time"), (usb.core.USBError("gone", errno=errno.ENODEV), "Lost the USB connection"),
])
def test_usb_errors(error, why):
    dev = FakeUsb()
    link = usbtmc.UsbTmc(dev)
    dev.fail = error
    with pytest.raises(TransportError, match=why):
        link.query("READ?")


def test_close(usb_library):
    link = usbtmc.UsbTmc(FakeUsb())
    assert usb_library == [2]
    link.close()
    link.close()
    assert usb_library == []
    with pytest.raises(TransportError, match="closed"):
        link.query("READ?")


def test_linux_gives_its_driver_back(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    dev = FakeUsb()
    link = usbtmc.UsbTmc(dev)
    assert dev.detached == [2]
    link.close()
    assert dev.detached == []


@pytest.mark.parametrize("platform,code,kind,why", [
    ("linux", errno.EACCES, TransportError, "udev"), ("darwin", errno.EACCES, DeviceBusy, "Another"),
    ("linux", errno.EBUSY, DeviceBusy, "Another"), ("darwin", errno.EIO, TransportError, "USB error"),
])
def test_cannot_claim(monkeypatch, platform, code, kind, why):
    def claim(dev, n):
        raise usb.core.USBError("no", errno=code)

    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(usbtmc.usb.util, "claim_interface", claim)
    monkeypatch.setattr(usbtmc.usb.util, "release_interface", lambda dev, n: None)
    with pytest.raises(kind, match=why):
        usbtmc.UsbTmc(FakeUsb())


def test_no_instrument_interface(monkeypatch):
    monkeypatch.setattr(usbtmc.usb.util, "find_descriptor", lambda *a, **k: None)
    with pytest.raises(DeviceNotFound):
        usbtmc.UsbTmc(FakeUsb())


# Opening the meter


def test_no_meter(monkeypatch):
    monkeypatch.setattr(usbtmc, "find", lambda *a: [])
    assert dm40.list_connected() == []
    with pytest.raises(DeviceNotFound):
        dm40.open_device()


def test_two_programs_share_a_meter(monkeypatch):
    if not share.SUPPORTED:
        pytest.skip("no sockets here")
    monkeypatch.setattr(usbtmc, "find", lambda *a: [FakeUsb()])
    assert dm40.list_connected()[0]["usb"] == "1-2"
    monkeypatch.setattr(usbtmc, "UsbTmc", lambda dev: SimDm40(0))
    first = dm40.open_device(serve=True)

    def busy(dev):
        raise DeviceBusy("Another program is using the meter.")

    monkeypatch.setattr(usbtmc, "UsbTmc", busy)
    second = dm40.open_device()
    assert second.shared and not first.shared and second.read().status == "ok" and first.in_use
    second.close()
    first.close()
    monkeypatch.setattr(share, "SUPPORTED", False)
    with pytest.raises(DeviceBusy):
        dm40.open_device()
