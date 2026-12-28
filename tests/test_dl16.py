import json
import threading
import zipfile

import numpy as np
import pytest

from benchbuddy import cli
from benchbuddy.devices import dl16
from benchbuddy.errors import CommandRefused, CompanionError, InstrumentError
from benchbuddy.vendor.atk_dl16 import analysis, driver, protocol
from benchbuddy.vendor.atk_dl16.driver import ATKError


@pytest.fixture
def sim():
    return dl16.SimAnalyzer()


# Safety


@pytest.mark.parametrize("payload", [
    protocol.CMD_PROBE, protocol.CMD_PROBE_7, protocol.CMD_CFG_0, protocol.CMD_CFG_1, protocol.CMD_START, protocol.CMD_START_A,
    protocol.CMD_FPGA, protocol.CMD_STOP, protocol.CMD_TYPE_18, protocol.CMD_PWM0_STOP, protocol.CMD_PWM1_STOP, protocol.CMD_PARAM_EF,
    protocol.CMD_PARAM_C9, protocol.CMD_SAMPLE_RATE, protocol.CMD_TRIGGER_CFG, protocol.capture_params_command(sample_rate=250_000_000),
])
def test_capture_commands_pass(payload):
    dl16.check(payload)


@pytest.mark.parametrize("payload", [
    *(bytes([0x0A, c]).ljust(510, b"\0") for c in (0x80, 0x82, 0x83, 0x84, 0x85, 0x86, 0x88)),  # update and restart
    bytes([0x0A, 0x80]) + b"ATK-LOGIC-ANALYZER", bytes([0x0A, 0x86]).ljust(2048, b"\0"), b"", bytes(2048),
    protocol.pwm_command(0, 1000, 50), protocol.pwm_command(1, 1000, 50), protocol.fpga_command(0x13), protocol.fpga_command(0x99),
])
def test_other_commands_are_refused(payload):
    with pytest.raises(CommandRefused):
        dl16.check(payload)


def test_the_driver_writes_through_the_guard():
    sent = []
    device = dl16._Device(verbose=False)
    device.h = type("Handle", (), {"bulkWrite": lambda self, ep, data, timeout: sent.append(data)})()
    with pytest.raises(CommandRefused):
        device._write(protocol.pwm_command(0, 1000, 50))
    device._write(protocol.CMD_STOP)
    assert sent == [protocol.CMD_STOP]


def test_limits_of_the_standard_model(sim):
    assert max(dl16.RATES) == 250_000_000
    with pytest.raises(ValueError):
        protocol.capture_params_command(sample_rate=500_000_000)
    assert dl16.longest(250_000_000, 16, before=True) * 250e6 * 16 <= 1e9
    with pytest.raises(CompanionError, match="can last"):
        sim.capture(rate=250_000_000, seconds=1)


# Captures


def test_measures(sim):
    rec = sim.capture(rate=1_000_000, seconds=0.02, channels=(0, 1, 5))
    m = rec.summary()
    assert (m["0"]["frequency_hz"], m["0"]["duty_percent"]) == (1000, 50)
    assert m["1"]["frequency_hz"] is None
    assert (m["5"]["edges"], m["5"]["first_level"]) == (0, 0)


@pytest.mark.parametrize("settings", [
    {"rate": 3_000_000}, {"rate": 500_000_000}, {"threshold": 6}, {"before": 101}, {"seconds": 0}, {"seconds": 1000},
    {"channels": (0,), "trigger": {1: "rising"}},
])
def test_bad_settings(sim, settings):
    with pytest.raises(CompanionError):
        sim.capture(**settings)


def test_trigger_sample_is_the_nearest_edge():
    s = [analysis.Signal(0, [900, 1500, 2100], 10_000)]
    assert dl16._trigger_sample(s, {0: "rising"}, 10_000, 0.1) == 900
    assert dl16._trigger_sample(s, {0: "falling"}, 10_000, 0.1) == 1500
    assert dl16._trigger_sample(s, {0: "high"}, 10_000, 0.1) == 1000


@pytest.mark.parametrize("why,trigger,text", [
    ("incomplete capture: 0/16 data frames", {0: "rising"}, "did not happen within 2 s"),
    ("incomplete capture: 0/16 data frames", {}, "incomplete"),
    ("capture cancelled", {}, "stopped"),
])
def test_driver_errors(why, trigger, text):
    class Broken:
        def capture(self, **_):
            raise ATKError(why)

    with pytest.raises(InstrumentError, match=text):
        dl16.Analyzer(Broken()).capture(trigger=trigger, wait=2)


# Recording without an end


