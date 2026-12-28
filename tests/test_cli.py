"""The command line, on simulated devices: what people read, what scripts get, and what is wrong usage."""

import json
import sys

import pytest

from benchbuddy import cli
from benchbuddy.devices import DEVICES


@pytest.fixture
def run(capsys):
    def run(*args, code=0):
        assert cli.main([*args]) == code
        return capsys.readouterr()

    return run


def test_list(run, monkeypatch):
    for module in DEVICES.values():
        monkeypatch.setattr(module, "list_connected", lambda: [])
    assert run("list").out == "Nothing found.\n" and json.loads(run("list", "--json").out) == []
    found = [{"device": "dm40", "title": "DM40 multimeter", "usb": "1-2"}]
    monkeypatch.setattr(DEVICES["dm40"], "list_connected", lambda: found)
    assert "(USB 1-2)" in run("list").out and json.loads(run("list", "--json").out) == found


def test_texts_for_people(run, tmp_path):
    assert "DC voltage" in run("dm40", "read", "--sim").out
    assert "firmware" in run("dm40", "info", "--sim").out
    assert run("dm40", "rate", "slow", "--sim").out == "slow\n"
    assert run("dm40", "sensor", "--sim").out == "k\n"
    assert "Vpp" in run("dm40", "scope", "--sim").out
    assert "off" in run("dm40", "gen", "--sim").out.lower()
    assert run("dm40", "scpi", "RATE?", "--sim").out.strip()
    assert "S000.BMP" in run("dm40", "files", "--sim").out
    assert "°C" in run("hp15", "read", "--sim").out
    assert "firmware" in run("dl16", "info", "--sim").out
    out = run("dl16", "capture", str(tmp_path / "a.sr"), "--sim", "--channels", "0-2", "--decode", "uart:rx=1", "--time", "20ms")
    assert "D2" in out.out and "always low" in out.out and "uart RX: Hello" in out.out and "Saved to" in out.err


def test_numbers_for_scripts(run, tmp_path):
    assert json.loads(run("dm40", "rate", "--sim", "--json").out) == {"rate": "medium"}
    assert json.loads(run("dm40", "sensor", "pt100", "--sim", "--json").out) == {"sensor": "pt100"}
    assert json.loads(run("dm40", "limits", "--sim", "--json").out)["limit"] is None
    assert "vpp" in json.loads(run("dm40", "scope", "--sim", "--json").out)["measurements"]
    assert json.loads(run("dm40", "scpi", "RATE?", "--sim", "--json").out)["reply"]
    wave = json.loads(run("dm40", "capture", str(tmp_path / "w.csv"), "--points", "500", "--sim", "--json").out)
    assert wave["points"] == 500 and (tmp_path / "w.csv").exists()
    rec = json.loads(run("dl16", "record", str(tmp_path / "r.sr"), "--sim", "--time", "0.3", "--json").out)
    assert rec["duration_s"] == pytest.approx(0.3) and (tmp_path / "r.sr").exists()


def test_negative_values(run):
    r = json.loads(run("dm40", "limits", "--below", "-500mV", "--above", "-.1", "--sim", "--json").out)
    assert (r["lower"], r["upper"], r["limit"]) == (-0.5, -0.1, "high")
    assert json.loads(run("dm40", "scope", "--level", "-1V", "--sim", "--json").out)["level"] == -1


@pytest.mark.parametrize("args,why", [
    (["dm40", "set", "dcv", "--range", "big"], "--range takes"),
    (["dm40", "capture", "-", "--json"], "needs a file name"),
    (["dm40", "scpi", "*RST"], ""),
    (["dl16", "capture", "a.txt"], "must end in"),
    (["dl16", "record", "taken.sr"], "already exists"),
    (["dm40", "capture", "taken.sr"], "already exists"),
    (["dm40", "log", "taken.sr"], "exists"),
])
def test_errors(run, monkeypatch, tmp_path, args, why):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "taken.sr").write_text("mine")
    out = run(*args, "--sim", code=1)
    text = json.loads(out.out)["message"] if "--json" in args else out.err
    assert why in text and (tmp_path / "taken.sr").read_text() == "mine"


@pytest.mark.parametrize("args", [
    ["dm40", "read", "-n", "0"], ["dm40", "watch", "-i", "-1"], ["dm40", "gen", "--freq", "many"], ["dm40", "sensor", "x"],
    ["hp15", "set", "--soldering", "230"], ["dl16", "capture", "--decode", "morse:rx=1"], ["dm40"], ["nothing"],
])
def test_wrong_usage(args, capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(args)
    assert e.value.code == 2 and "usage" in capsys.readouterr().err


@pytest.mark.parametrize("command,module", [("gui", "benchbuddy.gui"), ("mcp", "benchbuddy.mcp_server")])
def test_missing_packages(run, monkeypatch, command, module):
    monkeypatch.setitem(sys.modules, module, None)
    assert "needs extra packages" in run(command, code=1).err


def test_ctrl_c_is_no_error(run, monkeypatch):
    def stop(*_, **__):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli.dm40, "open_device", stop)
    run("dm40", "watch")
