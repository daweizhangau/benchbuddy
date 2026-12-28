"""Verify a DM40 INFO/ backup: CALIB.BIN record CRC, version, model, UID and sizes. Read-only."""

import pathlib
import struct
import sys

d = pathlib.Path(sys.argv[1])


def crc16(b):
    c = 0xFFFF
    for x in b:
        c ^= x << 8
        for _ in range(8):
            c = ((c << 1) ^ 0x8005 if c & 0x8000 else c << 1) & 0xFFFF
    return c


r = (d / "CALIB.BIN").read_bytes()
a, n, ver = struct.unpack_from("<HHI", r)
calc = crc16(r[4:0x320])
ok = a == calc and a ^ n == 0xFFFF and ver == 1
print("CALIB.BIN", len(r), f"bytes; stored CRC {a:04x} calculated {calc:04x} complement {a ^ n == 0xFFFF} version {ver}")
print("model", {0: "DM40A", 1: "DM40B", 2: "DM40C"}.get(r[0x168], r[0x168]))
print("erased (all FF):", r[:0x320].strip(b"\xff") == b"")
for f, s in (("BOOTDATA.BIN", 16384), ("UID.BIN", 12)):
    p = (d / f).read_bytes()
    print(f, len(p), "size ok" if len(p) == s else "SIZE?", "blank" if not p.strip(b"\xff\x00") else "has data")
print("RESULT", "VALID CALIBRATION RECORD" if ok else "INVALID")
sys.exit(not ok)
