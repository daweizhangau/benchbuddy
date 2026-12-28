"""DL16 logic analyzer (16 channels, up to 250 MHz) over USB."""

import contextlib
import ctypes
import math
import re
import sys
import time
import zipfile
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from pathlib import Path

import libusb_package
import numpy as np
import usb1

from ..errors import CommandRefused, CompanionError, DeviceBusy, DeviceNotFound, InstrumentError, TransportError
from ..transports import usbtmc

usb1.loadLibrary(ctypes.CDLL(str(libusb_package.get_library_path())))  # before the driver needs it

from ..vendor.atk_dl16 import analysis, protocol  # noqa: E402
from ..vendor.atk_dl16.driver import ATK, ATKError  # noqa: E402

NAME = "dl16"
TITLE = "Alientek DL16 logic analyzer"
CHANNELS = range(16)
RATES = sorted(protocol.RATE_INDEX)
TRIGGERS = {"rising": "R", "falling": "F", "edge": "C", "high": "1", "low": "0"}
FORMATS = (".sr", ".vcd", ".csv")
GROUND_NOTE = (
    "Connect a G pin of the analyzer to the circuit's ground. It shares ground with the computer: "
    "never connect it to mains or to a circuit that is not isolated from it."
)
HARDWARE = 2  # the only version this driver is known to work with
ROLL_FPGA = 222  # the first with roll mode
_CSV_ROWS = 5_000_000
_MOST_EDGES = 100_000_000  # in one recording, about 0.4 GB of memory
_FRAME = 16256  # samples; how far off the device may place the trigger


def check(payload):
    """Refuse everything but the commands a capture needs.

    The analyzer takes firmware updates over the same USB endpoint (0x80 and
    0x82 to 0x86), and its PWM pins are outputs: only their "off" is let through.
    """
    if len(payload) == 510 and payload[0] == 0x0A and payload[1] in (0x81, 0x87):
        return  # identity, wake and sleep
    if len(payload) == 2048:
        with contextlib.suppress(ValueError):
            command = protocol.parse_fpga_command(payload)
            if command["type"] in (0x10, 0x11, 0x12, 0x15, 0x18):
                return  # version, capture settings, trigger, stop, reset
            if command["type"] == 0x17 and command["payload"] in (b"\x10", b"\x20"):
                return  # PWM0 and PWM1 off
    raise CommandRefused("This app does not send that command to the analyzer.")


def check_identity(identity):
    """Refuse an analyzer the driver was not written for, such as a DL32 or an older DL16.

    They can have the same USB ID and use other endpoints or commands.
    """
    model, hardware = identity.get("model") or "DL16", identity.get("hw_version")
    if "DL16" not in model.upper() or hardware != HARDWARE:
        raise InstrumentError(
            f"This analyzer is a {model}, hardware {hardware}. BenchBuddy works only with the DL16 and DL16 Plus, hardware {HARDWARE}."
        )


class _Device(ATK):
    def _probe(self, tries=40):
        identity = super()._probe(tries)
        if identity and identity["mode"] == "application":  # the driver reports the other modes
            check_identity(identity)  # before anything else is sent
        return identity

    def _write(self, payload, name=""):
        check(payload)
        super()._write(payload, name)


@contextlib.contextmanager
def _errors():
    try:
        yield
    except (usb1.USBErrorAccess, usb1.USBErrorBusy) as e:
        if isinstance(e, usb1.USBErrorAccess) and sys.platform.startswith("linux"):
            raise TransportError("No permission to open the analyzer. See 'Linux' in the README for the udev rule.") from e
        raise DeviceBusy("Another program is using the analyzer. The BenchBuddy window lets go of it 5 seconds after its last capture.") from e
    except (usb1.USBErrorNoDevice, usb1.USBErrorNotFound, usb1.USBErrorIO, usb1.USBErrorPipe) as e:
        raise TransportError("Lost the USB connection to the analyzer.") from e
    except usb1.USBError as e:
        raise TransportError(f"USB error: {e}") from e
    except ATKError as e:
        raise InstrumentError(f"The analyzer reported a problem: {e}") from e


