"""Serial decoding of scope captures. The lines are computed, with the noise and the points of a real capture."""

import json
import random

import pytest
from serial_line import line

from benchbuddy import cli
from benchbuddy.devices import dm40, uart
from benchbuddy.errors import CompanionError, InstrumentError
from benchbuddy.transports.sim import SimDm40

STEP = 1.8e-5  # what a DM40C gave over Bluetooth at 1 ms/div: 5.8 points for a bit at 9600 baud


def sampled(data, baud=9600, step=STEP, count=979, noise=0.04, begin=-8.8e-3, **how):
    rnd = random.Random(1)
    volts = line(data, baud, **how)
    return begin, step, [volts(begin + i * step) + rnd.uniform(-noise, noise) for i in range(count)]


@pytest.mark.parametrize("data", [b"Hello", bytes([0, 255, 0x55, 0xAA, 1, 128]), b"\x00" * 7])
def test_bytes(data):
    s = uart.decode(*sampled(data), 9600)
    assert bytes(i["value"] for i in s.items) == data
    assert (s.errors, s.cut, s.form) == (0, False, "8N1")
    assert s.items[0]["time_s"] == pytest.approx(0, abs=STEP)
    assert s.items[1]["time_s"] == pytest.approx(10 / 9600, abs=STEP)


@pytest.mark.parametrize("sent,read", [
    (dict(parity="even"), dict(parity="even")), (dict(parity="odd", stop=2), dict(parity="odd", stop=2)),
    (dict(bits=7, parity="even"), dict(bits=7, parity="even")), (dict(invert=True), dict(invert=True)),
    (dict(low=-9, high=9, invert=True), dict(invert=True)), (dict(low=1.2, high=1.8), dict(level=1.5)),
])
def test_formats(sent, read):
    s = uart.decode(*sampled(b"Go!", **sent), 9600, **read)
    assert (s.text, s.errors) == ("Go!", 0)


def test_few_points_for_a_bit_are_enough():
    step = 3.6e-5  # a DM40C over Bluetooth at 2 ms/div: 2.9 points
    assert uart.decode(*sampled(b"Hello", step=step, count=500, begin=-0.005), 9600).text == "Hello"
    with pytest.raises(InstrumentError, match="points for each bit"):
        uart.decode(*sampled(b"Hello"), 115200)


def test_wrong_settings_show():
    assert uart.decode(*sampled(b"Hello there", begin=-0.002), 14400).errors
    assert uart.decode(*sampled(b"abc", parity="even"), 9600, parity="odd").errors == 3


def test_a_message_that_does_not_fit():
    assert uart.decode(*sampled(b"UUUUUUUUUUUUUUU"), 9600).cut  # its end is missing
    assert uart.decode(*sampled(b"UUUUUUU", begin=2.03e-3), 9600).cut  # its beginning is


def test_the_rest_of_a_message_does_not_fit():
    # What a CP2102 sent, a little faster than 115200 baud, and a DM40C captured.
    s = uart.decode(*sampled(b"Hello, DM40C 0.2.0", 115385, 1.8e-6, begin=-8.8e-4), 115200)
    assert (s.text, s.errors, s.cut) == ("Hello, DM4", 0, True)


def test_nothing_there():
    with pytest.raises(InstrumentError, match="stays at 3.3 V"):
        uart.decode(*sampled(b""), 9600, flat=0.3)
    with pytest.raises(InstrumentError, match="stays at"):
        uart.decode(0, STEP, [1.0] * 100, 9600)
    with pytest.raises(InstrumentError, match="level must be"):
        uart.decode(*sampled(b"Hi"), 9600, level=5)


def test_load(tmp_path):
    path = tmp_path / "w.csv"
    path.write_text("# timebase 200 us/div\ntime_s,volts\n-0.001,1\n0,2\n0.001,3\n")
    assert uart.load(path) == (-0.001, 0.001, [1, 2, 3])
    for text in ("", "time_s,volts\n", "0,1\n", "0,1\n0,2\n", "0,1\n1,nan\n"):
        path.write_text(text)
        with pytest.raises(InstrumentError, match="not a scope capture"):
            uart.load(path)
    with pytest.raises(InstrumentError, match="Cannot read"):
        uart.load(tmp_path)


def test_command(tmp_path, capsys, monkeypatch):
    sim = SimDm40(0)
    sim._signal = line(b"Hi\n", 9600)
    sim._scope["TIM:SCAL"] = 1e-3
    monkeypatch.setattr(dm40, "open_device", lambda **k: dm40.Dm40(sim))
    decode = ["dm40", "decode", "--baud", "9600"]
    assert cli.main([*decode, "--wait", "1"]) == 0
    assert capsys.readouterr().out == "3 bytes at 9600 baud, 8N1, level 1.6483 V\nhex   48 69 0a\ntext  Hi.\n"
    assert sim._run is False  # stays stopped, as after a press on Single
    assert cli.main(["dm40", "capture", str(tmp_path / "w.csv")]) == 0
    monkeypatch.setattr(dm40, "open_device", lambda **k: pytest.fail("a file needs no meter"))
    capsys.readouterr()
    assert cli.main([*decode, str(tmp_path / "w.csv"), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["hex"] == "48 69 0a"
    assert cli.main([*decode, str(tmp_path / "w.csv"), "--wait", "1"]) == 1
    assert cli.main([*decode, str(tmp_path / "w.csv"), "--invert"]) == 0
    assert "Note:" in capsys.readouterr().err


def test_a_quiet_line_on_the_scope():
    sim = SimDm40(0)
    sim._signal = lambda t: 3.3 + random.uniform(-0.05, 0.05)
    with pytest.raises(CompanionError, match="nothing to decode"):
        dm40.Dm40(sim).scope.serial(9600)
