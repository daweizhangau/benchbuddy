"""The files on the meter: only recordings can be named, and nothing is changed."""

import json
import struct
import time
import zlib

import pytest

from benchbuddy import cli
from benchbuddy.devices import dm40, dm40_files
from benchbuddy.errors import CommandRefused, CompanionError, InstrumentError
from benchbuddy.transports.sim import SimDm40


@pytest.fixture
def meter():
    return dm40.Dm40(SimDm40(0))


def test_list(meter):
    files, free = meter.files.list()
    assert [(f.name, f.kind) for f in files] == [
        ("SHOTS/S000.BMP", "Screenshot"), ("LOGS/LOG001.CSV", "Recording"), ("SCOPE/SCOP000.CSV", "Scope capture")]
    assert free > 0 and files[0].picture and not files[1].picture


def test_files_of_the_stock_firmware_and_others(meter):
    meter._transport.files = {"S001.BMP": b"", "INFO/CALIB.BIN": b"secret"}
    assert [(f.name, f.kind) for f in meter.files.list()[0]] == [("S001.BMP", "Screenshot")]


@pytest.mark.parametrize("bluetooth", [False, True])
def test_read_in_pieces(meter, bluetooth):
    meter.bluetooth = bluetooth
    seen = []
    data = meter.files.read("logs/log001.csv", lambda *a: seen.append(a))
    assert data == meter._transport.csv["LOGS/LOG001.CSV"] and seen[-1] == (len(data), None, None)
    sizes = {int(m.rpartition(",")[2]) for m in meter._transport.sent if m.startswith("MMEM:DATA")}
    assert sizes == {1000 if bluetooth else 6000}


def test_a_screenshot_over_bluetooth_can_be_recognised_early(meter):
    meter.bluetooth = True
    whole, seen = meter._transport.files["SHOTS/S000.BMP"], []
    assert meter.files.read("SHOTS/S000.BMP", lambda n, total, picture: seen.append((n, total, picture() if len(seen) in (0, 39) else None))) == whole
    assert max(int(m.rpartition(",")[2]) for m in meter._transport.sent if m.startswith("MMEM:DATA")) <= 1000
    assert len(seen) == 320 and seen[0][:2] == (66 + 960, len(whole)) and seen[-1][:2] == (len(whole), len(whole))

    def row(bmp, y):
        return bmp[len(whole) - 960 * (y + 1) :][:960]

    first, eighth = seen[0][2], seen[39][2]
    assert len(first) == len(eighth) == len(whole)
    assert {row(first, y) for y in range(320)} == {row(whole, 0)}
    assert all(row(eighth, y) == row(whole, y - y % 8) for y in range(320))


def test_a_screenshot_of_another_form_over_bluetooth(meter):
    """It is copied as it is, from start to end."""
    meter.bluetooth = True
    other = b"BM" + struct.pack("<I", 2500) + bytes(2494)
    meter._transport.files["SHOTS/S000.BMP"] = other
    totals = set()
    assert meter.files.read("S000.BMP", lambda n, total, picture: totals.add((total, picture))) == other
    assert totals == {(2500, None)}


def test_a_piece_that_is_short_over_bluetooth(meter):
    meter.bluetooth = True
    meter._transport.files["SHOTS/S000.BMP"] = meter._transport.files["SHOTS/S000.BMP"][:-10]
    with pytest.raises(InstrumentError, match="whole"):
        meter.files.read("S000.BMP")


def test_pace():
    now = [0.0]
    pace = dm40_files.Pace(lambda: now[0])
    assert pace.text(500, 307266) == "0 of 307 kB"  # too early to tell
    now[0] = 30
    assert pace.text(45_000, 307_266) == "45 of 307 kB, 1.5 kB/s, about 2 min 55 s left"
    assert pace.text(45_000) == "45 kB, 1.5 kB/s"
    now[0] = 200
    assert pace.text(300_000, 307_266) == "300 of 307 kB, 1.5 kB/s, about 5 s left"


def test_a_file_as_long_as_a_piece_ends(meter):
    meter._transport.csv["LOGS/LOG002.CSV"] = bytes(12000)
    assert len(meter.files.read("LOG002.CSV")) == 12000


@pytest.mark.parametrize("name", ["INFO/CALIB.BIN", "CALIB.BIN", "CALIB.CSV", 'LOG001.CSV",0,1;MMEM:DEL "LOG001.CSV', "../S000.BMP", "SHOTS/S000.DLG", ""])
def test_only_recordings_can_be_named(meter, name):
    with pytest.raises(CompanionError, match="not a file such as"):
        meter.files.read(name)
    assert not meter._transport.sent


def test_problems(meter, tmp_path):
    with pytest.raises(InstrumentError, match="no such file"):
        meter.files.read("LOG099.CSV")
    meter._transport.files["SHOTS/S000.BMP"] = meter._transport.files["SHOTS/S000.BMP"][:-10]
    with pytest.raises(InstrumentError, match="whole"):
        meter.files.save("S000.BMP", tmp_path / "a.png")
    assert not list(tmp_path.iterdir())


