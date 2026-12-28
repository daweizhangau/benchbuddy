"""Files on the meter: its screenshots, recordings and scope captures. It can copy and delete them, not write any.

The meter keeps a recording in a compact form (LOG001.DLG) and hands it out as
CSV when asked for LOG001.CSV. Only these files can be named: the rest of its
disk, such as the calibration backup, is left alone.
"""

import re
import struct
import time
import zlib
from dataclasses import dataclass
from pathlib import Path

from ..errors import CommandRefused, CompanionError, InstrumentError
from .dm40_scope import block

DELETE_NEEDS_USB = "Deleting needs the USB cable: over Bluetooth the meter refuses it."
KINDS = {"SHOTS": "Screenshot", "LOGS": "Recording", "SCOPE": "Scope capture"}
_NAME = re.compile(r"(?:(SHOTS|LOGS|SCOPE)/)?(?:(S\d+)\.BMP|((?:LOG|FAST)\d+|SCOP\d+)\.(DLG|CSV))")
_ENTRY = re.compile(r'"([^",]+),BIN,(\d+)"')
_PIECE, _BLUETOOTH_PIECE = 6000, 1000  # bytes; a longer reply loses data over Bluetooth
_BLUETOOTH_LIST = 1100
_BMP_HEAD = 66  # bytes before the rows in the meter's screenshots
_MOST = 200 << 20  # a CSV can be much larger than the meter's 16 MB disk


@dataclass(frozen=True)
class File:
    name: str  # with its folder, such as LOGS/LOG001.CSV
    size: int  # on the meter; a CSV made from it is larger
    kind: str

    @property
    def picture(self):
        return self.name.endswith(".BMP")

    def as_dict(self):
        return {"name": self.name, "kind": self.kind, "size_on_meter": self.size}


def _check(name):
    name = name.strip().upper()
    if not _NAME.fullmatch(name):
        raise CompanionError(f"{name!r} is not a file such as LOGS/LOG001.CSV, SCOPE/SCOP000.CSV or SHOTS/S000.BMP.")
    return name


def suggested(name):
    """A file name for this computer: a picture as .png, the rest as the meter calls it."""
    return "dm40-" + name.rpartition("/")[2].lower().replace(".bmp", ".png")