def test_pieces_join_without_a_seam(sim):
    rec = sim.record(seconds=1.1, channels=(0, 1))
    assert (rec.samples, rec.seconds, rec.problem) == (1_100_000, 1.1, None)
    square = rec.signals[0]
    assert np.all(np.diff(square.e) == 500)  # also across the borders at 0.25 s
    text = "".join(i["text"] for i in dl16.parse_decoder("uart:rx=1").run(rec))
    assert text == "Hello from BenchBuddy\\r\\n" * 220


def test_stop_keeps_what_was_recorded(sim):
    stop, seen = threading.Event(), []

    def progress(seconds, recording):
        seen.append((seconds, recording().samples))
        if seconds >= 0.5:
            stop.set()

    rec = sim.record(channels=(0,), stop=stop, progress=progress)
    assert seen == [(0.25, 250_000), (0.5, 500_000)] and rec.samples == 500_000


@pytest.mark.parametrize("settings", [
    {"rate": 3_000_000}, {"rate": 25_000_000}, {"threshold": 6}, {"channels": ()}, {"seconds": 0}, {"seconds": 1e6},
])
def test_bad_recordings(sim, settings):
    with pytest.raises(CompanionError):
        sim.record(**settings)


class Rolling:
    """A driver whose stream breaks after `pieces`."""

    def __init__(self, pieces, fpga=222):
        self.identity, self.pieces, self.closed = {"fpga_version": fpga}, pieces, False

    def roll(self, **_):
        try:
            for i in range(self.pieces):
                yield i * 1000, [analysis.Signal(0, [1, 2], 1000)] * 16
            raise ATKError("the analyzer stopped sending data")
        finally:
            self.closed = True


def test_a_failure_keeps_what_came_before():
    device = Rolling(3)
    rec = dl16.Analyzer(device).record()
    assert rec.samples == 3000 and rec.signals[4].e.tolist() == [1, 2, 1001, 1002, 2001, 2002]
    assert "stopped sending" in rec.problem and "stopped sending" in rec.as_dict()["problem"] and device.closed
    with pytest.raises(InstrumentError, match="stopped sending"):
        dl16.Analyzer(Rolling(0)).record()


def test_a_full_memory_ends_the_recording(monkeypatch):
    monkeypatch.setattr(dl16, "_MOST_EDGES", 40)
    device = Rolling(100)
    assert "full" in dl16.Analyzer(device).record().problem and device.closed


def test_ctrl_c_is_no_usb_error():
    device = dl16._Device(verbose=False)

    def interrupted(tv):
        raise driver.usb1.USBErrorInterrupted

    device.ctx = type("Context", (), {"handleEventsTimeout": staticmethod(interrupted)})()
    device._events()


def test_old_firmware_cannot_record():
    with pytest.raises(InstrumentError, match="222 or newer"):
        dl16.Analyzer(Rolling(1, fpga=221)).record()


@pytest.mark.parametrize("identity", [
    {"hw_version": 1}, {"hw_version": 3}, {}, {"hw_version": 2, "model": "DL32"}, {"hw_version": 1, "model": "DL16"},
])
def test_unknown_analyzers_are_refused(identity):
    with pytest.raises(InstrumentError, match="works only with"):
        dl16.check_identity(identity)


@pytest.mark.parametrize("model", [{}, {"model": ""}, {"model": "DL16"}, {"model": "ATK-DL16", "level": 1}])
def test_known_analyzers_pass(model):
    dl16.check_identity({"hw_version": 2} | model)


def test_an_unknown_analyzer_gets_nothing_but_the_question(monkeypatch):
    device, sent = dl16._Device(verbose=False), []
    reply = bytes([0x0A, 0x81, 1, 0x61, 1, 9, 1, 0, 0])  # hardware 1
    device.h = type("Handle", (), {"bulkWrite": lambda self, ep, data, timeout: sent.append(data)})()
    monkeypatch.setattr(device, "_flush_stream", lambda: False)
    monkeypatch.setattr(device, "_drain", lambda *a, **k: [reply] if sent else [])
    with pytest.raises(InstrumentError, match="hardware 1"):
        device.boot()
    assert sent == [protocol.CMD_PROBE]


# Files


def test_sr_holds_every_sample(sim, tmp_path):
    rec = sim.capture(rate=1_000_000, seconds=0.02, channels=(0, 1, 9))
    rec.save(tmp_path / "a.sr")
    with zipfile.ZipFile(tmp_path / "a.sr") as z:
        data = np.frombuffer(z.read("logic-1-1"), "u1")
        meta = z.read("metadata").decode()
    assert "total probes=3" in meta and "probe3=D9" in meta and "samplerate=1 MHz" in meta
    assert len(data) == rec.samples
    for i, s in enumerate(rec.signals.values()):
        assert np.array_equal(data >> i & 1, s.to_bits())


