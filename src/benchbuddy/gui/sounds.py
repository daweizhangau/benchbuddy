"""Sounds for the window: short signals, and a constant tone that rises with the temperature.

They are made here. The system's own player plays the signals. The tone is streamed, to
AudioToolbox on a Mac and to pacat or aplay on Linux.
"""

import array
import ctypes
import math
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

import numpy as np
from PySide6.QtCore import QProcess
from PySide6.QtWidgets import QApplication

from . import memory

RATE = 22050
TONES = {  # (Hz, seconds); 0 Hz is a pause
    "hot": ((988, 0.16), (0, 0.08), (988, 0.16), (0, 0.08), (988, 0.3)),
    "target": ((659, 0.14), (880, 0.28)),
    "cool": ((523, 0.18), (392, 0.35)),
}


def write_tone(path, tone):
    samples = array.array("h")
    for hz, seconds in tone:
        n = int(RATE * seconds)
        for i in range(n):
            fade = min(1, i / 200, (n - i) / 200)  # no clicks
            samples.append(int(16000 * fade * math.sin(2 * math.pi * hz * i / RATE)))
    with wave.open(str(path), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(RATE)
        f.writeframes(samples.tobytes())


BLOCK = RATE // 20  # samples made at a time
LOUDEST = 0.3  # of full scale, with the slider at 100; the signals are at 0.5
VOLUME = 20  # until the user chooses
QUIET_FOR = 1.3  # seconds the tone pauses for a signal


def tone_hz(celsius):
    """Two octaves from 25 to 350 °C."""
    return 262 * 4 ** min(1, max(0, (celsius - 25) / 325))


def tone_share(celsius):
    """How much of the chosen volume: nothing at 60 °C, all of it from 250 °C."""
    return min(1, max(0, (celsius - 60) / 190)) ** 0.7


class MacStream:
    """Plays what render(samples) returns, until closed."""

    class Format(ctypes.Structure):
        _fields_ = [("rate", ctypes.c_double)] + [(n, ctypes.c_uint32) for n in (
            "id", "flags", "packet_bytes", "packet_frames", "frame_bytes", "channels", "bits", "reserved")]

    class Buffer(ctypes.Structure):
        _fields_ = [("capacity", ctypes.c_uint32), ("data", ctypes.c_void_p), ("size", ctypes.c_uint32)]

    def __init__(self, render):
        self._lib = lib = ctypes.CDLL("/System/Library/Frameworks/AudioToolbox.framework/AudioToolbox")
        buffer = ctypes.POINTER(self.Buffer)
        filled = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, buffer)
        lib.AudioQueueNewOutput.argtypes = [
            ctypes.POINTER(self.Format), filled, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        lib.AudioQueueAllocateBuffer.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(buffer)]
        lib.AudioQueueEnqueueBuffer.argtypes = [ctypes.c_void_p, buffer, ctypes.c_uint32, ctypes.c_void_p]
        lib.AudioQueueStart.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        lib.AudioQueueDispose.argtypes = [ctypes.c_void_p, ctypes.c_ubyte]
        self._closed = False

        def fill(_, queue, b):
            if not self._closed:
                data = render(BLOCK).tobytes()
                ctypes.memmove(b.contents.data, data, len(data))
                b.contents.size = len(data)
                lib.AudioQueueEnqueueBuffer(queue, b, 0, None)

        self._fill = filled(fill)  # must live as long as the queue
        self._queue = ctypes.c_void_p()
        # Signed 16 bit samples, one channel
        form = self.Format(RATE, int.from_bytes(b"lpcm", "big"), 4 | 8, 2, 1, 2, 1, 16, 0)
        self._check(lib.AudioQueueNewOutput(form, self._fill, None, None, None, 0, self._queue))
        try:
            for _ in range(3):
                b = buffer()
                self._check(lib.AudioQueueAllocateBuffer(self._queue, BLOCK * 2, b))
                fill(None, self._queue, b)
            self._check(lib.AudioQueueStart(self._queue, None))
        except OSError:
            self.close()
            raise

    @staticmethod
    def _check(status):
        if status:
            raise OSError(f"No sound output ({status})")

    def close(self):
        if not self._closed:
            self._closed = True
            self._lib.AudioQueueDispose(self._queue, 1)