def png(bmp):
    """A screenshot of the meter as PNG, which everything can open."""
    try:
        magic, start, width, height, bits = struct.unpack_from("<2s8xI4xiixxH", bmp)
        stride = (width * 2 + 3) // 4 * 4
        if magic != b"BM" or bits != 16 or not 0 < width < 5000 or not 0 < height < 5000 or len(bmp) < start + stride * height:
            raise ValueError
    except (struct.error, ValueError):
        raise InstrumentError("This screenshot has an unknown form. Save it as .bmp instead.") from None
    rows = []
    for y in reversed(range(height)):  # the bottom row comes first
        row = bytearray(b"\0")
        for p in struct.unpack_from(f"<{width}H", bmp, start + y * stride):
            r, g, b = p >> 11, p >> 5 & 63, p & 31
            row += bytes((r << 3 | r >> 2, g << 2 | g >> 4, b << 3 | b >> 2))
        rows.append(bytes(row))

    def part(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    head = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + part(b"IHDR", head) + part(b"IDAT", zlib.compress(b"".join(rows))) + part(b"IEND", b"")


def _layout(head):
    """(where the rows start, bytes in a row, rows) of a screenshot whose rows can be fetched one by one, or None."""
    try:
        magic, size, start, width, height, bits = struct.unpack_from("<2sI4xI4xiixxH", head)
    except struct.error:
        return None
    stride = (width * 2 + 3) // 4 * 4
    if magic != b"BM" or bits != 16 or not 0 < stride <= _BLUETOOTH_PIECE or not 0 < height < 5000 or size != start + stride * height:
        return None
    return start, stride, height


def _rough(data, start, stride, height, have):
    """The screenshot with each row that is still missing as a copy of the one above it."""
    out, last = bytearray(data), None
    for y in range(height):  # from the top, which is the end of the file
        at = start + (height - 1 - y) * stride
        if y in have:
            last = data[at : at + stride]
        elif last is not None:
            out[at : at + stride] = last
    return bytes(out)


class Pace:
    """How fast a copy goes and how long the rest takes, from its start until now."""

    def __init__(self, clock=time.monotonic):
        self._clock, self._start = clock, clock()

    def text(self, count, total=None):
        seconds = self._clock() - self._start
        text = f"{count / 1000:.0f}" + (f" of {total / 1000:.0f} kB" if total else " kB")
        if seconds < 1 or not count:  # too early to tell
            return text
        rate = count / seconds
        text += f", {rate / 1000:.1f} kB/s"
        if total:
            left = round(max(0, total - count) / rate)
            text += f", about {f'{left // 60} min ' if left >= 60 else ''}{left % 60} s left"
        return text


def target(name, path):
    """The new file to write, if it can hold this file of the meter."""
    path = Path(path)
    kinds = (".png", ".bmp") if name.endswith(".BMP") else (Path(name).suffix.lower(),)
    if path.suffix.lower() not in kinds:
        raise CompanionError(f"The file name must end in {' or '.join(kinds)}.")
    if path.exists():
        raise CompanionError(f"{path} already exists. Choose another name.")
    return path


def store(name, path, data):
    """Write what `Files.read` gave to a new file on this computer. Returns its size."""
    path = target(_check(name), path)
    if path.suffix.lower() == ".png":
        data = png(data)
    try:
        with open(path, "xb") as f:
            f.write(data)
    except FileExistsError:
        raise CompanionError(f"{path} already exists. Choose another name.") from None
    except OSError as e:
        raise CompanionError(f"Cannot write {path}: {e.strerror}.") from None
    return len(data)


class Files:
    def __init__(self, meter):
        self._meter = meter

    def _fail(self, what, error=None):
        code, _, text = (error or self._meter.scpi("SYST:ERR?")).partition(",")
        text = text.strip('"')
        if code == "-256":
            raise InstrumentError(f"{what}: there is no such file on the meter.")
        if "busy" in text:
            raise InstrumentError(f"{what}: the meter is busy with its disk. Try again in a moment.")
        raise InstrumentError(f"{what}: {text or 'no answer'}.")

    def list(self):
        """([File], free bytes). Recordings are named .CSV, the form to download."""
        self._meter.scpi("*CLS")
        reply = self._meter.scpi("MMEM:CAT?")
        head = re.match(r"\d+,(\d+)", reply)
        if not head:
            self._fail("Cannot list the files")
        found = _ENTRY.findall(reply)
        if len(found) != reply.count(",BIN,") or (self._meter.bluetooth and len(reply) > _BLUETOOTH_LIST):
            raise InstrumentError("The list of files did not arrive whole. Use USB for it.")
        files = []
        for name, size in found:
            if m := _NAME.fullmatch(name):
                folder = m[1] or ("SHOTS" if m[2] else "SCOPE" if m[3].startswith("SCOP") else "LOGS")
                files.append(File(name.replace(".DLG", ".CSV"), int(size), KINDS[folder]))
        return files, int(head[1])

    def delete(self, name):
        """Delete a file on the meter, for good. Ask the person first."""
        name = _check(name)
        if self._meter.bluetooth:
            raise CommandRefused(DELETE_NEEDS_USB)
        self._meter.scpi("*CLS")
        self._meter.scpi(f'MMEM:DEL "{name.replace(".CSV", ".DLG")}"')  # the CSV is only a view of it
        error = self._meter.scpi("SYST:ERR?")
        if error.partition(",")[0].strip() not in ("0", "+0"):
            self._fail(f"Cannot delete {name}", error)

    def _piece(self, name, start, size):
        reply = self._meter.scpi_bytes(f'MMEM:DATA? "{name}",{start},{size}', 15)
        if not reply.startswith(b"#"):
            self._fail(f"Cannot read {name}")
        return block(reply)

    def read(self, name, progress=None):
        """The bytes of a file.

        `progress(bytes so far, bytes in all or None, picture)` may raise to stop.
        `picture()` gives a screenshot as far as it is known, or is None.
        """
        name = _check(name)
        self._meter.scpi("*CLS")
        if self._meter.bluetooth and name.endswith(".BMP"):
            head = self._piece(name, 0, _BMP_HEAD)
            if layout := _layout(head):
                return self._read_rows(name, head, layout, progress)
        data, total = bytearray(), None
        piece = _BLUETOOTH_PIECE if self._meter.bluetooth else _PIECE
        while True:
            part = self._piece(name, len(data), piece)
            data += part
            if name.endswith(".BMP") and len(data) >= 6:
                total = struct.unpack_from("<I", data, 2)[0]
            if progress:
                progress(len(data), total, None)
            if len(part) < piece:
                break
            if len(data) > _MOST:
                raise InstrumentError(f"{name} is too large.")
        if total not in (None, len(data)):
            raise InstrumentError(f"{name} did not arrive whole. Try again.")
        return bytes(data)

    def _read_rows(self, name, head, layout, progress):
        """A screenshot over Bluetooth takes minutes: every 8th row first, so that it can be recognised early."""
        start, stride, height = layout
        data, have = bytearray(start + stride * height), set()

        def fetch(at, size):
            part = self._piece(name, at, size)
            if len(part) != size:
                raise InstrumentError(f"{name} did not arrive whole. Try again.")
            data[at : at + size] = part

        data[: min(start, len(head))] = head[:start]
        if start > len(head):
            fetch(len(head), start - len(head))
        for y in [y for first, step in ((0, 8), (4, 8), (2, 4), (1, 2)) for y in range(first, height, step)]:
            fetch(start + (height - 1 - y) * stride, stride)
            have.add(y)
            if progress:
                progress(start + stride * len(have), len(data), lambda: _rough(data, *layout, have))
        return bytes(data)

    def save(self, name, path, progress=None):
        """Copy a file to a new file on this computer. A picture can be saved as .png or .bmp. Returns its size."""
        name = _check(name)
        target(name, path)  # not after minutes of copying
        return store(name, path, self.read(name, progress))
