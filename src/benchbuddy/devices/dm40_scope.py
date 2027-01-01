"""The DM40's oscilloscope (OSC jack) and signal generator (OUT jack).

Both jacks share their ground with USB, unlike the multimeter inputs, which are
isolated (OpenDM40 hw/README.md, "Isolation boundary").
"""

import csv
import math
import re
import struct
import time
from dataclasses import dataclass

from ..errors import CommandRefused, InstrumentError
from . import uart

GROUND_NOTE = (
    "The OSC and OUT jacks share ground with this computer while the USB cable is in. "
    "Never connect them to mains or to a circuit that is not isolated from it."
)
OUT_NOTE = "Never connect OUT to a voltage source: it has no protection."

# The meter's Bluetooth module loses bytes of replies above about 1200 (measured
# on a DM40C), so over Bluetooth a capture is this many one-byte points.
BLUETOOTH_POINTS = 1000

# A change of less than this many divisions is noise, in which the meter still
# counts edges and gives a frequency. Below 10 mV/div it only magnifies the
# picture, noise included.
FLAT_DIVISIONS = 0.3
FINEST_VOLTS = 0.01

TIME_STEPS = [m * 10.0**e for e in range(-7, 2) for m in (1, 2, 5)]  # s/div
VOLT_STEPS = [0.002, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10]  # V/div at a x1 probe

STATES = {
    "STOP": "Stopped", "WAIT": "Waiting for a trigger", "AUTO": "Running, not triggered",
    "TD": "Triggered", "RUN": "Rolling",
}

# setting: (command, words it takes, or None for a number)
SETTINGS = {
    "time": ("TIM:SCAL", None),
    "volts": ("CHAN1:SCAL", None),
    "coupling": ("CHAN1:COUP", {"dc": "DC", "ac": "AC"}),
    "offset": ("CHAN1:OFFS", None),
    "level": ("TRIG:LEV", None),
    "slope": ("TRIG:SLOP", {"rising": "POS", "falling": "NEG"}),
    "sweep": ("TRIG:SWE", {"auto": "AUTO", "normal": "NORM", "single": "SING"}),
    "source": ("TRIG:SOUR", {"ch1": "CHAN1", "gen": "GEN"}),
}

_NUMBER = re.compile(r"\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:e[-+]?\d+)?)\s*([GMkmuµn]?)\s*(?:s|V|Vpp|Hz|%)?(?:/div)?\s*", re.I)
_PREFIX = {"G": 1e9, "M": 1e6, "k": 1e3, "K": 1e3, "": 1, "m": 1e-3, "u": 1e-6, "U": 1e-6, "µ": 1e-6, "n": 1e-9, "N": 1e-9}


def quantity(text):
    """'500us', '2 MHz', '0.5', '1e-3' as a number. m is milli, M is mega."""
    m = _NUMBER.fullmatch(text)
    if not m or m[2] not in _PREFIX:
        raise ValueError(f"{text!r} is not a number such as 0.5, 20m or 500us")
    return float(m[1]) * _PREFIX[m[2]]


def _value(text):
    """A number from the meter; None for its 'no value' and overload marks."""
    try:
        v = float(text)
    except ValueError:
        return None
    return v if abs(v) < 9e37 else None


def block(raw):
    """The data of an IEEE 488.2 block (#<n><length><data>)."""
    try:
        digits = int(raw[1:2])
        size = int(raw[2 : 2 + digits])
    except ValueError:
        size = digits = -1
    if raw[:1] != b"#" or digits < 1 or len(raw) != 2 + digits + size:
        raise InstrumentError("Got an incomplete reply from the meter.")
    return raw[2 + digits :]


@dataclass(frozen=True)
class Waveform:
    state: str  # key of STATES
    start: float  # s from the trigger
    step: float  # s between points
    volts: list
    low: float  # V, the limits of the converter
    high: float
    clipped: bool

    @property
    def old(self):
        """Whether this is the previous capture, because the scope waits for the next."""
        return self.state == "WAIT"

    @property
    def times(self):
        return [self.start + i * self.step for i in range(len(self.volts))]

    def save(self, path):
        """Write a new CSV file; never overwrites."""
        with open(path, "x", newline="", encoding="utf-8") as f:
            self.write(f)

    def write(self, f):
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["time_s", "volts"])
        w.writerows((f"{t:.10g}", f"{v:.5g}") for t, v in zip(self.times, self.volts))


