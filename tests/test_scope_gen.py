import json
import math

import pytest

from benchbuddy import cli
from benchbuddy.devices import dm40
from benchbuddy.devices import dm40_scope as ds
from benchbuddy.errors import CommandRefused, InstrumentError
from benchbuddy.transports.sim import SimDm40


@pytest.fixture
def meter():
    return dm40.Dm40(SimDm40(0))


@pytest.mark.parametrize("text,value", [
    ("0.5", 0.5), ("500us", 5e-4), ("1ms", 1e-3), ("20m", 0.02), ("2MHz", 2e6), ("2.5k", 2500), ("1e-3", 1e-3),
    ("3 Vpp", 3), ("-1.5V", -1.5), ("50%", 50), ("500 mV/div", 0.5), ("10 µs", 1e-5),
])
def test_quantity(text, value):
    assert ds.quantity(text) == pytest.approx(value)


@pytest.mark.parametrize("text", ["", "abc", "1x", "nan", "inf", "1..2", "5g", "--1"])
def test_quantity_wrong(text):
    with pytest.raises(ValueError):
        ds.quantity(text)


def test_block():
    assert ds.block(b"#3003;\n#") == b";\n#"
    for bad in (b"", b"#", b"#0", b"#10", b"#15abc", b"13abc", b"#13abcd"):
        if bad == b"#10":
            assert ds.block(bad) == b""
            continue
        with pytest.raises(InstrumentError):
            ds.block(bad)


def test_decode_real_reply():
    # As the DM40C sent it with nothing connected.
    w = ds.decode("AUTO", "0,0,400,1,+5.000000E-06,-9.999999E-04,0,+3.703307E-02,-4.720410E+00,0", b"|" * 400)
    assert w.volts[0] == pytest.approx(-0.1283, abs=1e-3)
    assert w.times[200] == pytest.approx(0, abs=1e-9)
    assert not w.clipped
    assert ds.decode("TD", "0,0,2,1,1,0,0,1,0,0", b"\x00\x05").clipped
    with pytest.raises(InstrumentError):
        ds.decode("TD", "0,0,3,1,1,0,0,1,0,0", b"\x00\x05")


def test_screen_and_capture(meter):
    w = meter.scope.screen()
    assert len(w.volts) == 400 and max(w.volts) == pytest.approx(1, abs=0.05)
    full = meter.scope.capture()
    assert len(full.volts) == 44032 and max(full.volts) == pytest.approx(1, abs=0.02)
    assert meter.scope.settings()["state"] == "TD"  # running again
    assert len(meter.scope.capture(points=1000).volts) == 1000
    meter.scope.stop()
    meter.scope.capture()
    assert meter.scope.settings()["state"] == "STOP"  # stays stopped


def test_scope_settings(meter):
    meter.scope.set(time=3e-4, volts=0.5, coupling="ac", slope="falling", sweep="normal", source="gen", level=-0.2, offset=1)
    s = meter.scope.settings()
    assert s["time"] == pytest.approx(5e-4)
    assert (s["volts"], s["coupling"], s["slope"], s["sweep"], s["source"], s["level"]) == (0.5, "ac", "falling", "normal", "gen", -0.2)
    with pytest.raises(InstrumentError):
        meter.scope.set(level=math.nan)


def test_generator(meter):
    s = meter.generator.set(wave="sine", frequency=1000, vpp=1, offset=1.5)
    assert (s.on, s.low, s.high) == (False, 1.0, 2.0)  # settings alone never switch it on
    assert meter.generator.set(vpp=2).low == pytest.approx(0.5)  # keeps its centre
    assert meter.generator.set(offset="auto").low == 0
    assert meter.generator.set(vpp=1).high == 1  # still from 0 V up
    assert meter.generator.set(on=True).on
    assert not meter.generator.set(on=False).on


@pytest.mark.parametrize("change", [
    dict(wave="sine", frequency=60e3), dict(frequency=0), dict(frequency=2e7), dict(frequency=math.nan), dict(vpp=3.1),
    dict(vpp=-1), dict(vpp=math.nan), dict(vpp=2, offset=0.5), dict(vpp=2, offset=2.5), dict(duty=101),
    dict(vpp=1, frequency=1e6), dict(offset=math.nan),
])
def test_generator_refuses(meter, change):
    before = meter.generator.state()
    with pytest.raises(CommandRefused):
        meter.generator.set(**change, on=True)
    assert meter.generator.state() == before


