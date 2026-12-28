"""Recordings: what is written can be read again."""

import numpy as np
import pytest

from benchbuddy import csvlog
from benchbuddy.csvlog import CsvLog
from benchbuddy.devices import dm40, hp15
from benchbuddy.errors import CompanionError
from benchbuddy.transports import sim


def test_a_meter_recording_comes_back(tmp_path):
    meter = dm40.Dm40(sim.SimDm40(0))
    log = CsvLog(tmp_path / "a.csv", dm40.COLUMNS)
    readings = [meter.read(), meter.read()]
    meter.set_function("res")
    readings.append(meter.read())
    for r in readings:
        log.add(r)
    log.close()
    got = csvlog.open_file(tmp_path / "a.csv")
    assert [(s.name, s.unit) for s in got.series] == [("dcv", "V"), ("res", "Ω")]
    assert got.series[0].values[:2].tolist() == [r.value for r in readings[:2]] and np.isnan(got.series[0].values[2])
    assert got.started == readings[0].time.isoformat(timespec="milliseconds") and got.seconds[0] == 0


def test_power_and_hot_plate(tmp_path):
    meter = dm40.Dm40(sim.SimDm40(0))
    meter.set_function("power")
    plate = hp15.Hp15(hp15.SimHp15())
    for name, device, columns in (("p", meter, dm40.columns("power")), ("h", plate, hp15.COLUMNS)):
        log = CsvLog(tmp_path / name, columns)
        log.add(device.read())
        log.close()
    power = {s.name: s.unit for s in csvlog.open_file(tmp_path / "p").series}
    assert power["power"] == "W" and power["voltage_v"] == "V" and power["energy_wh"] == "Wh" and power["energy_time_s"] == "s"
    assert "frequency_hz" not in power  # no value in DC
    plate = {s.name: s.unit for s in csvlog.open_file(tmp_path / "h").series}
    assert plate["temperature"] == plate["target"] == "°C" and plate["heater_w"] == "W"


def test_files_of_the_meter():
    log = csvlog.load(sim._LOG_CSV.decode().splitlines())
    assert [(s.name, s.unit, len(s.values)) for s in log.series] == [("value", "V", 400)] and log.started == ""
    scope = csvlog.load(sim._SCOPE_CSV.decode().splitlines())
    assert [(s.name, s.unit) for s in scope.series] == [("volts", "V")]
    fast = csvlog.load(["t_s,raw,value_V,lost_before", "0.0,5,0.1,0", "0.1,6,0.2,0"])
    assert ("value_V", "V") in [(s.name, s.unit) for s in fast.series]


def test_gaps_and_a_cut_line():
    got = csvlog.load(["time_s,value,unit,flags", "0,1,V,", "1,,V,OL", "2,3,V,", "3,"])
    assert got.seconds.tolist() == [0, 1, 2] and np.isnan(got.series[0].values[1])


@pytest.mark.parametrize("lines,why", [
    ([], "not a recording"), (["a,b", "1,2"], "not a recording"), (["time_s,volts"], "no readings"), (["time_s,volts", "x,1"], "no readings"),
    (["time_s,name", "1,x"], "no readings"), (["# only a comment"], "not a recording"),
])
def test_other_files(lines, why):
    with pytest.raises(CompanionError, match=why):
        csvlog.load(lines)


def test_unreadable(tmp_path):
    with pytest.raises(CompanionError, match="Cannot read"):
        csvlog.open_file(tmp_path / "none.csv")
    (tmp_path / "x.csv").write_bytes(b"\xff\xfe\x00")
    with pytest.raises(CompanionError):
        csvlog.open_file(tmp_path / "x.csv")
