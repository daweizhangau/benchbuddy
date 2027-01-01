"""A pretend DM40C, for trying the app and for tests without a meter."""

import math
import random
import struct
import time

from . import Transport
from .fairlock import FairLock

# function: (ranges, counts, value(t))
_FUNCS = {
    "VOLT": ([0.06, 0.6, 6, 60, 600, 1000], lambda t: 3.3 + 0.05 * math.sin(t / 3)),
    "VOLT:AC": ([0.06, 0.6, 6, 60, 600, 1000], lambda t: 230 + 2 * math.sin(t / 7)),
    "VOLT:ACDC": ([0.06, 0.6, 6, 60, 600, 1000], lambda t: 5.0),
    "VOLT:AUTO": ([0.06, 0.6, 6, 60, 600, 1000], lambda t: 3.3),
    "CURR": ([0.0006, 0.006, 0.06, 0.6, 6, 10], lambda t: 0.012 + 0.002 * math.sin(t / 2)),
    "CURR:AC": ([0.0006, 0.006, 0.06, 0.6, 6, 10], lambda t: 0.25),
    "CURR:ACDC": ([0.0006, 0.006, 0.06, 0.6, 6, 10], lambda t: 0.25),
    "CURR:AUTO": ([0.0006, 0.006, 0.06, 0.6, 6, 10], lambda t: 0.25),
    "RES": ([60, 600, 6e3, 6e4, 6e5, 6e6, 6e7], lambda t: 4701.2),
    "CONT": ([], lambda t: 0.4),
    "DIOD": ([], lambda t: 0.612),
    "CAP": ([6e-8, 6e-7, 6e-6, 6e-5, 6e-4, 6e-3, 6e-2], lambda t: 1.02e-7),
    "FREQ": ([60, 600, 6e3, 6e4, 6e5, 6e6, 6e7], lambda t: 50.0),
    "TEMP": ([], lambda t: 23.4),
    "POW": ([], lambda t: 41.5),
}
_LONG = {
    "VOLTAGE": "VOLT", "CURRENT": "CURR", "RESISTANCE": "RES", "CONTINUITY": "CONT", "DIODE": "DIOD",
    "CAPACITANCE": "CAP", "FREQUENCY": "FREQ", "TEMPERATURE": "TEMP", "POWER": "POW", "CONFIGURE": "CONF",
}
_TIMES = [m * 10.0**e for e in range(-7, 2) for m in (1, 2, 5)]
_VOLTS = [0.002, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10]
_RECORD = 44032


_LOG_FILE = b"DLG1 a recording in the meter's own form"
_LOG_CSV = (
    "# Alientek DM40C, opendm40 0.4.1, function DC V, range AUTO, started uptime 12.345 s\n"
    "# time_s = seconds since the start of this recording (no real-time clock); empty value = overflow\n"
    "time_s,value,unit,flags\n" + "".join(f"{i / 4:.3f},{3.3 + 0.05 * math.sin(i / 9):.5f},V,\n" for i in range(400))
).encode()
_SCOPE_CSV = ("# timebase 200 us/div\ntime_s,volts\n" + "".join(f"{i * 1e-6:.6f},{math.sin(i / 159):.4f}\n" for i in range(2000))).encode()


