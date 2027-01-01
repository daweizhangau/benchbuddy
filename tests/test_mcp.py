import asyncio
import json
import sys

import pytest

pytest.importorskip("mcp")

from mcp import Client, StdioServerParameters  # noqa: E402
from serial_line import line  # noqa: E402

from benchbuddy import mcp_server  # noqa: E402
from benchbuddy.devices import dm40  # noqa: E402
from benchbuddy.transports.sim import SimDm40  # noqa: E402

TOOLS = {
    "list_instruments", "dm40_info", "dm40_read", "dm40_set_function", "dm40_set_rate", "dm40_scope_read",
    "dm40_scope_waveform", "dm40_scope_setup", "dm40_scope_capture", "dm40_generator_read", "dm40_generator_set",
    "dm40_generator_on", "dm40_generator_off", "dl16_info", "dl16_capture", "hp15_read", "hp15_info",
    "hp15_set_preset", "hp15_set_reflow", "dm40_set_limits", "dm40_set_sensor", "dm40_set_power", "dm40_files",
    "dm40_file_save", "dl16_record", "dm40_scope_decode",
}


@pytest.fixture
def sim(monkeypatch):
    """One simulated meter for all calls, so that it remembers its settings."""
    link = SimDm40(0)
    monkeypatch.setattr(dm40, "open_device", lambda **k: dm40.Dm40(link))
    return link


def run(use, server=None):
    async def main():
        async with Client(server or mcp_server.create(simulate=True)) as client:
            return await use(client)

    return asyncio.run(main())


def call(name, /, **arguments):
    r = run(lambda c: c.call_tool(name, arguments))
    text = r.content[0].text
    return (True, text) if r.is_error else (False, r.structured_content)


def ok(name, /, **arguments):
    failed, out = call(name, **arguments)
    assert not failed, out
    return out


def fails(name, /, **arguments):
    failed, out = call(name, **arguments)
    assert failed, out
    return out


def test_tools():
    # A new tool must be added here on purpose: nothing for firmware, calibration, reset, debug or raw SCPI.
    tools = {t.name: t for t in run(lambda c: c.list_tools()).tools}
    assert set(tools) == TOOLS
    assert all(t.description and t.annotations for t in tools.values())
    assert {n for n, t in tools.items() if t.annotations.destructive_hint} == {
        "dm40_generator_set", "dm40_generator_on", "hp15_set_preset", "hp15_set_reflow",
    }


def test_reading_tools_change_nothing(sim):
    for name in ("dm40_info", "dm40_read", "dm40_scope_read", "dm40_scope_waveform", "dm40_generator_read", "dm40_files"):
        ok(name)
    commands = {c.split(" ")[0] for m in sim.sent for c in m.split(";")}
    # The waveform format belongs to the transfer, not to the scope.
    assert {c for c in commands if not c.endswith("?")} == {"WAV:FORM", "WAV:POIN", "*CLS"}


def test_multimeter(sim, tmp_path):
    out = ok("dm40_read", count=3, file=str(tmp_path / "a.csv"))
    assert [r["status"] for r in out["readings"]] == ["ok"] * 3
    assert len((tmp_path / "a.csv").read_text().splitlines()) == 4
    assert ok("dm40_set_function", function="res")["unit"] == "Ω"
    assert ok("dm40_set_function", function="dcv", range=6)["range"] == 6
    assert ok("dm40_set_rate", rate="slow") and ok("dm40_info")["rate"] == "slow"
    assert "refused" in fails("dm40_set_function", function="dcv", range=5000)
    fails("dm40_set_function", function="calibrate")


def test_power(sim, tmp_path):
    assert "power meter" in fails("dm40_set_power", coupling="ac")
    assert ok("dm40_set_function", function="power")["power"]["voltage_v"] == 12
    assert ok("dm40_set_power", coupling="acdc", reset_energy=True)["power"]["coupling"] == "acdc"
    ok("dm40_read", file=str(tmp_path / "p.csv"))
    assert "energy_wh" in (tmp_path / "p.csv").read_text()


def test_limits_and_sensor(sim):
    assert ok("dm40_set_limits", upper=1)["limit"] == "high"
    assert ok("dm40_read")["readings"][0]["limit"] == "high"
    assert ok("dm40_set_limits")["limit"] is None
    assert "below the upper" in fails("dm40_set_limits", lower=2, upper=1)
    ok("dm40_set_sensor", sensor="pt1000")
    assert ok("dm40_set_function", function="temp")["sensor"] == "pt1000"


def test_files_on_the_meter(sim, tmp_path):
    names = [f["name"] for f in ok("dm40_files")["files"]]
    assert "LOGS/LOG001.CSV" in names
    ok("dm40_file_save", name="LOGS/LOG001.CSV", file=str(tmp_path / "l.csv"))
    assert (tmp_path / "l.csv").read_bytes() == sim.csv["LOGS/LOG001.CSV"]
    assert "not a file such as" in fails("dm40_file_save", name="CALIB.BIN", file=str(tmp_path / "c.csv"))
    assert not any("MMEM:DEL" in m for m in sim.sent)


def test_continuous_recording(tmp_path):
    path = tmp_path / "r.sr"
    out = ok("dl16_record", duration_s=0.6, channels="0-1", decode=["uart:rx=1"], file=str(path))
    assert out["duration_s"] == pytest.approx(0.6) and out["channels"]["0"]["frequency_hz"] == pytest.approx(1000)
    assert "problem" not in out and path.exists()
    assert "continuously" in fails("dl16_record", duration_s=1, rate_hz=250_000_000)


