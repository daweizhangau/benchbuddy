"""Bluetooth Low Energy link to an instrument. Needs no pairing.

`Ble` is for a DM40; a subclass says what differs for another instrument.

The meter's Bluetooth module passes bytes on to the same SCPI parser as USB:
one line per message, replies end with a newline. There is no flow control, so
a query is only sent after the reply to the one before.
"""

import asyncio
import re
import threading

from ..errors import CommandRefused, DeviceNotFound, TransportError
from . import Transport, wants_reply
from .fairlock import FairLock

NOT_FOUND = (
    "No DM40 found over Bluetooth. Switch it on, check Settings > Other > Bluetooth on the meter, "
    "and close the phone app: the meter takes one connection at a time."
)
NOT_ALLOWED = (
    "Bluetooth is off, or this app may not use it. On a Mac, look in System Settings > "
    "Privacy & Security > Bluetooth."
)
NO_BLUETOOTH = "This computer has no Bluetooth service running. On Linux that is BlueZ (the bluetooth service), over D-Bus."


def uuid(short):
    return f"0000{short}-0000-1000-8000-00805f9b34fb"


_QUIET = 0.3  # s without a byte: whatever was still coming has come
# The meter drops these without an answer: anyone near can use its radio link.
_USB_ONLY = re.compile(r"DBG|DIAG|MMEM\w*:DEL|LOG:CSV", re.I)
_BLOCK = re.compile(rb'"[^"\n]*"?|#(\d)|\n')


def reply_end(data):
    """Where the first complete reply ends (after its newline), or None.

    A newline inside a binary block (#<n><length><data>) does not end it.
    """
    at = 0
    while m := _BLOCK.search(data, at):
        at = m.end()
        if m[0] == b"\n":
            return at
        if m[1]:
            digits = int(m[1])
            size = data[at : at + digits]
            if len(size) < digits:
                return None
            if size.isdigit():
                at += digits + int(size)
                if at > len(data):
                    return None
    return None


def _is_dm40(device, adv):
    return (adv.local_name or device.name or "").upper().startswith("DM40")


class Ble(Transport):
    who = "the meter"
    write, notify = uuid("fff3"), uuid("fff2")
    not_found = NOT_FOUND
    match = staticmethod(_is_dm40)

    def check(self, message):
        if _USB_ONLY.search(message):
            raise CommandRefused("The meter accepts that only over USB.")

    def encode(self, message):
        return message.encode("ascii") + b"\n"

    def wants_reply(self, message):
        return wants_reply(message)

    def find_reply(self, data, message):
        """(the reply, where it ends in data), or None while it is not all there."""
        end = reply_end(data)
        return end and (bytes(data[: end - 1]), end)

    def __init__(self, stop=None):
        """`stop`, an Event, ends the search for the instrument, which can take long."""
        self._lock = FairLock()
        self._data = bytearray()
        self._closed = False
        self._dirty = True  # a reply to an earlier program may still arrive
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._thread.start()
        self._client = None
        try:
            self._run(self._connect_until(stop) if stop else self._connect(), 45)
        except BaseException:
            self.close()
            raise

    def _run(self, job, timeout):
        from bleak.exc import BleakBluetoothNotAvailableError, BleakError

        future = asyncio.run_coroutine_threadsafe(job, self._loop)
        try:
            return future.result(timeout)
        except BleakBluetoothNotAvailableError as e:
            raise TransportError(NOT_ALLOWED) from e
        except FileNotFoundError as e:  # Linux without D-Bus
            raise TransportError(NO_BLUETOOTH) from e
        except (BleakError, TimeoutError, OSError) as e:
            future.cancel()
            raise TransportError(f"Lost the Bluetooth connection to {self.who} ({e or type(e).__name__}).") from e

    async def _connect_until(self, stop):
        job = asyncio.ensure_future(self._connect())
        while not job.done():
            await asyncio.wait({job}, timeout=0.05)
            if stop.is_set():
                job.cancel()
                await asyncio.wait({job}, timeout=1)  # it switches the search off
                raise TransportError("Stopped.")
        await job

    async def _connect(self):
        from bleak import BleakClient, BleakScanner

        self._changed = asyncio.Event()
        device = await BleakScanner.find_device_by_filter(self.match, timeout=12)
        if device is None:
            raise DeviceNotFound(self.not_found)
        self._client = BleakClient(device, disconnected_callback=lambda _: self._changed.set())
        await self._client.connect()
        await self._client.start_notify(self.notify, self._receive)

    def _receive(self, _, data):
        self._data += data
        self._changed.set()

    async def _wait(self, seconds):
        """True when something arrived in time."""
        self._changed.clear()
        try:
            await asyncio.wait_for(self._changed.wait(), seconds)
        except TimeoutError:
            return False
        if not self._client.is_connected:
            raise TransportError(f"Lost the Bluetooth connection to {self.who}.")
        return True

    async def _exchange(self, message, timeout):
        line = self.encode(message)
        if self._dirty:
            while await self._wait(_QUIET):
                pass
        self._dirty = True  # until this exchange is complete
        self._data.clear()
        char = self._client.services.get_characteristic(self.write)
        size = min(char.max_write_without_response_size, 180)
        for i in range(0, len(line), size):
            await self._client.write_gatt_char(char, line[i : i + size], response=False)
        if not self.wants_reply(message):
            self._dirty = False
            return None
        end = self._loop.time() + timeout
        while (found := self.find_reply(self._data, message)) is None:
            left = end - self._loop.time()
            if left <= 0 or not await self._wait(left):
                raise TransportError(f"{self.who.capitalize()} did not answer in time over Bluetooth.")
        reply, end_at = found
        self._dirty = len(self._data) > end_at
        return reply

    def query_bytes(self, message, timeout=8.0):
        self.check(message)
        with self._lock:
            if self._closed:
                raise TransportError("The connection is closed.")
            if not self._client.is_connected:
                raise TransportError(f"Lost the Bluetooth connection to {self.who}.")
            return self._run(self._exchange(message, timeout), timeout + 5)

    @property
    def alive(self):
        return self._client is not None and self._client.is_connected

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            if self._client is not None:
                try:
                    self._run(self._client.disconnect(), 5)
                except TransportError:
                    pass
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join(2)
