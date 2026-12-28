"""Recordings as CSV files: writing them reading by reading, and loading them again."""

import csv
from dataclasses import dataclass

import numpy as np

from .errors import CompanionError


class CsvLog:
    def __init__(self, path, columns):
        self._file = open(path, "x", newline="", encoding="utf-8")  # never overwrites
        self._writer = csv.writer(self._file)
        self._writer.writerow(columns)
        self._file.flush()
        self._width = len(columns) - 2
        self._start = None
        self.rows = 0

    def add(self, r):
        self._start = self._start or r.time
        self._writer.writerow([
            r.time.isoformat(timespec="milliseconds"),
            f"{(r.time - self._start).total_seconds():.3f}",
            *r.csv_row()[: self._width],
        ])
        self._file.flush()
        self.rows += 1

    def close(self):
        self._file.close()


# Reading a recording again


@dataclass(frozen=True)
class Series:
    name: str
    unit: str
    values: np.ndarray  # NaN where there is no value


@dataclass(frozen=True)
class Recorded:
    seconds: np.ndarray
    series: list
    started: str  # as in the file; empty if it does not say


_TIMES = ("elapsed_s", "time_s", "t_s")
_UNITS = {"volts": "V", "amperes": "A", "_w": "W", "_va": "VA", "_var": "var", "_v": "V", "_a": "A", "_hz": "Hz", "_wh": "Wh", "_vah": "VAh", "_s": "s"}
_MOST_ROWS = 5_000_000


def _numbers(texts):
    """The column as numbers, NaN for blanks, or None if it holds words or nothing."""
    try:
        values = np.array([float(t) if t else np.nan for t in texts])
    except ValueError:
        return None
    return None if np.isnan(values).all() else values


def _unit(name):
    if name.startswith("value_"):  # a fast recording of the meter
        return name[6:]
    return next((u for end, u in sorted(_UNITS.items(), key=lambda x: -len(x[0])) if name.endswith(end)), "")


def load(lines):
    """Read a CSV of BenchBuddy or of the meter from its lines. Raises CompanionError if it is another."""
    rows = csv.reader(line for line in lines if not line.startswith("#"))
    try:
        names = next(rows, [])
        clock = next((n for n in _TIMES if n in names), None)
        if clock is None:
            raise CompanionError("This is not a recording of BenchBuddy or of the meter: it has no column with seconds.")
        table = []
        for row in rows:
            if len(row) == len(names):  # the last line may be cut short
                table.append(row)
            if len(table) > _MOST_ROWS:
                raise CompanionError("This recording is too long to show here.")
    except (csv.Error, UnicodeDecodeError) as e:
        raise CompanionError(f"This is not a CSV file that can be read ({e}).") from None
    columns = dict(zip(names, zip(*table))) if table else {}
    seconds = _numbers(columns.get(clock, ()))
    if seconds is None:
        raise CompanionError("This recording holds no readings.")
    units, series = columns.get("unit", ("",) * len(seconds)), []
    for name in names:
        if name in (clock, "time", "function", "unit", "range"):
            continue
        values = _numbers(columns[name])
        if values is None:
            continue
        if name not in ("value", "temperature", "target"):
            series.append(Series(name, _unit(name), values))
            continue
        # The function or the unit can change on the way: one line for each.
        kinds = np.array([f"{f}\0{u}" for f, u in zip(columns.get("function", (name,) * len(units)), units)])
        for kind in dict.fromkeys(kinds.tolist()):
            part = np.where(kinds == kind, values, np.nan)
            if not np.isnan(part).all():
                series.append(Series(*kind.split("\0"), part))
    if not series:
        raise CompanionError("This recording holds no readings.")
    return Recorded(seconds, series, columns["time"][0] if "time" in columns else "")


def open_file(path):
    try:
        with open(path, newline="", encoding="utf-8") as f:
            return load(f)
    except OSError as e:
        raise CompanionError(f"Cannot read {path}: {e.strerror}.") from None