def test_read_stops_in_time(sim, monkeypatch):
    monkeypatch.setattr(mcp_server, "MAX_SECONDS", 0.3)
    assert 1 < len(ok("dm40_read", count=100, interval_s=0.1)["readings"]) < 6


def test_files(sim, tmp_path):
    path = tmp_path / "a.csv"
    path.write_text("mine")
    assert "already exists" in fails("dm40_read", file=str(path))
    assert "already exists" in fails("dm40_scope_capture", file=str(path))
    assert path.read_text() == "mine"
    assert "whole path" in fails("dm40_read", file="b.csv")
    assert "must end" in fails("dm40_scope_capture", file=str(tmp_path / "b.txt"))
    assert "Cannot write" in fails("dm40_scope_capture", file=str(tmp_path / "none" / "b.csv"))


def test_scope(sim, tmp_path):
    assert ok("dm40_scope_setup", time_per_div_s=1e-3, slope="falling", action="run")["slope"] == "falling"
    w = ok("dm40_scope_waveform")
    assert len(w["volts"]) == 400 and not w["old"]
    assert ok("dm40_scope_capture", file=str(tmp_path / "w.csv"), points=500)["points"] == 500


def test_generator(sim):
    s = ok("dm40_generator_set", wave="sine", frequency_hz=1000, vpp=1, offset_v="auto")
    assert (s["on"], s["high"]) == (False, 1)
    assert not any("OUTP ON" in m for m in sim.sent)
    assert ok("dm40_generator_on")["on"]
    assert ok("dm40_generator_read")["on"]
    assert not ok("dm40_generator_off")["on"]
    assert "refused" in fails("dm40_generator_set", vpp=5)


def test_analyzer(tmp_path):
    path = tmp_path / "a.sr"
    out = ok("dl16_capture", duration_s=0.02, channels="0-1", trigger=["0=rising"], decode=["uart:rx=1"], file=str(path))
    assert out["channels"]["0"]["frequency_hz"] == pytest.approx(1000) and path.exists()
    assert out["decoded"][0]["text"]["RX"].startswith("Hello from BenchBuddy")
    long = ok("dl16_capture", duration_s=0.2, channels="0-1", decode=["uart:rx=1"])["decoded"][0]
    assert long["items_total"] > len(long["items"]) == mcp_server.MAX_ITEMS
    assert "not a trigger" in fails("dl16_capture", trigger=["99=rising"])
    assert "not recorded" in fails("dl16_capture", channels="0", decode=["uart:rx=1"])
    fails("dl16_capture", rate_hz=500_000_000)


def test_calls_at_the_same_time_take_turns(monkeypatch):
    busy, link = [], SimDm40(0.02)

    class Meter(dm40.Dm40):
        def close(self):
            busy.pop()

    def open_device(**k):
        assert not busy
        busy.append(1)
        return Meter(link)

    monkeypatch.setattr(dm40, "open_device", open_device)

    async def use(c):
        return await asyncio.gather(*(c.call_tool("dm40_read", {}) for _ in range(5)))

    assert not any(r.is_error for r in run(use))


def test_as_an_app_starts_it():
    server = StdioServerParameters(command=sys.executable, args=["-m", "benchbuddy", "mcp", "--sim"])
    r = run(lambda c: c.call_tool("dm40_read", {}), server)
    assert json.loads(r.content[0].text)["readings"][0]["status"] == "ok"


def test_hot_plate():
    assert ok("hp15_read")["mode"] == "heat"
    assert ok("hp15_info")["presets_c"]["T1"] == 220
    assert "not heating" in fails("hp15_set_preset", preset=1, temperature_c=200)
    fails("hp15_set_preset", preset=1, temperature_c=351)


def test_hot_plate_settings(monkeypatch):
    from benchbuddy.devices import hp15

    link = hp15.SimHp15(cold=True)
    monkeypatch.setattr(hp15, "open_device", lambda **k: hp15.Hp15(link))
    assert ok("hp15_set_preset", preset=2, temperature_c=240)["presets_c"]["T2"] == 240
    assert ok("hp15_set_reflow", stage="soldering", time_s=90)["reflow"]["soldering"] == {"temperature_c": 230, "time_s": 90}
    assert "220 to 300" in fails("hp15_set_reflow", stage="soldering", temperature_c=310)


def test_scope_waiting_for_a_trigger(sim):
    assert ok("dm40_scope_read")["measurements"]["vpp"] == 2
    sim.waiting = True
    r = ok("dm40_scope_read")
    assert r["state"] == "WAIT" and set(r["measurements"].values()) == {None}
    assert ok("dm40_scope_waveform")["old"] is True


def test_scope_decode(sim, tmp_path):
    sim._signal = line(b"Hi", 9600)
    ok("dm40_scope_setup", time_per_div_s=1e-3)
    r = ok("dm40_scope_decode", baud=9600, wait_s=1)
    assert (r["hex"], r["text"], r["errors"], r["cut"]) == ("48 69", "Hi", 0, False)
    path = tmp_path / "w.csv"
    ok("dm40_scope_capture", file=str(path), points=1000)
    assert ok("dm40_scope_decode", baud=9600, file=str(path))["text"] == "Hi"
    assert "Cannot read" in fails("dm40_scope_decode", baud=9600, file=str(tmp_path / "none.csv"))
    assert "wait_s" in fails("dm40_scope_decode", baud=9600, file=str(path), wait_s=1)