def test_levels_in_pieces():
    s = analysis.Signal(1, [3, 8, 9, 16], 20)
    pieces = [dl16._levels(s, a, min(a + 4, 20)) for a in range(0, 20, 4)]
    assert np.array_equal(np.concatenate(pieces), s.to_bits())


def test_vcd_keeps_time_at_the_top_rate(sim, tmp_path):
    rec = sim.capture(rate=250_000_000, seconds=0.002, channels=(0,))
    rec.save(tmp_path / "a.vcd")
    lines = (tmp_path / "a.vcd").read_text().splitlines()
    assert lines[lines.index("1!") - 1] == "#500000"  # ns: the 1 kHz square first rises after 0.5 ms


def test_csv(sim, tmp_path):
    sim.capture(rate=1_000_000, seconds=0.001, channels=(0, 2)).save(tmp_path / "a.csv")
    assert (tmp_path / "a.csv").read_text() == "time_s,D0,D2\n0.000000000,0,0\n0.000500000,1,0\n"


def test_save_does_not_overwrite(sim, tmp_path):
    rec = sim.capture(seconds=0.001)
    (tmp_path / "a.sr").write_text("mine")
    with pytest.raises(CompanionError, match="already exists"):
        rec.save(tmp_path / "a.sr")
    with pytest.raises(CompanionError, match="must end in"):
        rec.save(tmp_path / "a.txt")
    assert (tmp_path / "a.sr").read_text() == "mine"


# Text settings and decoders


def test_parsing():
    assert dl16.parse_channels("0-2, 8") == (0, 1, 2, 8)
    assert dl16.parse_trigger("15=low") == (15, "low")


@pytest.mark.parametrize("parse,text", [
    (dl16.parse_channels, "16"), (dl16.parse_channels, "3-1"), (dl16.parse_channels, ""), (dl16.parse_trigger, "1"),
    (dl16.parse_trigger, "16=rising"), (dl16.parse_decoder, "can:rx=1"), (dl16.parse_decoder, "uart"), (dl16.parse_decoder, "uart:rx=16"),
    (dl16.parse_decoder, "uart:rx=1,baud=0"), (dl16.parse_decoder, "i2c:scl=1"), (dl16.parse_decoder, "spi:clk=1"),
])
def test_bad_text(parse, text):
    with pytest.raises(ValueError):
        parse(text)


def bits(levels, first=0):
    """A signal from a string of levels, 10 samples each."""
    edges = [i * 10 for i in range(1, len(levels)) if levels[i] != levels[i - 1]]
    return analysis.Signal(int(levels[0]), edges, len(levels) * 10)


def recording(**signals):
    pins = {int(k[1:]): bits(v) for k, v in signals.items()}
    n = next(iter(pins.values())).n
    return dl16.Recording(1_000_000, n, tuple(pins), pins, None)


def test_uart(sim):
    rec = sim.capture(seconds=0.004)
    assert "".join(i["text"] for i in dl16.parse_decoder("uart:rx=1").run(rec)) == "Hello from BenchBuddy\\r\\n"
    with pytest.raises(CompanionError, match="not recorded"):
        dl16.parse_decoder("uart:rx=2").run(sim.capture(seconds=0.004, channels=(0, 1)))


def test_spi():
    byte = "10100101"
    clk = "00" + "01" * 8 + "00"
    data = "00" + "".join(b * 2 for b in byte) + "00"
    items = dl16.parse_decoder("spi:clk=0,mosi=1").run(recording(c0=clk, c1=data))
    assert [(i["line"], i["value"]) for i in items] == [("MOSI", 0xA5)]


def test_i2c():
    scl, sda = "11", "10"  # start
    for b in "10100000" + "0":  # address 0x50, write, acknowledged
        scl += "010"
        sda += b * 3
    scl, sda = scl + "011", sda + "001"  # stop
    items = dl16.parse_decoder("i2c:scl=0,sda=1").run(recording(c0=scl, c1=sda))
    assert [i["text"] for i in items] == ["S", "W 50", "P"]


# Command line


def test_cli_json(capsys, tmp_path):
    path = str(tmp_path / "x.sr")
    assert cli.main(["dl16", "capture", path, "--sim", "--json", "--time", "5ms", "--channels", "0-1", "--decode", "uart:rx=1"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["file"] == path and list(out["channels"]) == ["0", "1"] and out["decoded"][0]["items"][0]["text"] == "H"
    assert cli.main(["dl16", "capture", path, "--sim", "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["error"] == "error"


def test_cli_text(capsys):
    assert cli.main(["dl16", "capture", "--sim", "--time", "5ms"]) == 0
    assert "1.0000 kHz" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        cli.main(["dl16", "capture", "--sim", "--trigger", "99=rising"])