@dataclass(frozen=True)
class Recording:
    """One capture. `signals` has an entry for each of `channels`."""

    rate: int
    samples: int
    channels: tuple
    signals: dict
    start: datetime
    trigger: int | None = None  # the sample it triggered on
    problem: str | None = None  # why a continuous recording ended before it was stopped

    @property
    def seconds(self):
        return self.samples / self.rate

    def summary(self):
        out = {}
        for c, s in self.signals.items():
            st = s.stats(self.rate)
            regular = st.get("periodic", False)
            out[str(c)] = {
                "edges": st["edges"], "first_level": st["initial_level"], "last_level": st["final_level"],
                "high_percent": round(100 * s.high_fraction(), 3),
                "frequency_hz": st["frequency_hz"] if regular else None,
                "duty_percent": round(100 * st["duty_cycle"], 3) if "duty_cycle" in st else None,
                "shortest_pulse_s": st.get("min_pulse_s"),
            }
        return out

    def as_dict(self):
        return {
            "time": self.start.isoformat(timespec="milliseconds"), "rate_hz": self.rate, "samples": self.samples,
            "duration_s": self.seconds, "trigger_s": None if self.trigger is None else self.trigger / self.rate,
            "channels": self.summary(),
        } | ({"problem": self.problem} if self.problem else {})

    # Files

    def save(self, path):
        """Write .sr (sigrok, PulseView), .vcd or .csv. Never overwrites."""
        write = {".sr": self._sr, ".vcd": self._vcd, ".csv": self._csv}.get(Path(path).suffix.lower())
        if write is None:
            raise CompanionError("The file name must end in .sr (PulseView), .vcd or .csv.")
        try:
            f = open(path, "xb")
        except FileExistsError:
            raise CompanionError(f"{path} already exists. Choose another name.") from None
        except OSError as e:
            raise CompanionError(f"Cannot write {path}: {e.strerror}.") from None
        try:
            with f:
                write(f)
        except BaseException as e:
            Path(path).unlink(missing_ok=True)  # ours, and only half written
            if isinstance(e, OSError):
                raise CompanionError(f"Cannot write {path}: {e.strerror}.") from None
            raise

    def _sr(self, f, block=1 << 22):
        size = (len(self.channels) + 7) // 8
        lines = [
            "[global]", "sigrok version=0.5.2", "", "[device 1]", "capturefile=logic-1", f"total probes={len(self.channels)}",
            f"samplerate={self.rate // 1_000_000} MHz", "total analog=0",
            *(f"probe{i}=D{c}" for i, c in enumerate(self.channels, 1)), f"unitsize={size}", "",
        ]
        with zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
            z.writestr("version", "2")
            z.writestr("metadata", "\n".join(lines))
            for part, a in enumerate(range(0, self.samples, block), 1):
                b = min(a + block, self.samples)
                word = np.zeros(b - a, "<u2")
                for i, s in enumerate(self.signals.values()):
                    word |= _levels(s, a, b).astype("<u2") << i
                z.writestr(f"logic-1-{part}", word.astype("u1" if size == 1 else "<u2").tobytes())

    def _changes(self, block=1 << 20):
        """(samples, levels) of every moment a channel changes, and of the start."""
        signals = list(self.signals.values())
        t = np.unique(np.concatenate([[0], *(s.e for s in signals)])).astype(np.int64)
        for i in range(0, len(t), block):
            yield t[i : i + block], np.stack([s.level_at(t[i : i + block]) for s in signals], axis=1)

    def _vcd(self, f):
        tick = 1_000_000_000 // self.rate  # whole nanoseconds at every rate the analyzer has
        ids = [chr(33 + c) for c in self.channels]
        names = "".join(f"$var wire 1 {i} D{c} $end\n" for i, c in zip(ids, self.channels))
        f.write(f"$timescale 1 ns $end\n{names}$enddefinitions $end\n".encode())
        last = [None] * len(ids)
        for times, levels in self._changes():
            out = []
            for t, row in zip(times.tolist(), levels.tolist()):
                out.append(f"#{t * tick}")
                out += [f"{v}{i}" for v, i, old in zip(row, ids, last) if v != old]
                last = row
            f.write(("\n".join(out) + "\n").encode())
        f.write(f"#{self.samples * tick}\n".encode())

    def _csv(self, f):
        if sum(s.nedges for s in self.signals.values()) > _CSV_ROWS:
            raise CompanionError("Too many changes for a CSV file. Save it as .sr instead.")
        f.write(("time_s," + ",".join(f"D{c}" for c in self.channels) + "\n").encode())
        for times, levels in self._changes():
            f.write("".join(f"{t / self.rate:.9f},{','.join(map(str, row))}\n" for t, row in zip(times.tolist(), levels.tolist())).encode())


def _levels(signal, a, b):
    """The level of each sample from a up to b."""
    lo, hi = np.searchsorted(signal.e, (a, b), side="left")
    flip = np.zeros(b - a, np.uint8)
    flip[signal.e[lo:hi] - a] = 1
    return np.bitwise_xor.accumulate(flip) ^ np.uint8(signal.l0 ^ (int(lo) & 1))


# Settings


