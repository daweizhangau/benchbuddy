"""Power meter, sensors and limits."""

import json

import pytest

from benchbuddy import cli
from benchbuddy.devices import dm40
from benchbuddy.errors import InstrumentError
from benchbuddy.transports.sim import SimDm40


@pytest.fixture
def meter():
    return dm40.Dm40(SimDm40(0))


# Power


def test_power_values(meter):
    assert meter.read().power is None and "power" not in meter.read().as_dict()
    meter.set_function("power")
    p = meter.read().power
    assert (p["voltage_v"], p["burden_v"], p["coupling"]) == (12, 0.035, "dc")
    assert p["power_factor"] == 1 and p["frequency_hz"] is None  # as a real meter answers in DC
    assert list(p) == [*dm40.POWER, "coupling"]


def test_power_reply():
    reply = "+1E+00,+2E+00,+1.7E+00,+5E-01,+4E+00,+5E-01,+5E+01,+3E-03,+7.2E+03,+1E-02,+2E-02,+6E-03,+9.9E+37"
    p = dm40.parse_power(reply)
    assert (p["apparent_va"], p["power_factor"], p["energy_wh"], p["energy_time_s"], p["burden_v"]) == (2, 0.5, 0.003, 7200, None)
    text = dm40.power_text(p | {"coupling": "acdc"})
    assert (text["Counted for"], text["Power factor"], text["Coupling"]) == ("2:00:00", "0.500", "AC+DC")
    with pytest.raises(InstrumentError):
        dm40.parse_power("+1E+00,+2E+00")


def test_a_real_power_reply():
    """A DM40C with 5 V over a resistor of 1 kΩ. The meter's own 47.5 Ω takes the burden voltage."""
    p = dm40.parse_power(
        "+2.375594E-02,+2.375594E-02,+0.000000E+00,+1.000000E+00,+5.010658E+00,+4.741081E-03,+9.91000000E+37,"
        "+4.761396E-04,+4.550000E+02,+5.010658E+00,+4.741081E-03,+4.761396E-04,+2.252014E-01"
    )
    assert p["real_w"] == pytest.approx(p["voltage_v"] * p["current_a"], rel=1e-5) and p["frequency_hz"] is None
    assert p["burden_v"] / p["current_a"] == pytest.approx(47.5, rel=1e-4)


def test_power_settings(meter):
    with pytest.raises(InstrumentError, match="Choose Power"):
        meter.set_power("ac")
    meter.set_function("power")
    meter.set_power("ac", reset_energy=True)
    assert meter.read().power["coupling"] == "ac"
    assert "POW:ENER:RES" in "".join(meter._transport.sent)


def test_function_changed_on_the_meter_between_the_two_questions(meter):
    meter.set_function("power")
    link, ask = meter._transport, meter._transport.query_bytes

    def query(message, timeout=8.0):
        if message.startswith("FETC"):
            link._func = "VOLT"
        return ask(message, timeout)

    link.query_bytes = query
    assert meter.read().power is None


def test_power_log(tmp_path, capsys, monkeypatch):
    link = SimDm40(0)
    monkeypatch.setattr(dm40, "open_device", lambda **k: dm40.Dm40(link))
    assert cli.main(["dm40", "power"]) == 1
    assert "set power" in capsys.readouterr().err
    assert cli.main(["dm40", "set", "power"]) == 0
    assert cli.main(["dm40", "log", str(tmp_path / "p.csv"), "-n", "2"]) == 0
    head, row, _ = (tmp_path / "p.csv").read_text().splitlines()
    values = dict(zip(head.split(","), row.split(",")))
    assert (values["voltage_v"], values["frequency_hz"], values["unit"]) == ("12.0", "", "W")
    capsys.readouterr()
    assert cli.main(["dm40", "power", "--coupling", "dc", "--reset-energy"]) == 0
    assert "Voltage         12.000 V" in capsys.readouterr().out


def test_other_logs_keep_their_columns(tmp_path):
    assert cli.main(["dm40", "log", str(tmp_path / "v.csv"), "--sim", "-n", "1"]) == 0
    head, row = (tmp_path / "v.csv").read_text().splitlines()
    assert head.split(",") == dm40.COLUMNS and len(row.split(",")) == len(dm40.COLUMNS)


# Limits and sensors


@pytest.mark.parametrize("lower,upper,state", [(None, None, None), (3, 4, "ok"), (4, None, "low"), (None, 3, "high"), (4, 5, "low")])
def test_limits(meter, lower, upper, state):
    meter.set_limits(lower, upper)
    r = meter.read()
    assert (r.lower, r.upper, r.limit) == (lower, upper, state)


def test_limits_belong_to_one_function(meter):
    meter.set_limits(upper=1)
    meter.set_function("res")
    assert meter.read().limit is None
    meter.set_limits(-1.5e-3, 1e6)
    assert meter.read().lower == -0.0015
    meter.set_limits()
    assert meter.read().limits_text == "No limits for Resistance"


@pytest.mark.parametrize("lower,upper", [(2, 1), (1, 1), (float("nan"), None), (None, float("inf"))])
def test_bad_limits(meter, lower, upper):
    with pytest.raises(InstrumentError):
        meter.set_limits(lower, upper)
    assert meter.read().limit is None


def test_overload_is_above_a_limit():
    reply = '"RES +6.000000E+01,+1.0E-03";NONE;C;0;1;1;1;1;TCK;1;+9.9E+37;+5.0E+01;+9.9E+37'
    assert dm40.parse_reading(reply, None).limit == "high"


def test_sensors(meter):
    assert meter.sensor() == "k"
    for key in dm40.SENSORS:
        meter.set_sensor(key)
        assert meter.sensor() == key
    assert meter.read().sensor is None
    meter.set_function("temp")
    assert meter.read().as_dict()["sensor"] == "ntc-user"


def test_cli_limits_and_relative(capsys):
    assert cli.main(["dm40", "limits", "--sim", "--above", "500mV"]) == 0
    assert "too high" in capsys.readouterr().out
    assert cli.main(["dm40", "limits", "--sim", "--off", "--above", "1"]) == 1
    capsys.readouterr()
    assert cli.main(["dm40", "watch", "--sim", "--json", "--relative", "-n", "2"]) == 0
    first, second = map(json.loads, capsys.readouterr().out.splitlines())
    assert first["relative"] == 0 and second["relative"] == pytest.approx(second["value"] - first["value"])