def decode(state, preamble, data):
    p = preamble.split(",")
    try:
        word, count = p[0] == "1", int(p[2])
        xinc, xorig, xref, yinc, yorig, yref = map(float, p[4:10])
    except (ValueError, IndexError):
        raise InstrumentError("Got an unexpected waveform description from the meter.") from None
    if len(data) != count * (2 if word else 1):
        raise InstrumentError("Got an incomplete reply from the meter.")
    codes = struct.unpack(f"<{count}H", data) if word else data
    top = 1023 if word else 255
    volts = [(c - yref) * yinc + yorig for c in codes]
    return Waveform(
        state, xorig - xref * xinc, xinc, volts, -yref * yinc + yorig, (top - yref) * yinc + yorig,
        clipped=any(c in (0, top) for c in codes),
    )


class Scope:
    def __init__(self, meter):
        self._meter = meter

    def settings(self):
        return self._ask()[0]

    def read(self):
        """The settings, and Vpp, mean, RMS and frequency of the trace; None where there is none.

        While the scope waits for a trigger the meter still answers with the
        measurements of its previous capture. They are left out.
        """
        # The state comes first: a capture that arrives in between is then
        # left out, and never an old one taken for new.
        s, values = self._ask(";SCOP:MEAS:VPP?;SCOP:MEAS:VAVG?;SCOP:MEAS:VRMS?;SCOP:MEAS:FREQ?")
        m = dict.fromkeys(("vpp", "mean", "rms", "frequency"))
        if s["state"] != "WAIT":
            m = dict(zip(m, map(_value, values)))
            # No Vpp means that the signal goes off the screen.
            if None not in (m["vpp"], s["volts"]) and m["vpp"] < FLAT_DIVISIONS * max(s["volts"], FINEST_VOLTS):
                m["frequency"] = None
        return s, m

    def _ask(self, more=""):
        """The settings, and the replies to `more`."""
        names = list(SETTINGS)
        reply = self._meter.scpi(";".join(f"{SETTINGS[n][0]}?" for n in names) + ";ACQ:SRAT?;TRIG:STAT?" + more).split(";")
        if len(reply) != len(names) + 2 + more.count(";"):
            raise InstrumentError("Unexpected reply about the scope settings.")
        result = {}
        for name, text in zip(names, reply):
            words = SETTINGS[name][1]
            result[name] = _value(text) if words is None else {v: k for k, v in words.items()}.get(text, text.lower())
        rate, state, *values = reply[len(names) :]
        return result | {"sample_rate": _value(rate), "state": state}, values

    def set(self, **changes):
        commands = []
        for name, value in changes.items():
            command, words = SETTINGS[name]
            if words is None:
                if not math.isfinite(value):
                    raise InstrumentError(f"The scope's {name} must be a number.")
                value = f"{value:.6G}"
            else:
                value = words[value]
            commands.append(f"{command} {value}")
        for command in commands:
            self._meter.apply(command)

    def run(self):
        self._meter.apply("RUN")

    def stop(self):
        self._meter.apply("STOP")

    def single(self):
        self._meter.apply("SING")

    def auto(self, wait=True):
        """Press the meter's own AUTO key: its scope looks for a signal and sets itself up.

        The key does something else on other pages, so the meter must show its
        Oscilloscope page. Takes 1 to 2 s; `wait` waits until it has settled.
        """
        if self._meter.bluetooth:
            raise CommandRefused("Auto works only over USB: the meter does not accept key presses over Bluetooth.")
        page = self._meter.scpi("DBG:VIEW?").split(",")[0]
        if page != "Oscilloscope":
            raise InstrumentError(f"Open the Oscilloscope page on the meter first. It shows: {page}.")
        self._meter.apply("DBG:KEY 2")
        if not wait:
            return
        seen, same, end = None, 0, time.monotonic() + 16
        while same < 4 and time.monotonic() < end:
            time.sleep(0.3)
            s = self.settings()
            now = {k: s[k] for k in SETTINGS}
            same = same + 1 if now == seen else 0
            seen = now

    def screen(self):
        """What the meter's scope shows now: 400 points, 10 divisions."""
        # The waveform format is one setting for all programs: set it in the
        # same message that asks for the data.
        raw = self._meter.scpi_bytes("WAV:FORM BYTE;WAV:POIN SCR;TRIG:STAT?;WAV:PRE?;WAV:DATA?")
        parts = raw.split(b";", 2)
        if len(parts) != 3:
            raise InstrumentError("Unexpected waveform reply from the meter.")
        return decode(parts[0].decode(), parts[1].decode("ascii", "replace"), block(parts[2]))

    def capture(self, points=None, wait=None):
        """The whole stored record at full resolution (up to 44032 points).

        Over Bluetooth it is thinned out to 1000 points of 8 bits instead of 10.

        Stops the scope to read it, and starts it again if it was running.
        With `wait`, first waits that many seconds for a single trigger; the
        scope then stays stopped, as after a press on Single.
        """
        form = "WORD"
        if self._meter.bluetooth:
            if points and points > BLUETOOTH_POINTS:
                raise CommandRefused(f"Over Bluetooth a capture has at most {BLUETOOTH_POINTS} points. Use USB for more.")
            form, points = "BYTE", points or BLUETOOTH_POINTS
        if wait is not None:
            self.single()
            if not self._wait_stop(wait):
                raise InstrumentError(f"No trigger within {wait:g} s. The scope is still waiting.")
        state, tdiv = self._meter.scpi("TRIG:STAT?;TIM:SCAL?").split(";")
        running = state != "STOP"
        try:
            if running:
                self.stop()
                if not self._wait_stop(min(10 * float(tdiv) + 2, 15)):
                    self.stop()  # a second STOP does not wait for the screen to fill
                    if not self._wait_stop(3):
                        raise InstrumentError("The scope did not stop. Try again.")
            setup = f"WAV:FORM {form};WAV:POIN {points or 'MAX'};"
            preamble = self._meter.scpi(setup + "WAV:PRE?")
            if preamble.split(",")[2:3] == ["0"]:
                raise InstrumentError("The scope has no capture yet. Let it run first.")
            data = block(self._meter.scpi_bytes(setup + "WAV:DATA?", 15))
            if self._meter.scpi(setup + "TRIG:STAT?;WAV:PRE?") != f"STOP;{preamble}":
                raise InstrumentError("The scope was changed during the capture. Try again.")
            return decode("STOP", preamble, data)
        finally:
            if running:
                self.run()

    def serial(self, baud, wait=None, **options):
        """Capture as `capture` does and decode it as a serial line (options of `uart.decode`)."""
        w = self.capture(wait=wait)
        # The converter's range is about 9.5 divisions high.
        return uart.decode(w.start, w.step, w.volts, baud, flat=FLAT_DIVISIONS * (w.high - w.low) / 9.5, **options)

    def _wait_stop(self, seconds):
        end = time.monotonic() + seconds
        while self._meter.scpi("TRIG:STAT?") != "STOP":
            if time.monotonic() > end:
                return False
            time.sleep(0.03)
        return True


