"""Bytes of a serial line (UART) from voltages, such as an oscilloscope capture."""

import csv
import math
from dataclasses import dataclass

import numpy as np

from ..errors import InstrumentError
from ..vendor.atk_dl16 import analysis

PARITIES = {"none": "N", "even": "E", "odd": "O"}
MIN_POINTS = 2.8  # for each bit
FINE = 16  # edges are placed this much finer than the points


@dataclass(frozen=True)
class Serial:
    baud: int
    form: str  # such as 8N1
    level: float  # V, above it the line counts as high
    items: list  # {time_s, value, error}, in order of time
    cut: bool  # the capture seems to begin or end within a message

    @property
    def errors(self):
        return sum(bool(i["error"]) for i in self.items)

    @property
    def hex(self):
        return " ".join(f"{i['value']:02x}" for i in self.items)

    @property
    def text(self):
        return "".join(chr(i["value"]) if 32 <= i["value"] < 127 else "." for i in self.items)

    def as_dict(self):
        return {
            "baud": self.baud, "format": self.form, "level_v": round(self.level, 4), "count": len(self.items),
            "errors": self.errors, "cut": self.cut, "hex": self.hex, "text": self.text, "items": self.items,
        }


def load(path):
    """(start, step, volts) of a CSV file with time and volts, from `capture` or from the meter itself."""
    rows = []
    try:
        with open(path, newline="", encoding="utf-8", errors="replace") as f:
            for row in csv.reader(f):
                try:
                    rows.append((float(row[0]), float(row[1])))
                except (ValueError, IndexError):
                    continue  # headings and notes
    except (OSError, csv.Error) as e:
        raise InstrumentError(f"Cannot read {path}: {getattr(e, 'strerror', None) or e}.") from None
    step = (rows[-1][0] - rows[0][0]) / (len(rows) - 1) if len(rows) > 1 else 0
    if not (step > 0 and np.isfinite(rows).all()):
        raise InstrumentError(f"{path} is not a scope capture: it needs a column of times and one of volts.")
    return rows[0][0], step, [v for _, v in rows]


def _edges(volts, level, margin):
    """(high at the start, places where the line crosses the level). Smaller wiggles than the margin do not count."""
    sure = np.nonzero(np.abs(volts - level) > margin)[0]
    if not len(sure):
        return False, []
    high = volts[sure] > level
    places = []
    for k in np.nonzero(high[1:] != high[:-1])[0]:
        part = volts[sure[k] : sure[k + 1] + 1] - level
        i = np.nonzero((part > 0) == high[k])[0][-1]  # the last point on the old side
        places.append(sure[k] + i + part[i] / (part[i] - part[i + 1]))
    return bool(high[0]), places


def decode(start, step, volts, baud, bits=8, parity="none", stop=1, invert=False, level=None, flat=0.0):
    """The bytes on a line that rests high, or low with `invert`.

    `level` is by default the middle between the lowest and highest voltage. A
    change of `flat` volts or less is no signal.
    """
    v = np.asarray(volts, float)
    if 1 / baud < MIN_POINTS * step:
        raise InstrumentError(
            f"The capture has only {1 / baud / step:.2g} points for each bit at {baud} baud, and needs {MIN_POINTS}. "
            "Use less time per division; over USB a capture has more points."
        )
    low, high = float(v.min()), float(v.max())
    if high - low <= flat or high == low:
        raise InstrumentError(
            f"The line stays at {v.mean():.3g} V in this capture, so there is nothing to decode. "
            "To catch a message, wait for a trigger, with the trigger level between low and high."
        )
    if level is None:
        level = (low + high) / 2
    elif not (math.isfinite(level) and low < level < high):
        raise InstrumentError(f"The level must be between {low:.3g} and {high:.3g} V, where the signal is.")
    first, places = _edges(v, level, 0.1 * (high - low))
    line = analysis.Signal(first, np.round(np.array(places) * FINE), len(v) * FINE)
    found = analysis.decode_uart(line, FINE / step, baud, bits, parity, stop, invert)
    char = (1 + bits + (parity != "none") + stop) / baud / step * FINE  # one character, in parts of a point
    begins = line.e[line.after_edge_levels() == int(invert)]
    # The next character can begin a little early: no clock is exact. Within a
    # character the line never leaves rest this late.
    end = found[-1]["e"] - FINE / step / baud / 2 if found else 0
    return Serial(
        baud, f"{bits}{PARITIES[parity]}{stop}", float(level),
        [{"time_s": float(f"{start + a['s'] / FINE * step:.7g}"), "value": a["val"], "error": a.get("err")} for a in found],
        cut=first == invert or bool(len(begins)) and bool(begins[0] < 0.9 * char or begins[-1] >= end),
    )
