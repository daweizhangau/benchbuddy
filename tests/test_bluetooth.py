import asyncio
import threading
import time
from types import SimpleNamespace

import bleak
import pytest

from benchbuddy.devices import dm40
from benchbuddy.errors import CommandRefused, DeviceNotFound, TransportError
from benchbuddy.transports import ble
from benchbuddy.transports.sim import SimDm40


@pytest.mark.parametrize("data,end", [
    (b"", None), (b"1.5", None), (b"1.5\n", 4), (b"\n", 1), (b"1\n2\n", 2),
    (b"#", None), (b"#1", None), (b"#13a\nb", None), (b"#13a\nb\n", 7), (b"#10\n", 4),
    (b"TD;1,2;#212a\nb\nc\nd\ne\nf\n\n", 24), (b'"a#9b";1\n', 9),
])
def test_reply_end(data, end):
    assert ble.reply_end(bytearray(data)) == end


class FakeClient:
    """A meter whose replies come in notifications of 20 bytes."""

    late = b""  # comes right after connecting, for someone else
    silent = False

    def __init__(self, device, disconnected_callback):
        self.is_connected, self._gone, self._sim, self._line = False, disconnected_callback, SimDm40(), b""
        self.services = SimpleNamespace(get_characteristic=lambda _: SimpleNamespace(max_write_without_response_size=20))
        FakeClient.last = self

    async def connect(self):
        self.is_connected = True

    async def disconnect(self):
        self.is_connected = False
        self._gone(self)

    async def start_notify(self, _, callback):
        self._send = callback
        if self.late:
            callback(None, self.late)

    async def write_gatt_char(self, _, data, response):
        assert len(data) <= 20 and response is False
        self._line += data
        if self._line.endswith(b"\n"):
            line, self._line = self._line[:-1].decode(), b""
            reply = self._sim.query_bytes(line)
            if reply is not None and not self.silent:
                reply += b"\n"
                for i in range(0, len(reply), 20):
                    self._send(None, bytearray(reply[i : i + 20]))


@pytest.fixture
def radio(monkeypatch):
    async def found(*_, **__):
        return SimpleNamespace(name="DM40C")

    monkeypatch.setattr(bleak.BleakScanner, "find_device_by_filter", found)
    monkeypatch.setattr(bleak, "BleakClient", FakeClient)


def test_meter_over_bluetooth(radio, monkeypatch):
    monkeypatch.setattr(FakeClient, "late", b"+9.9E37\n")
    meter = dm40.Dm40(ble.Ble(), bluetooth=True)
    assert meter.info()["connection"] == "bluetooth"
    assert meter.read().status == "ok"
    meter.set_function("res")
    assert meter.read().function == "res"
    assert len(meter.scope.screen().volts) == 400
    assert len(meter.scope.capture().volts) <= 1000
    meter.close()
    assert not FakeClient.last.is_connected
    with pytest.raises(TransportError):
        meter.read()


def test_no_answer_and_lost_connection(radio, monkeypatch):
    link = ble.Ble()
    monkeypatch.setattr(FakeClient, "silent", True)
    with pytest.raises(TransportError, match="in time"):
        link.query("READ?", 0.1)
    FakeClient.last.is_connected = False
    start = time.monotonic()
    with pytest.raises(TransportError, match="Lost"):
        link.query("READ?")
    assert time.monotonic() - start < 1 and not link.alive
    link.close()


def test_not_found(monkeypatch):
    async def nothing(*_, **__):
        return None

    monkeypatch.setattr(bleak.BleakScanner, "find_device_by_filter", nothing)
    with pytest.raises(DeviceNotFound):
        ble.Ble()


def test_usb_only(radio):
    link = ble.Ble()
    for message in ("DBG:VIEW?", "READ?;dbg:key 2", "DIAG?", "LOG:CSV ON"):
        with pytest.raises(CommandRefused):
            link.query(message)
    link.close()
    meter = dm40.open_device(simulate=True, bluetooth=True)
    with pytest.raises(CommandRefused):
        meter.scope.auto()
    with pytest.raises(CommandRefused):
        meter.scope.capture(2000)


def test_no_bluetooth_service(monkeypatch):
    async def none(*_, **__):
        raise FileNotFoundError(2, "No such file or directory")  # what bleak raises on Linux without D-Bus

    monkeypatch.setattr(bleak.BleakScanner, "find_device_by_filter", none)
    with pytest.raises(TransportError, match="BlueZ"):
        ble.Ble()


def test_a_search_can_be_stopped(monkeypatch):
    ended = []

    async def search(*_, **__):
        try:
            await asyncio.sleep(12)
        finally:
            ended.append(True)

    monkeypatch.setattr(bleak.BleakScanner, "find_device_by_filter", search)
    stop = threading.Event()
    threading.Timer(0.2, stop.set).start()
    start = time.monotonic()
    with pytest.raises(TransportError, match="Stopped"):
        ble.Ble(stop)
    assert time.monotonic() - start < 2 and ended  # the radio is not left searching


def test_connecting_with_a_stop_that_never_comes(radio):
    link = ble.Ble(threading.Event())
    assert link.query("*IDN?")
    link.close()