class PipeStream:
    """The same through a program that plays raw samples from its input."""

    PLAYERS = {
        "pacat": ("--playback", "--raw", f"--rate={RATE}", "--format=s16le", "--channels=1", "--latency-msec=150"),
        "aplay": ("-q", "-t", "raw", "-f", "S16_LE", "-r", str(RATE), "-c", "1", "--buffer-time=200000"),
    }

    def __init__(self, render, command=None):
        if command is None:
            name = next(filter(shutil.which, self.PLAYERS), None)
            if name is None:
                raise OSError("Neither pacat nor aplay is installed")
            command = (name, *self.PLAYERS[name])
        self._render = render
        self._stop = threading.Event()
        self._player = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, bufsize=0)
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        due = time.monotonic() - 0.15  # that much ahead, not a whole pipe
        try:
            while not self._stop.wait(max(0, due - time.monotonic())):
                self._player.stdin.write(self._render(BLOCK).tobytes())
                due += BLOCK / RATE
        except OSError:
            pass  # the player ended

    def close(self):
        self._stop.set()
        self._player.kill()
        self._thread.join(1)
        self._player.stdin.close()
        self._player.wait()


def open_stream(render):
    return (MacStream if sys.platform == "darwin" else PipeStream)(render)


class Tone:
    """A soft constant tone. Pitch and loudness glide to what was set last."""

    def __init__(self):
        self._hz = self._to_hz = 262.0
        self._level = self._to_level = 0.0
        self._phase = 0.0
        self._quiet_until = 0
        self._stream = None

    def set(self, hz, level):
        """False when it cannot play."""
        self._to_hz, self._to_level = hz, level
        if level and self._stream is None:
            self._hz, self._level = hz, 0.0
            try:
                self._stream = open_stream(self.render)
            except OSError:
                return False
        elif not level:
            self.close()
        return True

    def pause(self):
        self._quiet_until = time.monotonic() + QUIET_FOR

    def close(self):
        stream, self._stream = self._stream, None
        if stream:
            stream.close()

    def render(self, n):
        level = 0 if time.monotonic() < self._quiet_until else self._to_level
        hz = np.linspace(self._hz, self._hz + (self._to_hz - self._hz) * 0.15, n)
        loud = np.linspace(self._level, self._level + (level - self._level) * 0.6, n)
        phase = self._phase + np.cumsum(hz) * 2 * math.pi / RATE
        self._hz, self._level, self._phase = hz[-1], loud[-1], phase[-1] % (2 * math.pi)
        return (32767 * loud * (np.sin(phase) + 0.25 * np.sin(2 * phase)) / 1.25).astype("<i2")


class Sounds:
    """`on` is for everything and starts as True each time, so that no warning stays off unnoticed.

    `volume`, 0 to 100, is the most the constant tone gets, at high temperatures. It is remembered.
    """

    def __init__(self):
        self.on = True
        self.volume = min(100, max(0, int(memory.settings().value("hot_plate/tone_volume", VOLUME))))
        self._tone = Tone()
        self._celsius = None
        self._player = next(filter(None, map(shutil.which, ("afplay", "pw-play", "paplay", "aplay"))), None)
        self._folder = None

    def set_volume(self, volume):
        self.volume = volume
        memory.settings().setValue("hot_plate/tone_volume", volume)
        self.hum(self._celsius)

    def hum(self, celsius):
        """The constant tone for this temperature; None for silence. False when it cannot play."""
        self._celsius = celsius
        level = LOUDEST * (self.volume / 100) ** 2 * tone_share(celsius) if self.on and celsius is not None else 0
        return self._tone.set(tone_hz(celsius or 25), level)

    def mute(self, muted):
        self.on = not muted
        self.hum(self._celsius)

    def close(self):
        self.on = False
        self._tone.close()

    def play(self, name):
        if not self.on:
            return
        self._tone.pause()
        try:
            if self._folder is None:
                self._folder = tempfile.TemporaryDirectory(prefix="benchbuddy-")
            path = Path(self._folder.name) / f"{name}.wav"
            if not path.exists():
                write_tone(path, TONES[name])
            played = self._player and QProcess.startDetached(self._player, [str(path)])
        except OSError:
            played = False
        if not played:
            QApplication.beep()
