"""HP15 mini hot plate, over Bluetooth: readings and settings, no heating.

The plate heats to 350 °C, so `check` vets every message. READS only ask. The
two WRITES store T1 to T3 and the reflow profile, within the limits of the
plate's own menu, and only while it is not heating: a new T1 would act at once
on a plate that is holding T1. Choosing the active preset (function 05) is left
out for that reason. No message that starts heating is known.
Its USB-C port is for power and firmware updates and gives no readings.

A frame is <flag> <device type, 2 bytes> <function> <length> <data> <checksum>,
numbers little-endian, all bytes adding up to 0 modulo 256. The flag is AF
towards the plate and DF from it. Layout from holly-hacker's notes on Alientek's
app (see Credit in the README), checked against the app and a real HP15.
"""

import struct
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime

from .. import bridge
from ..errors import CommandRefused, CompanionError, DeviceBusy, InstrumentError
from ..transports import Transport, ble, share

NAME = "hp15"
TITLE = "Alientek HP15 hot plate"
TYPE = 0x0207
ANY = 0xFFFF
HOT = 60  # °C; warnings start here
WARM = 45  # °C; from here metal can still burn when touched for longer

REFLOW = "<BBBBHBBH"  # temperature and time of each stage
READS = {"identify": 0x00, "version": 0x02, "status": 0x0A, "presets": 0x04, "reflow": 0x07}

MODES = {0: "main", 1: "reflow", 2: "heat", 3: "settings", 4: "info"}
MODE_TITLES = {"main": "Not heating", "reflow": "Reflow", "heat": "Constant temperature", "settings": "In its menu", "info": "Info page"}
STAGES = ("heating", "soaking", "soldering", "cooling")
COLUMNS = ["time", "elapsed_s", "temperature", "unit", "target", "mode", "stage", "heater_w", "input_v", "fan", "timer_s"]


WRITES = {"set-preset": 0x03, "set-reflow": 0x06}
PRESET_LIMITS = (80, 350)  # °C
# °C and s for each stage, from the manual for firmware 1.2, the first with Bluetooth.
REFLOW_LIMITS = {
    "heating": ((120, 180), (60, 120)), "soaking": ((150, 220), (60, 150)),
    "soldering": ((220, 300), (30, 250)), "cooling": ((50, 80), (180, 480)),
}


def _within(value, limits, what, unit):
    if not limits[0] <= value <= limits[1]:
        raise CommandRefused(f"{what} must be from {limits[0]} to {limits[1]} {unit}.")


def _parse(message):
    """(function, data) of a message such as "status" or "set-preset 0 220"; refuses any other."""
    if message in READS:
        return READS[message], b""
    name, *words = message.split(" ")
    if name in WRITES and all(w.isascii() and w.isdigit() and len(w) < 5 for w in words):
        v = [int(w) for w in words]
        if name == "set-preset" and len(v) == 2 and v[0] in (0, 1, 2):
            _within(v[1], PRESET_LIMITS, f"T{v[0] + 1}", "°C")
            return WRITES[name], struct.pack("<BH", *v)
        if name == "set-reflow" and len(v) == 8:
            for i, (stage, (t, s)) in enumerate(REFLOW_LIMITS.items()):
                _within(v[2 * i], t, f"The {stage} temperature", "°C")
                _within(v[2 * i + 1], s, f"The {stage} time", "s")
            return WRITES[name], struct.pack(REFLOW, *v)
    raise CommandRefused("BenchBuddy does not send that to the HP15.")


def check(message):
    _parse(message)


def frame(message):
    function, data = _parse(message)
    body = struct.pack("<BHBB", 0xAF, ANY if message == "identify" else TYPE, function, len(data)) + data
    return body + bytes([-sum(body) % 256])


def find_reply(data, message):
    """(data of the reply to `message`, where it ends), or None while it is not all there."""
    function, at = _parse(message)[0], 0
    while (at := data.find(0xDF, at)) >= 0:
        if len(data) >= at + 5:
            end = at + data[at + 4] + 6
            if len(data) >= end and sum(data[at:end]) % 256 == 0 and data[at + 3] == function:
                return bytes(data[at + 5 : end - 1]), end
        at += 1  # another reply, noise, or not complete yet
    return None