def parse_channels(text):
    """'0-3,8' as (0, 1, 2, 3, 8)."""
    out = set()
    for part in text.replace(" ", "").split(","):
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
        a, b = (int(m[1]), int(m[2] or m[1])) if m else (99, 99)
        if not a <= b < len(CHANNELS):
            raise ValueError(f"{text!r} is not a list of channels such as 0-3,8 (they go from 0 to 15)")
        out.update(range(a, b + 1))
    return tuple(sorted(out))


def parse_trigger(text):
    """'2=rising' as (2, 'rising')."""
    channel, _, kind = text.partition("=")
    if kind not in TRIGGERS or not channel.isdecimal() or int(channel) not in CHANNELS:
        raise ValueError(f"{text!r} is not a trigger such as 2=rising ({', '.join(TRIGGERS)})")
    return int(channel), kind


def can_stream(rate, channels):
    """Whether so many channels at this rate can be recorded without an end."""
    return protocol.streams(rate, channels)


def longest(rate, channels, before=False):
    """Seconds one capture can last. `before`: it keeps samples from before a trigger."""
    return protocol.max_depth(rate, channels, before) / rate


# Decoders


def _integer(value, low, high):
    n = int(value)
    if not low <= n <= high:
        raise ValueError
    return n


def _choice(*names):
    def pick(value):
        if value not in names:
            raise ValueError
        return value

    return pick


_PIN = partial(_integer, low=0, high=15)
DECODERS = {
    # pins needed, optional pins, other options
    "uart": (("rx",), (), {
        "baud": partial(_integer, low=1, high=50_000_000), "bits": partial(_integer, low=5, high=9),
        "parity": _choice("none", "even", "odd"), "stop": partial(_integer, low=1, high=2),
        "invert": _choice("yes", "no"), "format": _choice("ascii", "hex"),
    }),
    "i2c": (("scl", "sda"), (), {"format": _choice("hex", "ascii")}),
    "spi": (("clk",), ("mosi", "miso", "cs"), {
        "mode": partial(_integer, low=0, high=3), "bits": partial(_integer, low=1, high=32),
        "order": _choice("msb", "lsb"), "format": _choice("hex", "ascii"),
    }),
}


@dataclass(frozen=True)
class Decoder:
    kind: str
    pins: dict
    options: dict

    def run(self, rec):
        """[{start_s, end_s, line, text, value, error}] in order of time."""
        for c in self.pins.values():
            if c not in rec.signals:
                raise CompanionError(f"The {self.kind} decoder needs channel {c}, which was not recorded.")
        pin, o = {n: rec.signals[c] for n, c in self.pins.items()}, self.options
        if self.kind == "uart":
            found = analysis.decode_uart(
                pin["rx"], rec.rate, o.get("baud", 115200), o.get("bits", 8), o.get("parity", "none"), o.get("stop", 1),
                o.get("invert") == "yes", fmt=o.get("format", "ascii"), row="RX",
            )
        elif self.kind == "i2c":
            found = analysis.decode_i2c(pin["scl"], pin["sda"], o.get("format", "hex"))
        else:
            mode = o.get("mode", 0)
            found = analysis.decode_spi(
                pin["clk"], pin.get("mosi"), pin.get("miso"), pin.get("cs"), mode >> 1, mode & 1, o.get("bits", 8),
                o.get("order", "msb") == "msb", fmt=o.get("format", "hex"),
            )
        return [{
            "start_s": a["s"] / rec.rate, "end_s": a["e"] / rec.rate, "line": a["row"].removeprefix("SPI "),
            "text": a["text"], "value": a.get("val"), "error": a.get("err") or ("nack" if a["kind"] == "err" else None),
        } for a in found]


def parse_decoder(text):
    """'uart:rx=1,baud=9600' as a Decoder."""
    kind, _, rest = text.partition(":")
    if kind not in DECODERS:
        raise ValueError(f"{text!r} is not a decoder such as uart:rx=1,baud=9600 ({', '.join(DECODERS)})")
    needed, optional, options = DECODERS[kind]
    pins, chosen = {}, {}
    for item in filter(None, rest.split(",")):
        key, _, value = item.partition("=")
        try:
            if key in needed + optional:
                pins[key] = _PIN(value)
            else:
                chosen[key] = options[key](value)
        except (KeyError, ValueError):
            raise ValueError(f"{item!r} does not fit the {kind} decoder ({', '.join([*needed, *optional, *options])})") from None
    if not all(n in pins for n in needed) or (kind == "spi" and not {"mosi", "miso"} & set(pins)):
        raise ValueError(f"the {kind} decoder needs {' and '.join(needed)}" + (" and mosi or miso" if kind == "spi" else ""))
    return Decoder(kind, pins, chosen)


