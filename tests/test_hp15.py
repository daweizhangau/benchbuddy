import csv
import json
from types import SimpleNamespace

import bleak
import pytest

from benchbuddy import cli
from benchbuddy.devices import hp15
from benchbuddy.errors import CommandRefused, InstrumentError, TransportError
from benchbuddy.transports import ble, share

# What a real HP15 answered on its main page, cold.
REPLIES = {
    "afffff000053": "dfffff0002070218",
    "af07020a003e": "df07020a0a200064ca1900960050" "00b7",
    "af0702040044": "df07020406dc00fa002c010b",
    "af0702070041": "df0702070a9650b450e60078322c0160",
    # Not recorded from a plate: made from the published description of the message.
    "af0702020046": "df070202030a0c0bf2",
}


class FakePlate:
    replies = REPLIES
    noise = b""

    def __init__(self, device, disconnected_callback):
        self.is_connected = False
        self.services = SimpleNamespace(get_characteristic=self._characteristic)
        self.sent = []
        FakePlate.last = self

    def _characteristic(self, uuid):
        assert uuid == ble.uuid("fff1")
        return SimpleNamespace(max_write_without_response_size=20)

    async def connect(self):
        self.is_connected = True

    async def disconnect(self):
        self.is_connected = False

    async def start_notify(self, uuid, callback):
        assert uuid == ble.uuid("fff2")
        self._send = callback

    async def write_gatt_char(self, _, data, response):
        self.sent.append(data.hex())
        reply = self.noise + bytes.fromhex(self.replies[data.hex()])
        self._send(None, bytearray(reply[:7]))
        self._send(None, bytearray(reply[7:]))


@pytest.fixture
def radio(monkeypatch, tmp_path):
    async def find(match, timeout):
        assert match(SimpleNamespace(name="HP15"), SimpleNamespace(local_name=None))
        assert not match(SimpleNamespace(name="DM40C"), SimpleNamespace(local_name=None))
        return SimpleNamespace(name="HP15")

    monkeypatch.setenv("BENCHBUDDY_DIR", str(tmp_path))
    monkeypatch.setattr(hp15.bridge, "NEEDED", False)
    monkeypatch.setattr(share, "SUPPORTED", False)
    monkeypatch.setattr(bleak.BleakScanner, "find_device_by_filter", find)
    monkeypatch.setattr(bleak, "BleakClient", FakePlate)


@pytest.mark.parametrize("noise", [b"", b"\x00\xdf\x01", bytes.fromhex(REPLIES["af0702040044"])])
def test_reads_a_real_plate(radio, monkeypatch, noise):
    monkeypatch.setattr(FakePlate, "noise", noise)
    plate = hp15.open_device()
    s = plate.read()
    assert (s.temperature, s.unit, s.mode, s.target, s.stage) == (32, "°C", "main", None, None)
    assert (s.heater_w, s.input_v, s.supply_w, s.fan, s.hot) == (0, 20.2, 100, False, False)
    info = plate.info()
    assert info["presets_c"] == {"T1": 220, "T2": 250, "T3": 300}
    assert info["reflow"]["soldering"] == {"temperature_c": 230, "time_s": 120}
    assert info["reflow"]["cooling"] == {"temperature_c": 50, "time_s": 300}
    plate.close()
    assert sorted(FakePlate.last.sent) == sorted(REPLIES)
    assert info["version"] == {"bootloader": "1.0", "firmware": "1.2", "hardware": "1.1"}


def test_only_known_messages():
    """Nothing but these can leave. A new one must be added here on purpose."""
    assert {hp15.frame(m).hex() for m in hp15.READS} == set(REPLIES)
    assert set(hp15.READS.values()) == {0x00, 0x02, 0x04, 0x07, 0x0A}
    assert set(hp15.WRITES.values()) == {0x03, 0x06}  # 05 would act on a plate that is heating
    assert hp15.frame("set-preset 0 221").hex() == "af07020303" "00dd00" "65"
    assert hp15.frame("set-reflow 150 80 180 80 230 120 50 300").hex()[:30] == "af0702060a9650b450e60078322c01"
    link = object.__new__(hp15.Hp15Ble)
    bad = (
        "", "heat", "STATUS", "3", "status;heat", "af0702050100", "set-preset", "set-preset 3 200", "set-preset 0 79",
        "set-preset 0 351", "set-preset 0 -5", "set-preset 0 200 1", "set-preset 0 ²00", "set-preset  0 200", "set-active 1",
        "set-reflow 150 80 180 80 301 120 50 300", "set-reflow 150 80 180 80 230 120 50", "set-reflow 150 256 180 80 230 120 50 300",
    )
    for message in bad:
        for send in (hp15.check, hp15.frame, link.query_bytes, hp15.SimHp15().query_bytes):
            with pytest.raises(CommandRefused):
                send(message)


def test_a_plate_without_a_version_still_works():
    class Silent(hp15.SimHp15):
        asked = 0

        def query_bytes(self, message, timeout=8.0):
            if message == "version":
                self.asked += 1
                raise TransportError("The hot plate did not answer in time.")
            return super().query_bytes(message, timeout)

    link = Silent(cold=True)
    plate = hp15.Hp15(link)
    assert plate.info()["version"] is None and plate.info()["presets_c"]["T1"] == 220
    assert link.asked == 1