class Hp15Ble(ble.Ble):
    who = "the hot plate"
    write, notify = ble.uuid("fff1"), ble.uuid("fff2")
    not_found = (
        "No HP15 found over Bluetooth. Switch it on, press a button in case it sleeps, "
        "and close the phone app: the plate takes one connection at a time."
    )

    @staticmethod
    def match(device, adv):
        return (adv.local_name or device.name or "").upper().startswith("HP15")

    def check(self, message):
        check(message)

    def encode(self, message):
        return frame(message)

    def wants_reply(self, message):
        return True

    def find_reply(self, data, message):
        return find_reply(data, message)


def clock(seconds):
    return f"{seconds // 60}:{seconds % 60:02}"


@dataclass(frozen=True)
class Status:
    time: datetime
    temperature: int  # of the plate, in `unit`
    unit: str
    mode: str  # what its screen shows: main, reflow, heat, settings, info
    target: int | None  # while in reflow or heat
    stage: str | None  # of a reflow, or the preset (T1 to T3) in heat
    heater_w: int
    input_v: float
    supply_w: int  # the supply power set in its menu
    fan: bool
    timer_s: int | None  # as the plate counts it, in reflow or heat
    raw: str

    @property
    def hot(self):
        return self.temperature >= (HOT if self.unit == "°C" else 140)

    @property
    def heating(self):
        """Also while it holds a temperature or cools down at the end of a reflow."""
        return bool(self.heater_w) or self.mode in ("heat", "reflow")

    @property
    def celsius(self):
        return self.temperature if self.unit == "°C" else (self.temperature - 32) / 1.8

    @property
    def text(self):
        parts = [f"{self.temperature} {self.unit}", MODE_TITLES.get(self.mode, self.mode)]
        if self.stage:
            parts.append(self.stage)
        if self.target is not None:
            parts.append(f"target {self.target} {self.unit}")
        if self.timer_s is not None:
            parts.append(clock(self.timer_s))
        return "  ".join(parts + [f"{self.heater_w} W", f"{self.input_v:.1f} V in"] + ["fan on"] * self.fan + ["HOT"] * self.hot)

    def as_dict(self):
        return {k: getattr(self, k) for k in (
            "temperature", "unit", "mode", "target", "stage", "heater_w", "input_v", "supply_w", "fan", "timer_s", "raw",
        )} | {"hot": self.hot, "time": self.time.isoformat(timespec="milliseconds"), "text": self.text}

    def csv_row(self):
        blank = lambda v: "" if v is None else v
        return [self.temperature, self.unit, blank(self.target), self.mode, blank(self.stage), self.heater_w, self.input_v, int(self.fan), blank(self.timer_s)]


def _unpack(layout, data, what):
    if len(data) != struct.calcsize(layout):
        raise InstrumentError(f"Unexpected {what} from the hot plate: {data.hex(' ')}")
    return struct.unpack(layout, data)


def parse_status(data, now):
    temperature, supply, volts, _, heater, state, more = _unpack("<HBBBBHH", data, "status")
    code, part = state >> 12 & 7, state >> 10 & 3
    mode = MODES.get(code, f"unknown {code}")
    stage = {"reflow": STAGES[part], "heat": f"T{part + 1}"}.get(mode)
    return Status(
        time=now, temperature=temperature, unit="°F" if more >> 14 & 1 else "°C", mode=mode,
        target=state & 0x3FF if stage else None,  # elsewhere it holds what comes next
        stage=stage, heater_w=heater, input_v=volts / 10, supply_w=supply, fan=bool(more >> 13 & 1),
        timer_s=(more >> 6 & 63) * 60 + (more & 63) if stage else None, raw=data.hex(" "),
    )