def test_busy_disk_and_cut_list(meter):
    link, ask = meter._transport, meter._transport.query_bytes
    answer = {"MMEM:CAT?": b"", "SYST:ERR?": b'-250,"Mass storage busy"'}
    link.query_bytes = lambda m, t=8.0: answer.get(m) if m in answer else ask(m, t)
    with pytest.raises(InstrumentError, match="Try again"):
        meter.files.list()
    answer["MMEM:CAT?"] = b'1,2,"LOGS/LOG001.DLG,BIN,3","LOGS/LO.BIN,4'
    answer["MMEM:CAT?"] = b'1,2,"LOGS/LOG001.DLG,BIN,3","LOGS/LOG002.DLG,BIN,'
    with pytest.raises(InstrumentError, match="whole"):
        meter.files.list()


def test_delete(meter):
    meter.files.delete("LOGS/LOG001.CSV")
    assert [m for m in meter._transport.sent if "DEL" in m] == ['MMEM:DEL "LOGS/LOG001.DLG"']
    assert [f.name for f in meter.files.list()[0]] == ["SHOTS/S000.BMP", "SCOPE/SCOP000.CSV"]
    with pytest.raises(InstrumentError, match="Cannot delete LOGS/LOG001.CSV: there is no such file"):
        meter.files.delete("LOGS/LOG001.CSV")


def test_delete_refused(meter):
    for name in ("INFO/CALIB.BIN", "CALIB.BIN", "*.BMP", ""):
        with pytest.raises(CompanionError, match="not a file such as"):
            meter.files.delete(name)
    meter.bluetooth = True
    with pytest.raises(CommandRefused, match="USB cable"):
        meter.files.delete("S000.BMP")
    assert not meter._transport.sent


def test_cli_delete(capsys, monkeypatch):
    link = SimDm40(0)
    monkeypatch.setattr(dm40, "open_device", lambda **k: dm40.Dm40(link))
    delete = ["dm40", "delete", "SHOTS/S000.BMP"]
    assert cli.main([*delete, "--json"]) == 1 and "--yes" in capsys.readouterr().out
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda text: "")
    assert cli.main(delete) == 0 and "Nothing was deleted" in capsys.readouterr().out
    assert "SHOTS/S000.BMP" in link.files
    monkeypatch.setattr("builtins.input", lambda text: "y")
    assert cli.main(delete) == 0 and "SHOTS/S000.BMP" not in link.files
    assert cli.main(["dm40", "delete", "LOGS/LOG001.CSV", "--yes", "--json"]) == 0 and "LOGS/LOG001.DLG" not in link.files


def test_save(meter, tmp_path):
    path = tmp_path / "a.csv"
    assert meter.files.save("LOG001.CSV", path) == path.stat().st_size
    with pytest.raises(CompanionError, match="already exists"):
        meter.files.save("LOG001.CSV", path)
    with pytest.raises(CompanionError, match="must end in .png or .bmp"):
        meter.files.save("S000.BMP", tmp_path / "a.jpg")
    with pytest.raises(CompanionError, match="Cannot write"):
        meter.files.save("LOG001.CSV", tmp_path / "none" / "a.csv")
    meter.files.save("S000.BMP", tmp_path / "a.bmp")
    assert (tmp_path / "a.bmp").read_bytes() == meter._transport.files["SHOTS/S000.BMP"]


def test_png():
    """2 x 2 pixels: red and green above, blue and white below. BMP has the bottom row first."""
    head = b"BM" + struct.pack("<IIIIiiHHIIiiIIIII", 74, 0, 66, 40, 2, 2, 1, 16, 3, 8, 0, 0, 0, 0, 0xF800, 0x07E0, 0x001F)
    out = dm40_files.png(head + struct.pack("<4H", 0x001F, 0xFFFF, 0xF800, 0x07E0))
    assert out[:8] == b"\x89PNG\r\n\x1a\n" and struct.unpack_from(">II", out, 16) == (2, 2)
    at = out.index(b"IDAT")
    size = struct.unpack_from(">I", out, at - 4)[0]
    rows = zlib.decompress(out[at + 4 : at + 4 + size])
    assert rows == b"\0\xff\0\0\0\xff\0" + b"\0\0\0\xff\xff\xff\xff"
    for bad in (b"", b"BM", head, head.replace(b"BM", b"XX") + bytes(8)):
        with pytest.raises(InstrumentError):
            dm40_files.png(bad)


def test_cli_files(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["dm40", "files", "--sim", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["files"][1]["name"] == "LOGS/LOG001.CSV"
    assert cli.main(["dm40", "get", "SHOTS/S000.BMP", "--sim"]) == 0
    assert (tmp_path / "dm40-s000.png").exists()
    assert cli.main(["dm40", "get", "SHOTS/S000.BMP", "--sim"]) == 1  # never overwrites


def test_cli_shows_the_pace_to_people(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.stderr.isatty", lambda: True, raising=False)
    ask = SimDm40.query_bytes
    monkeypatch.setattr(SimDm40, "query_bytes", lambda self, m, t=8.0: (time.sleep(0.03 * m.startswith("MMEM:DATA")), ask(self, m, t))[1])
    assert cli.main(["dm40", "get", "SHOTS/S000.BMP", "--sim"]) == 0
    assert " of 307 kB, " in capsys.readouterr().err
    assert cli.main(["dm40", "get", "SHOTS/S000.BMP", "b.png", "--sim", "--json"]) == 0
    assert "kB" not in capsys.readouterr().err