WAVES = {"sine": "SIN", "square": "SQU", "triangle": "TRI", "ramp": "RAMP"}
SUPPLY = 3.0  # V, the output stays within 0 and this
SLOW_MAX, SQUARE_MAX = 50_000, 10_000_000  # Hz


@dataclass(frozen=True)
class GenState:
    on: bool
    wave: str
    frequency: float
    vpp: float
    offset: float  # centre level, V
    duty: float  # %, squares only

    @property
    def logic(self):
        """Fast squares switch between 0 and 3 V whatever the amplitude says."""
        return self.wave == "square" and self.frequency > SLOW_MAX

    @property
    def low(self):
        return 0.0 if self.logic else max(0.0, self.offset - self.vpp / 2)

    @property
    def high(self):
        return SUPPLY if self.logic else self.offset + self.vpp / 2

    def as_dict(self):
        return {k: getattr(self, k) for k in ("on", "wave", "frequency", "vpp", "offset", "duty", "low", "high")}

    @property
    def text(self):
        what = f"{self.wave}, {self.frequency:,.10g} Hz, {self.low:.2f} to {self.high:.2f} V"
        if self.wave == "square":
            what += f", {self.duty:.4g} % duty"
        return f"Output {'ON' if self.on else 'off'}: {what}"


class Generator:
    def __init__(self, meter):
        self._meter = meter

    def state(self):
        reply = self._meter.scpi("OUTP?;SOUR:FUNC?;SOUR:FREQ?;SOUR:VOLT?;SOUR:VOLT:OFFS?;SOUR:FUNC:SQU:DCYC?").split(";")
        if len(reply) != 6:
            raise InstrumentError("Unexpected reply about the generator.")
        wave = {v: k for k, v in WAVES.items()}.get(reply[1])
        numbers = [_value(x) for x in reply[2:]]
        if wave is None or None in numbers:
            raise InstrumentError("Unexpected reply about the generator.")
        return GenState(reply[0] == "1", wave, *numbers)

    def set(self, wave=None, frequency=None, vpp=None, offset=None, duty=None, on=None):
        """Change what is given and return the state the meter reports.

        `offset` is the centre level in V, or "auto" for a wave from 0 to vpp.
        Refuses anything the meter would silently turn into something else.
        """
        now = self.state()
        new_wave = wave or now.wave
        new_freq = now.frequency if frequency is None else frequency
        new_vpp = now.vpp if vpp is None else vpp
        # Without an offset given: keep "from 0 V up" waves that way.
        from_zero = math.isclose(now.offset, now.vpp / 2, abs_tol=1e-4)
        if offset is None:
            offset_cmd = "auto" if from_zero else now.offset
        else:
            offset_cmd = offset
        centre = new_vpp / 2 if offset_cmd == "auto" else offset_cmd
        shape_changes = any(x is not None for x in (wave, frequency, vpp, offset))

        limit = SQUARE_MAX if new_wave == "square" else SLOW_MAX
        if frequency is not None and not 1 <= frequency <= limit or (wave and not new_freq <= limit):
            raise CommandRefused(f"A {new_wave} can be 1 Hz to {limit / 1000:,.0f} kHz.")
        if not 0 <= new_vpp <= SUPPLY:
            raise CommandRefused("The amplitude can be 0 to 3 Vpp.")
        if not new_vpp / 2 - 1e-6 <= centre <= SUPPLY - new_vpp / 2 + 1e-6:
            raise CommandRefused(
                f"{new_vpp:g} Vpp around {centre:g} V does not fit in 0 to 3 V. "
                f"The offset can be {new_vpp / 2:g} to {SUPPLY - new_vpp / 2:g} V."
            )
        if duty is not None and not 0 <= duty <= 100:
            raise CommandRefused("The duty cycle can be 0 to 100 %.")
        if (shape_changes or on) and new_wave == "square" and new_freq > SLOW_MAX and new_vpp < SUPPLY - 1e-3:
            raise CommandRefused(
                "Above 50 kHz a square always swings from 0 to 3 V, whatever the amplitude. "
                "Set the amplitude to 3 Vpp if that is fine for your circuit."
            )

        commands = ["OUTP OFF"] if on is False else []
        if vpp is not None or offset is not None:
            # In this order the level never goes above the old or the new
            # maximum on the way, and the meter does not trim the amplitude.
            commands += ["SOUR:VOLT:OFFS AUTO", f"SOUR:VOLT {new_vpp:.4G}"]
            if offset_cmd != "auto":
                commands.append(f"SOUR:VOLT:OFFS {offset_cmd:.4G}")
        if frequency is not None or wave:
            # A sine set to 2 MHz plays at 50 kHz but the meter remembers the
            # 2 MHz: always send the frequency before switching to a square.
            commands.append(f"SOUR:FREQ {round(new_freq)}")
        if wave:
            commands.append(f"SOUR:FUNC {WAVES[wave]}")
        if duty is not None:
            commands.append(f"SOUR:FUNC:SQU:DCYC {duty:.4G}")
        if on:
            commands.append("OUTP ON")
        if commands:
            self._meter.apply(";".join(commands))
        return self.state()