def test_fast_square_level_is_never_a_surprise(meter):
    meter.generator.set(vpp=1, on=True)
    with pytest.raises(CommandRefused, match="0 to 3 V"):
        meter.generator.set(frequency=1e6)
    s = meter.generator.set(frequency=1e6, vpp=3)
    assert (s.low, s.high) == (0, 3)
    with pytest.raises(CommandRefused):
        meter.generator.set(wave="sine")  # 1 MHz is too fast for a sine


def test_remembered_fast_frequency():
    # A sine shows 50 kHz while the meter still remembers 2 MHz: a square must not jump to it.
    sim = SimDm40(0)
    m = dm40.Dm40(sim)
    m.generator.set(wave="sine", frequency=50e3, vpp=1)
    sim.sent.clear()
    m.generator.set(wave="square")
    sent = " ".join(sim.sent)
    assert sent.index("SOUR:FREQ 50000") < sent.index("SOUR:FUNC SQU")


def test_cli(tmp_path, capsys):
    file = tmp_path / "w.csv"
    assert cli.main(["dm40", "capture", str(file), "--sim", "--json", "--points", "500"]) == 0
    assert json.loads(capsys.readouterr().out)["points"] == 500
    assert len(file.read_text().splitlines()) == 501
    assert cli.main(["dm40", "capture", str(file), "--sim"]) == 1
    assert cli.main(["dm40", "scope", "--time", "1ms", "--sim", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["time"] == pytest.approx(1e-3)
    assert cli.main(["dm40", "gen", "on", "--wave", "sine", "--freq", "1k", "--vpp", "1", "--sim", "--json"]) == 0
    s = json.loads(capsys.readouterr().out)
    assert (s["on"], s["high"]) == (True, 1)
    with pytest.raises(SystemExit):
        cli.main(["dm40", "gen", "--freq", "fast", "--sim"])


def test_auto_needs_the_scope_page(monkeypatch):
    monkeypatch.setattr(ds.time, "sleep", lambda s: None)
    sim = SimDm40(0)
    m = dm40.Dm40(sim)
    m.scope.auto()
    assert m.scope.settings()["volts"] == 0.5
    for sim.page in ("Multimeter", "DMM + Scope", "Settings"):
        sim.sent.clear()
        with pytest.raises(InstrumentError, match="Oscilloscope page"):
            m.scope.auto()
        assert not any("KEY" in x for x in sim.sent)


def test_old_measurements_are_left_out(meter, capsys, monkeypatch):
    sim = SimDm40(0)
    m = dm40.Dm40(sim)
    assert m.scope.read()[1] == {"vpp": 2, "mean": 0, "rms": pytest.approx(0.7071, abs=1e-3), "frequency": 1000}
    assert not m.scope.screen().old
    sim.waiting = True
    s, values = m.scope.read()
    assert s["state"] == "WAIT" and set(values.values()) == {None}
    assert m.scope.screen().old
    # In one message, with the state first: a capture in between cannot make an old value look new.
    asked = next(x for x in sim.sent if "SCOP:MEAS" in x)
    assert asked.index("TRIG:STAT?") < asked.index("SCOP:MEAS") and len(asked) <= 256
    monkeypatch.setattr(dm40, "open_device", lambda **k: m)
    assert cli.main(["dm40", "scope"]) == 0
    out = capsys.readouterr().out
    assert "No measurements until it triggers" in out and "Vpp" not in out
    m.scope.stop()  # the capture it stops with is new
    assert m.scope.read()[1]["vpp"] == 2


@pytest.mark.parametrize("vpp,volts,frequency", [
    (0.1, 1, None), (0.29, 1, None), (0.31, 1, 1000), (0.1, 0.1, 1000),
    (0.002, 0.002, None), (0.004, 0.002, 1000),  # below 10 mV/div the picture is only magnified
    (9.9e37, 1, 1000),  # larger than the screen
])
def test_no_frequency_from_noise(vpp, volts, frequency):
    sim = SimDm40(0)
    sim.measured["VPP"], sim._scope["CHAN1:SCAL"] = vpp, volts
    m = dm40.Dm40(sim).scope.read()[1]
    assert m["frequency"] == frequency and m["mean"] == 0 and m["rms"]
