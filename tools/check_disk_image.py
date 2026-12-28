"""Read-only check of a raw DM40 disk image: FAT16 layout, root files vs. the
file copies, deleted entries, non-blank free clusters, and any valid 800-byte
calibration record (u16 crc, u16 ~crc, u32 version=1; CRC-16/8005 over 4..0x320)."""

import hashlib
import pathlib
import struct
import sys

img = pathlib.Path(sys.argv[1]).read_bytes()
ref = pathlib.Path(sys.argv[2])


def crc16(b):
    c = 0xFFFF
    for x in b:
        c ^= x << 8
        for _ in range(8):
            c = ((c << 1) ^ 0x8005 if c & 0x8000 else c << 1) & 0xFFFF
    return c


bps, spc, rsv, nf, nroot, ts16 = struct.unpack_from("<HBHBHH", img, 11)
spf = struct.unpack_from("<H", img, 22)[0]
root = (rsv + nf * spf) * bps
data = root + nroot * 32
cl = bps * spc
fat = struct.unpack_from(f"<{spf * bps // 2}H", img, rsv * bps)
n = (len(img) - data) // cl
print("size", len(img), "sha256", hashlib.sha256(img).hexdigest())
print("bytes/sector", bps, "cluster", cl, "FATs", nf, "clusters", n)
print("FAT copies equal", all(img[(rsv + i * spf) * bps : (rsv + (i + 1) * spf) * bps] == img[rsv * bps : (rsv + spf) * bps] for i in range(nf)))
for o in range(root, data, 32):
    e = img[o : o + 32]
    if e[0] == 0:
        break
    if e[11] == 0x0F:
        continue
    name = (("?" if e[0] == 0xE5 else chr(e[0])) + e[1:8].decode("latin1")).strip() + "." + e[8:11].decode("latin1").strip()
    c, size = struct.unpack_from("<HI", e, 26)
    out = b""
    k = c
    if e[0] != 0xE5 and not e[11] & 0x18:
        while 2 <= k < 0xFFF8 and len(out) < size:
            out += img[data + (k - 2) * cl : data + (k - 1) * cl]
            k = fat[k]
        m = [p for p in ref.iterdir() if p.name.lower() == name.lower()]
        print("file", name, size, "matches copy:", bool(m) and m[0].read_bytes() == out[:size])
    else:
        print("deleted" if e[0] == 0xE5 else "dir/label", name, "attr", hex(e[11]), "cluster", c, "size", size)
free = [k for k in range(2, n + 2) if fat[k] == 0]
dirty = [k for k in free if img[data + (k - 2) * cl : data + (k - 1) * cl].strip(b"\xff\x00")]
print("free clusters", len(free), "with leftover data", len(dirty), dirty[:40])
hits = []
p = img.find(b"\x01\0\0\0")
while p >= 0:
    s = p - 4
    if s >= 0 and s + 800 <= len(img):
        a, b = struct.unpack_from("<HH", img, s)
        if a ^ b == 0xFFFF and crc16(img[s + 4 : s + 800]) == a:
            hits.append((hex(s), "model byte", img[s + 0x168]))
    p = img.find(b"\x01\0\0\0", p + 1)
print("valid calibration records:", hits)