def test_settings():
    plate = hp15.Hp15(hp15.SimHp15(cold=True))
    assert plate.set_preset(1, 200)["presets_c"] == {"T1": 200, "T2": 250, "T3": 300}
    after = plate.set_reflow({"soldering": (None, 90), "cooling": (60, None)})["reflow"]
    assert after["soldering"] == {"temperature_c": 230, "time_s": 90} and after["cooling"] == {"temperature_c": 60, "time_s": 300}
    for number, t in ((0, 200), (4, 200), (1, 400), (1, "200 1")):
        with pytest.raises(CommandRefused):
            plate.set_preset(number, t)


@pytest.mark.parametrize("state,heater,more", [(2 << 12, 0, 0), (1 << 12, 0, 0), (0, 5, 0), (3 << 12, 0, 0), (0, 0, 1 << 14)])
def test_settings_refused_unless_idle(state, heater, more):
    link = hp15.SimHp15(cold=True)
    sent = []

    def query(message, timeout):
        sent.append(message)
        return hp15.struct.pack("<HBBBBHH", 30, 100, 200, 25, heater, state, more) if message == "status" else hp15.SimHp15.query_bytes(link, message)

    plate = hp15.Hp15(SimpleNamespace(query_bytes=query))
    with pytest.raises(CommandRefused, match="only change while"):
        plate.set_preset(1, 200)
    with pytest.raises(CommandRefused, match="only change while"):
        plate.set_reflow({"soaking": (160, None)})
    assert not any(m.startswith("set") for m in sent)


def test_setting_not_stored():
    link = hp15.SimHp15(cold=True)
    plate = hp15.Hp15(SimpleNamespace(query_bytes=lambda m, t: b"" if m.startswith("set") else link.query_bytes(m)))
    with pytest.raises(InstrumentError, match="did not store"):
        plate.set_preset(1, 200)


def test_other_device(radio, monkeypatch):
    monkeypatch.setattr(FakePlate, "replies", {"afffff000053": "dfffff0002090216"})
    with pytest.raises(InstrumentError, match="not an HP15"):
        hp15.open_device()
    assert not FakePlate.last.is_connected


def test_broken_reply(radio, monkeypatch):
    plate = hp15.open_device()
    monkeypatch.setattr(FakePlate, "replies", {"af07020a003e": "df07020a0a200064ca1900960050" "00b8"})
    with pytest.raises(TransportError, match="hot plate did not answer"):
        plate._transport.query_bytes("status", 0.1)
    plate.close()
    with pytest.raises(InstrumentError):
        hp15.parse_status(b"\x20", None)


@pytest.mark.parametrize("state,more,mode,stage,target,unit,fan", [
    (2 << 12 | 1 << 10 | 250, 0, "heat", "T2", 250, "°C", False),
    (1 << 12 | 3 << 10 | 50, 1 << 13, "reflow", "cooling", 50, "°C", True),
    (3 << 12 | 150, 1 << 14, "settings", None, None, "°F", False),
    (7 << 12, 0, "unknown 7", None, None, "°C", False),
])
def test_status(state, more, mode, stage, target, unit, fan):
    s = hp15.parse_status(hp15.struct.pack("<HBBBBHH", 60, 65, 200, 25, 30, state, more), None)
    assert (s.mode, s.stage, s.target, s.unit, s.fan) == (mode, stage, target, unit, fan)
    assert s.hot == (unit == "°C") and s.timer_s == (0 if stage else None)


def test_timer():
    s = hp15.parse_status(hp15.struct.pack("<HBBBBHH", 60, 65, 200, 25, 30, 2 << 12 | 250, 3 << 6 | 7), None)
    assert s.timer_s == 187 and "3:07" in s.text


def test_command_line(tmp_path, capsys):
    assert cli.main(["hp15", "read", "--sim", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["mode"] == "heat" and out["target"] == 220 and out["hot"] is False
    assert cli.main(["hp15", "info", "--sim"]) == 0
    assert "T3         300 °C" in capsys.readouterr().out
    path = tmp_path / "a.csv"
    assert cli.main(["hp15", "log", str(path), "--sim", "-n", "3", "-i", "0.05"]) == 0
    rows = list(csv.DictReader(path.open()))
    assert len(rows) == 3 and list(rows[0]) == hp15.COLUMNS
    assert rows[0]["mode"] == "heat" and rows[0]["input_v"] == "20.2" and rows[0]["fan"] == "0"
    assert cli.main(["hp15", "log", str(path), "--sim"]) == 1


def test_set_command(monkeypatch, capsys):
    link = hp15.SimHp15(cold=True)
    monkeypatch.setattr(hp15, "open_device", lambda **k: hp15.Hp15(link))
    assert cli.main(["hp15", "set", "--t1", "200", "--soldering", ",90", "--cooling", "60,200", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["presets_c"]["T1"] == 200 and link.reflow == [150, 80, 180, 80, 230, 90, 60, 200]
    assert cli.main(["hp15", "set"]) == 1
    assert cli.main(["hp15", "set", "--t2", "400"]) == 1
    link.cold = False
    assert cli.main(["hp15", "set", "--t1", "210"]) == 1
    assert link.presets[0] == 200