class Hp15:
    def __init__(self, transport, server=None, shared=False):
        self._transport, self._server, self.shared = transport, server, shared
        self._lock = threading.Lock()
        self._version = None  # not asked yet

    def _ask(self, message):
        check(message)
        return self._transport.query_bytes(message, 3.0)

    def verify(self):
        kind = self._ask("identify")
        if kind != struct.pack("<H", TYPE):
            raise InstrumentError(f"That Bluetooth device is not an HP15 (it says {kind.hex(' ')}).")

    def read(self):
        return parse_status(self._ask("status"), datetime.now().astimezone())

    def version(self):
        """{"bootloader", "firmware", "hardware"}, or None if the plate does not say. Asks only once."""
        if self._version is None:
            try:
                numbers = _unpack("<BBB", self._ask("version"), "version")
                self._version = dict(zip(("bootloader", "firmware", "hardware"), (f"{n // 10}.{n % 10}" for n in numbers)))
            except CompanionError:
                self._version = {}  # the rest works without it
        return self._version or None

    def info(self):
        """The versions, and the presets and the reflow profile in °C and s."""
        t = _unpack("<HHH", self._ask("presets"), "presets")
        v = _unpack(REFLOW, self._ask("reflow"), "reflow profile")
        return {
            "device": NAME, "connection": "bluetooth", "version": self.version(),
            "presets_c": {f"T{i}": x for i, x in enumerate(t, 1)},
            "reflow": {s: {"temperature_c": v[2 * i], "time_s": v[2 * i + 1]} for i, s in enumerate(STAGES)},
        }

    def _write(self, message, holds):
        """Send a setting while the plate is idle, and make sure that it was stored."""
        check(message)
        with self._lock:
            s = self.read()
            if s.mode != "main" or s.heater_w:
                raise CommandRefused("Settings can only change while the plate is not heating and shows its main page.")
            if s.unit != "°C":
                raise CommandRefused("Settings can only change while the plate is set to °C.")
            self._ask(message)
            info = self.info()
        if not holds(info):
            raise InstrumentError("The plate did not store the setting. Check it on the plate before you heat it.")
        return info

    def set_preset(self, number, temperature):
        """Store T1, T2 or T3 (number 1 to 3) in °C. Returns info()."""
        if number not in (1, 2, 3):
            raise CommandRefused("The presets are T1, T2 and T3.")
        return self._write(f"set-preset {number - 1} {temperature}", lambda i: i["presets_c"][f"T{number}"] == temperature)

    def set_reflow(self, changes):
        """Store a reflow profile: {stage: (°C or None, s or None)}; the rest stays. Returns info()."""
        old = self.info()["reflow"]
        want = []
        for stage in STAGES:
            t, s = changes.get(stage, (None, None))
            want += [old[stage]["temperature_c"] if t is None else t, old[stage]["time_s"] if s is None else s]
        return self._write("set-reflow " + " ".join(map(str, want)),
                           lambda i: [x for s in STAGES for x in i["reflow"][s].values()] == want)

    @property
    def in_use(self):
        return self._server is not None and self._server.in_use

    @property
    def alive(self):
        return getattr(self._transport, "alive", True)

    def close(self):
        if self._server:
            self._server.close()
        self._transport.close()


class SimHp15(Transport):
    """A plate that warms to 220 °C and stays there, or a cold one."""

    def __init__(self, cold=False):
        self._start = time.monotonic()
        self.cold = cold
        self.presets, self.reflow = [220, 250, 300], [150, 80, 180, 80, 230, 120, 50, 300]

    def query_bytes(self, message, timeout=8.0):
        check(message)
        if message == "identify":
            return struct.pack("<H", TYPE)
        if message == "version":
            return bytes((10, 12, 11))
        if message == "presets":
            return struct.pack("<HHH", *self.presets)
        if message == "reflow":
            return struct.pack(REFLOW, *self.reflow)
        name, *v = message.split(" ")
        if name == "set-preset":
            self.presets[int(v[0])] = int(v[1])
            return b""
        if name == "set-reflow":
            self.reflow = [int(x) for x in v]
            return b""
        if self.cold:
            return struct.pack("<HBBBBHH", 25, 100, 202, 25, 0, 150, 80)
        t = time.monotonic() - self._start
        temperature = round(220 - 195 * 2 ** (-t / 12))
        return struct.pack("<HBBBBHH", temperature, 100, 202, 25, 90 if temperature < 215 else 22, 2 << 12 | 220, int(t) // 60 % 64 << 6 | int(t) % 60)

    def close(self):
        pass


def list_connected():
    return []  # it is not on USB, and a Bluetooth search takes long


def open_device(serve=False, simulate=False, stop=None):
    """Open the hot plate, through the program that has it if there is one. `stop`, an Event, ends the search."""
    if simulate:
        return Hp15(SimHp15())
    path = share.socket_path("hp15-bluetooth")
    if share.SUPPORTED:
        try:
            return Hp15(share.SharedLink(path), shared=True)
        except DeviceBusy:
            pass  # no program has the connection
    if bridge.NEEDED:
        return Hp15(bridge.connect(path, NAME))
    plate = Hp15(Hp15Ble(stop))
    try:
        plate.verify()
    except BaseException:
        plate.close()
        raise
    if serve and share.SUPPORTED:
        try:
            plate._server = share.ShareServer(plate._transport, path, check)
        except OSError as e:
            print(f"Note: other programs cannot share the hot plate ({e}).", file=sys.stderr)
    return plate