# The device


class Analyzer:
    def __init__(self, device):
        self._device = device

    def info(self):
        i = self._device.identity
        return {
            "device": NAME, "model": "DL16 Plus" if i["level"] == 1 else i.get("model", "DL16"),
            "firmware": f"FPGA {i.get('fpga_version')}, MCU {i['mcu_version']}", "hardware": i["hw_version"], "usb": self._device.location,
        }

    def capture(self, rate=20_000_000, seconds=0.1, channels=CHANNELS, threshold=1.6, trigger=None, before=10, wait=10.0):
        """Record once. `trigger`: {channel: kind}, all at the same time. `before`:
        percent of the capture from before the trigger. `wait`: seconds for it."""
        channels, trigger = tuple(channels), trigger or {}
        if rate not in RATES:
            raise CompanionError(f"The rate must be one of {', '.join(f'{r // 1_000_000}M' for r in RATES)}.")
        if not -5 <= threshold <= 5:
            raise CompanionError("The threshold must be from -5 to 5 V.")
        if not 0 <= before <= 100:
            raise CompanionError("The part before the trigger must be from 0 to 100 %.")
        for c in trigger:
            if c not in channels:
                raise CompanionError(f"Channel {c} is used as the trigger but is not recorded.")
        most = longest(rate, len(channels), bool(trigger) and before > 0)
        if not 8 <= rate * seconds or seconds > most * (1 + 1e-9):
            raise CompanionError(
                f"With {len(channels)} channels at {rate // 1_000_000} MHz a capture can last from {8 / rate:.3g} to {most:.3g} s. "
                "A lower rate or fewer channels allow more time."
            )
        samples = min(math.ceil(round(rate * seconds, 3) / 8) * 8, int(most * rate) // 8 * 8)
        start = datetime.now().astimezone()
        signals = self._record(rate, samples, channels, threshold, trigger, before / 100, wait)
        at = _trigger_sample(signals, trigger, samples, before / 100) if trigger else None
        return Recording(rate, samples, channels, {c: signals[c] for c in channels}, start, at)

    def record(self, rate=1_000_000, channels=CHANNELS, threshold=1.6, seconds=None, stop=None, progress=None):
        """Record without a gap until `stop` (an Event) is set, or for `seconds`.

        `progress(seconds so far, function that makes the Recording so far)` is called about
        four times a second. If the analyzer fails on the way, what came before is kept
        and `problem` says why it ended.
        """
        channels = tuple(channels)
        if rate not in RATES:
            raise CompanionError(f"The rate must be one of {', '.join(f'{r // 1_000_000}M' for r in RATES)}.")
        if not -5 <= threshold <= 5:
            raise CompanionError("The threshold must be from -5 to 5 V.")
        if not channels or not can_stream(rate, len(channels)):
            most = protocol.STREAM_MAX_BITS_S // max(1, len(channels)) // 1_000_000
            raise CompanionError(
                f"{len(channels)} channels can be recorded continuously at up to {most} MHz. Use a lower rate or fewer channels."
            )
        if seconds is not None and not 8 <= rate * seconds <= protocol.MAX_DEPTH:
            raise CompanionError(f"At {rate // 1_000_000} MHz a recording can last up to {protocol.MAX_DEPTH / rate:g} s.")
        limit = protocol.MAX_DEPTH if seconds is None else math.ceil(round(rate * seconds, 3) / 8) * 8
        start = datetime.now().astimezone()
        pieces, first, edges, samples, problem = {c: [] for c in channels}, {}, 0, 0, None

        def recording():
            joined = {c: np.concatenate(p) if p else np.zeros(0, np.int32) for c, p in pieces.items()}
            n = min(samples, limit)
            return Recording(rate, n, channels, {c: analysis.Signal(first[c], e[e < n], n) for c, e in joined.items()}, start, None, problem)

        stream = self._stream(rate, channels, threshold)
        try:
            with _errors():
                try:
                    for at, signals in stream:
                        for c in channels:
                            first.setdefault(c, signals[c].l0)
                            pieces[c].append((signals[c].e.astype(np.int64) + at).astype(np.int32))
                            edges += signals[c].nedges
                        samples = at + signals[channels[0]].n
                        if progress:
                            progress(samples / rate, recording)
                        if samples >= limit or (stop and stop.is_set()):
                            break
                        if edges > _MOST_EDGES:
                            problem = "The recording is full: too many changes for the memory."
                            break
                finally:
                    stream.close()  # tells the analyzer to stop
        except CompanionError as e:
            if not samples:
                raise
            problem = str(e)
        if not samples:
            raise InstrumentError("Recording stopped before any data came.")
        if samples >= limit and seconds is None:
            problem = "The recording reached its longest length."
        return recording()

    def _stream(self, rate, channels, threshold):
        """Yields (first sample, 16 signals) piece by piece."""
        fpga = self._device.identity.get("fpga_version")
        if fpga is None or fpga < ROLL_FPGA:
            raise InstrumentError(f"Continuous recording needs FPGA firmware {ROLL_FPGA} or newer; this analyzer has {fpga}.")
        return self._device.roll(sample_rate=rate, channels=channels, threshold_v=threshold, chunk_s=0.25)

    def _record(self, rate, samples, channels, threshold, trigger, before, wait):
        with _errors():
            try:
                return analysis.signals_from_capture(self._device.capture(
                    depth=samples, sample_rate=rate, channels=channels, threshold_v=threshold,
                    trigger={c: TRIGGERS[k] for c, k in trigger.items()} or None, trigger_position=before, trigger_timeout=wait,
                ))
            except ATKError as e:
                if str(e) == "capture cancelled":
                    raise InstrumentError("Capture stopped.") from e
                if trigger and str(e).startswith("incomplete capture: 0/"):
                    raise InstrumentError(f"The trigger did not happen within {wait:g} s.") from e
                raise

    def cancel(self):
        """Stop a capture that runs on another thread."""
        self._device.cancel.set()

    def close(self):
        self._device.close()


def _trigger_sample(signals, trigger, samples, before):
    """The matching edge nearest to where the analyzer was told to put it."""
    at = int(samples * before)
    for c, kind in trigger.items():
        if kind in ("rising", "falling", "edge"):
            s = signals[c]
            e = s.e if kind == "edge" else s.e[s.after_edge_levels() == (kind == "rising")]
            if len(e):
                near = int(e[np.argmin(np.abs(e.astype(np.int64) - at))])
                if abs(near - at) <= _FRAME:
                    return near
    return at


class SimAnalyzer(Analyzer):
    """No hardware: 1 kHz on channel 0 and a serial line at 115200 baud on channel 1."""

    TEXT = b"Hello from BenchBuddy\r\n"

    def __init__(self):
        super().__init__(None)

    def info(self):
        return {"device": NAME, "model": "DL16 (simulated)", "firmware": "none", "hardware": 0, "usb": "none"}

    def _record(self, rate, samples, channels, threshold, trigger, before, wait):
        time.sleep(min(samples / rate, 0.2))
        t = np.arange(1, samples * 2000 // rate + 1, dtype=np.int64) * rate // 2000
        square = analysis.Signal(0, t[t < samples], samples)
        bits, level, edges, n = [b for ch in self.TEXT for b in (0, *((ch >> i) & 1 for i in range(8)), 1)], 1, [], 0
        start = rate // 10_000  # 0.1 ms, and again every 5 ms
        while start < samples:
            for i, bit in enumerate(bits):
                if bit != level:
                    edges.append(start + round(i * rate / 115200))
                    level = bit
            n += 1
            start = rate // 10_000 + n * rate // 200
        serial = analysis.Signal(1, [e for e in edges if e < samples], samples)
        quiet = analysis.Signal(0, [], samples)
        return [square, serial] + [quiet] * 14

    def _stream(self, rate, channels, threshold):
        """The same signals, a quarter of a second at a time."""
        size, at = rate // 4 // 8 * 8, 0
        whole = self._record(rate, size, channels, threshold, {}, 0, 0)  # repeats every 5 ms
        yield 0, whole
        # Like the driver: a piece starts with the level the last one ended with.
        ends = [s.l0 ^ s.nedges & 1 for s in whole]
        later = [analysis.Signal(end, s.e if s.l0 == end else np.concatenate([[0], s.e]), size) for s, end in zip(whole, ends)]
        while True:
            at += size
            yield at, later
            time.sleep(0.05)

    def cancel(self):
        pass

    def close(self):
        pass


def list_connected():
    return [{"device": NAME, "title": TITLE, "usb": f"{d.bus}-{d.address}"} for d in usbtmc.find(protocol.VENDOR_ID, protocol.PRODUCT_ID)]


def open_device(simulate=False):
    if simulate:
        return SimAnalyzer()
    if not list_connected():
        raise DeviceNotFound("No DL16 found on USB. Plug it in.")
    device = _Device(verbose=False)
    with _errors():
        try:
            device.open()
            device.init()
            check_identity(device.identity)  # now with the model's name
        except BaseException:
            device.close()
            raise
    return Analyzer(device)
