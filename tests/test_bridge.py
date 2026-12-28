"""The program that holds the Bluetooth connection on a Mac. No app is started here."""

import json
import subprocess
from types import SimpleNamespace

import pytest

from benchbuddy import bridge
from benchbuddy.devices import dm40
from benchbuddy.errors import DeviceBusy, DeviceNotFound, TransportError
from benchbuddy.transports import ble, share
from benchbuddy.transports.sim import SimDm40


@pytest.fixture
def clock(monkeypatch):
    now = SimpleNamespace(t=0.0)
    monkeypatch.setattr(bridge.time, "monotonic", lambda: now.t)
    monkeypatch.setattr(bridge.time, "sleep", lambda s: setattr(now, "t", now.t + s))
    return now


@pytest.fixture
def app(monkeypatch, tmp_path, clock):
    """`app.says` is what the started app prints; `app.links` what connecting to it gives."""
    app = SimpleNamespace(says="", links=[], started=[])

    def start(command, check):
        app.started.append(command)
        with open(command[command.index("--stdout") + 1], "w") as f:
            f.write(app.says)

    def link(path):
        if app.links and (found := app.links.pop(0)):
            return found
        raise DeviceBusy("nobody there")

    monkeypatch.setattr(bridge, "APP", tmp_path)
    monkeypatch.setattr(subprocess, "run", start)
    monkeypatch.setattr(share, "SharedLink", link)
    return app


def test_connects_when_the_app_is_ready(app):
    app.links = [None, None, "link"]
    assert bridge.connect("path", "hp15") == "link"
    assert app.started[0][-3:] == ["hp15", "bluetooth-bridge", "--json"]


def test_the_app_says_why_not(app):
    app.says = "a warning\n" + json.dumps({"error": "not_found", "message": "No DM40 found."}) + "\n"
    with pytest.raises(DeviceNotFound, match="No DM40 found"):
        bridge.connect("path")


def test_no_answer_and_no_app(app, monkeypatch, tmp_path):
    with pytest.raises(TransportError, match="asking for permission"):
        bridge.connect("path")
    monkeypatch.setattr(bridge, "APP", tmp_path / "none")
    with pytest.raises(TransportError, match="build_app.sh"):
        bridge.connect("path")


def test_serves_until_nobody_uses_it(clock):
    class Meter:
        alive = True
        in_use = property(lambda self: clock.t < 100)

    bridge.serve(Meter())
    assert 100 + bridge.IDLE - 1 < clock.t < 100 + bridge.IDLE + 1


def test_stops_when_the_meter_is_gone(clock):
    bridge.serve(SimpleNamespace(alive=False, in_use=True))
    assert clock.t == 0


def test_the_way_to_a_bluetooth_meter(monkeypatch):
    def nobody(path):
        raise DeviceBusy("no")

    monkeypatch.setattr(share, "SUPPORTED", True)
    monkeypatch.setattr(share, "SharedLink", lambda path: SimDm40(0))
    assert dm40.open_device(bluetooth=True).shared
    monkeypatch.setattr(share, "SharedLink", nobody)
    monkeypatch.setattr(bridge, "NEEDED", True)
    monkeypatch.setattr(bridge, "connect", lambda path: SimDm40(0))
    assert not dm40.open_device(bluetooth=True).shared
    monkeypatch.setattr(bridge, "NEEDED", False)
    monkeypatch.setattr(ble, "Ble", lambda stop=None: SimDm40(0))
    assert dm40.open_device(bluetooth=True).info()["connection"] == "bluetooth"