def _screenshot():
    """480 x 320 pixels of 16 bits, bottom row first, as the meter saves them."""
    head = b"BM" + struct.pack("<IIIIiiHHIIiiIIIII", 307266, 0, 66, 40, 480, 320, 1, 16, 3, 307200, 0, 0, 0, 0, 0xF800, 0x07E0, 0x001F)
    return head + b"".join(struct.pack("<H", (31 * y // 320) << 11 | 63 * x // 480 << 5) for y in range(320) for x in range(480))


class SimDm40(Transport):
    def __init__(self, reading_time=0.1):
        self._lock = FairLock()
        self._t0 = time.monotonic()
        self._reading_time = reading_time
        self._func, self._range, self._rate = "VOLT", None, "MED"
        self._errors = []
        self.sent = []
        self._run = True
        self.waiting = False  # the scope runs, but nothing triggers it
        self.measured = {"VPP": 2.0, "VAVG": 0.0, "VRMS": 0.7071068, "FREQ": 1000.0}
        self.page = "Oscilloscope"
        self._scope = {"TIM:SCAL": 2e-4, "CHAN1:SCAL": 1.0, "CHAN1:COUP": "DC", "CHAN1:OFFS": 0.0, "TRIG:LEV": 0.5,
                       "TRIG:SLOP": "POS", "TRIG:SWE": "AUTO", "TRIG:SOUR": "CHAN1", "WAV:FORM": "BYTE", "WAV:POIN": "SCR"}
        self._sensor, self._coupling = "TCK", "DC"
        self._limits = {}  # function: [on, lower, upper]
        self._energy_from = time.monotonic()
        self.files = {"SHOTS/S000.BMP": _screenshot(), "LOGS/LOG001.DLG": _LOG_FILE, "SCOPE/SCOP000.DLG": b"DLG1 scope"}
        self.csv = {"LOGS/LOG001.CSV": _LOG_CSV, "SCOPE/SCOP000.CSV": _SCOPE_CSV}  # made by the meter from the .DLG
        self._gen = {"SOUR:FUNC": "SQU", "SOUR:FREQ": 1000.0, "SOUR:VOLT": 3.0, "SOUR:VOLT:OFFS": "AUTO", "SOUR:FUNC:SQU:DCYC": 50.0, "OUTP": 0}

    def query_bytes(self, message, timeout=8.0):
        with self._lock:
            self.sent.append(message)
            replies = []
            for part in filter(None, map(str.strip, message.upper().split(";"))):
                reply = self._scope_or_gen(part)
                reply = self._one(part) if reply is False else reply
                if reply is not None:
                    replies.append(reply if isinstance(reply, bytes) else reply.encode())
            return b";".join(replies) if "?" in message else None

    # Scope: shows the generator's output while it is on, else a 1 V sine.

    def _signal(self, t):
        g = self._gen
        if not g["OUTP"]:
            return math.sin(2 * math.pi * 1000 * t)
        vpp = g["SOUR:VOLT"]
        mid = vpp / 2 if g["SOUR:VOLT:OFFS"] == "AUTO" else g["SOUR:VOLT:OFFS"]
        phase = t * g["SOUR:FREQ"] % 1
        shape = {"SIN": math.sin(2 * math.pi * phase) / 2, "SQU": 0.5 if phase * 100 < g["SOUR:FUNC:SQU:DCYC"] else -0.5,
                 "TRI": 0.5 - 2 * abs(phase - 0.5), "RAMP": phase - 0.5}
        return mid + vpp * shape[g["SOUR:FUNC"]]

    def _wave(self):
        """(type, points, xinc, xorig, volts per 10-bit code, volts at code 0)"""
        s = self._scope
        k = s["CHAN1:SCAL"] * 0.00926
        base = -512 * k - s["CHAN1:OFFS"]
        span = s["TIM:SCAL"] * 10
        if s["WAV:POIN"] == "SCR":
            return 0, 400, span / 400, -span / 2, k, base
        n = 0 if self._run else _RECORD if s["WAV:POIN"] == "MAX" else min(_RECORD, int(s["WAV:POIN"]))
        return 2, n, span / max(n, 1), -span / 2, k, base

    def _scope_or_gen(self, cmd):
        head, _, arg = cmd.partition(" ")
        s = self._scope
        if head in ("RUN", "STOP", "SING"):
            self._run = head != "STOP"
            if head == "SING":
                s["TRIG:SWE"], self._run = "SING", False
            return None
        if head == "DBG:VIEW?":
            return f"{self.page},1,0,160"
        if head == "DBG:KEY":
            s.update({"TIM:SCAL": 5e-4, "CHAN1:SCAL": 0.5, "TRIG:LEV": 0.0, "TRIG:SWE": "AUTO"})
            return None
        if head == "TRIG:STAT?":
            return "STOP" if not self._run else "WAIT" if self.waiting else "TD"
        if head == "ACQ:SRAT?":
            return f"{_RECORD / (10 * s['TIM:SCAL']):+.6E}"
        if head.startswith("SCOP:MEAS:"):
            return f"{self.measured[head[10:-1]]:+.6E}"  # while it waits too, as the meter does
        if head in ("WAV:PRE?", "WAV:DATA?"):
            kind, n, xinc, xorig, k, base = self._wave()
            word = s["WAV:FORM"] == "WORD"
            if head == "WAV:PRE?":
                scale, zero = (k, base) if word else (4 * k, base + 1.5 * k)
                return f"{int(word)},{kind},{n},1,{xinc:+.6E},{xorig:+.6E},0,{scale:+.6E},{zero:+.6E},0"
            codes = [max(0, min(1023, round((self._signal(xorig + i * xinc) - base) / k))) for i in range(n)]
            data = struct.pack(f"<{n}H", *codes) if word else bytes(c >> 2 for c in codes)
            size = str(len(data))
            return f"#{len(size)}{size}".encode() + data
        for store in (s, self._gen):
            if head.rstrip("?") not in store:
                continue
            key = head.rstrip("?")
            if head.endswith("?"):
                v = store[key]
                if key == "SOUR:VOLT:OFFS" and v == "AUTO":
                    v = store["SOUR:VOLT"] / 2
                return v if isinstance(v, str) else str(v) if isinstance(v, int) else f"{v:+.6E}"
            if key == "OUTP":
                store[key] = int(arg in ("ON", "1"))
            elif key in ("TIM:SCAL", "CHAN1:SCAL"):
                steps = _TIMES if key == "TIM:SCAL" else _VOLTS
                store[key] = next((x for x in steps if x >= float(arg) * 0.999), steps[-1])
            else:
                store[key] = float(arg) if arg[:1] in "+-.0123456789" else arg
            return None
        return False

    def _value(self):
        v = _FUNCS[self._func][1](time.monotonic() - self._t0)
        return v * (1 + random.gauss(0, 2e-5))

    def _range_now(self):
        ranges = _FUNCS[self._func][0]
        if not ranges:
            return None
        return self._range or next((r for r in ranges if abs(self._value()) <= r), ranges[-1])

    def _one(self, cmd):
        head, _, arg = cmd.partition(" ")
        head = ":".join(_LONG.get(p, p) for p in head.lstrip(":").removeprefix("SENS:").split(":"))
        if head == "*IDN?":
            return "Alientek,DM40C,SIMULATED,opendm40 0.4.1"
        if head == "CONF?":
            r = self._range_now()
            return f'"{self._func}"' if r is None else f'"{self._func} {r:+.6E},{10 ** (math.floor(math.log10(r)) - 4):+.6E}"'
        if head == "READ?":
            time.sleep(self._reading_time)
            v, r = self._value(), self._range_now()
            return "+9.90000000E+37" if r and abs(v) > r else f"{v:+.6E}"
        if head == "SYST:ALER?":
            return "NONE"
        if head == "SYST:ERR?":
            return self._errors.pop(0) if self._errors else '0,"No error"'
        if head == "LOG:STAT?":
            return "0"
        if head == "UNIT:TEMP?":
            return "C"
        if head == "RATE?":
            return self._rate
        if head == "RATE":
            self._rate = {"MEDIUM": "MED"}.get(arg, arg)
            return None
        if head == "*CLS":
            self._errors.clear()
            return None
        limits = self._limits.setdefault(self._func, [False, None, None])
        if head.startswith("CALC:LIM:"):
            what = head[9:]
            if what == "CLE":
                limits[1:] = None, None
            elif what.startswith("STAT"):
                if what.endswith("?"):
                    return str(int(limits[0]))
                limits[0] = arg == "ON"
            else:
                at = 1 if what.startswith("LOW") else 2
                if what.endswith("?"):
                    return "+9.90000000E+37" if limits[at] is None else f"{limits[at]:+.6E}"
                limits[at], limits[0] = float(arg), True
            return None
        if head == "TEMP:TRAN?":
            return self._sensor
        if head == "TEMP:TRAN":
            self._sensor = arg
            return None
        if head == "POW:COUP?":
            return self._coupling
        if head == "POW:COUP":
            self._coupling = arg
            return None
        if head == "POW:ENER:RES":
            self._energy_from = time.monotonic()
            return None
        if head == "FETC:POW:ALL?":
            if self._func != "POW":
                self._errors.append('-221,"Settings conflict"')
                return None
            s = time.monotonic() - self._energy_from
            none = 9.91e37  # DC has no frequency
            v, i = 12.0, 41.5 / 12
            return ",".join(f"{x:+.6E}" for x in (41.5, 41.5, 0, 1, v, i, none, 41.5 * s / 3600, int(s), v, i, 41.5 * s / 3600, 0.035))
        if head == "MMEM:CAT?":
            used = sum(map(len, self.files.values()))
            return f"{used},{(16 << 20) - used}" + "".join(f',"{n},BIN,{len(d)}"' for n, d in self.files.items())
        if head == "MMEM:DEL":
            name = arg.strip('"')
            if name in self.files:
                del self.files[name]
                self.csv.pop(name.replace(".DLG", ".CSV"), None)
            else:
                self._errors.append('-256,"File name not found"')
            return None
        if head == "MMEM:DATA?":
            name, start, size = arg.split(",")
            name = name.strip('"')
            data = next((d for n, d in (self.files | self.csv).items() if name in (n, n.partition("/")[2])), None)
            if data is None:
                self._errors.append('-256,"File name not found"')
                return None
            part = data[int(start) : int(start) + int(size)]
            return f"#4{len(part):04}".encode() + part
        if head.endswith(":RANG:AUTO?"):
            return "0" if self._range else "1"
        if head.startswith("CONF:") and (func := head[5:].removesuffix(":DC")) in _FUNCS:
            want = arg.split(",")[0]
            if want in ("", "AUTO"):
                self._func, self._range = func, None
                return None
            fits = [r for r in _FUNCS[func][0] if r >= float(want) * 0.999999]
            if fits:
                self._func, self._range = func, fits[0]
            else:
                self._errors.append('-222,"Data out of range"')
            return None
        self._errors.append('-113,"Undefined header"')
        return None

    def close(self):
        pass
