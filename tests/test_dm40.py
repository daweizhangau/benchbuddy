import json
import threading
import time
from datetime import UTC, datetime

import pytest

from benchbuddy import cli
from benchbuddy.devices import dm40, dm40_guard
from benchbuddy.errors import BY_KIND, InstrumentError, TransportError
from benchbuddy.transports import share
from benchbuddy.transports.fairlock import FairLock
from benchbuddy.transports.sim import SimDm40

NOW = datetime(2026, 1, 2, tzinfo=UTC)


def parse(conf, raw, alert="NONE", temp="C", logging="0", autos="1;1;1;1", limits="0;+9.9E37;+9.9E37", sensor="TCK"):
    return dm40.parse_reading(f"{conf};{alert};{temp};{logging};{autos};{sensor};{limits};{raw}", NOW)


V6 = '"VOLT +6.000000E+00,+1.000000E-05"'


@pytest.mark.parametrize("raw,status,value", [
    ("+3.298710E+00", "ok", 3.29871), ("-7.151626E-05", "ok", -7.151626e-05),
    ("+9.90000000E+37", "overload", None), ("-9.9E37", "overload", None), ("+9.9E37", "overload", None),
    ("+9.91000000E+37", "no_reading", None), ("", "no_reading", None),
])
def test_status(raw, status, value):
    r = parse(V6, raw)
    assert (r.status, r.value) == (status, value)


def test_meter_logger_is_not_an_overload():
    assert parse(V6, "+9.90000000E+37", logging="1").status == "logging"


def test_fields():
    r = parse('"VOLT:AC +6.000000E-01,+1.000000E-05"', "+1.2E-01", alert="DC", autos="0;1;1;1")
    assert (r.function, r.range, r.autorange, r.alert, r.text) == ("acv", 0.6, False, "DC", "120.00 mV")
    assert parse('"CONT"', "+4E-01").text == "0.4000 Ω"
    assert parse('"POW AUTO,AUTO"', "+4.15E+01").text == "41.500 W"
    assert parse('"TEMP"', "+7.41E+01", temp="F").text == "74.1 °F"
    assert parse(V6, "+9.9E37").text == "OL V"


@pytest.mark.parametrize("reply", ["", "garbage", V6, '"NEW";NONE;C;0;1;1;1;1;TCK;0;0;0;+1E0'])
def test_unexpected_reply(reply):
    with pytest.raises(InstrumentError):
        dm40.parse_reading(reply, NOW)


@pytest.mark.parametrize("value,unit,range_,res,text", [
    (3.29871, "V", 6, 1e-5, "3.29871 V"), (0.012345, "V", 0.06, 1e-6, "12.345 mV"), (-0.5, "V", 0.6, 1e-5, "-500.00 mV"),
    (4701.23, "Ω", 6e3, 0.1, "4.7012 kΩ"), (1.02e-7, "F", 6e-7, 1e-11, "102.00 nF"), (0, "V", None, None, "0.0000 V"),
    (1e-15, "F", None, None, "0.0010 pF"),
])
def test_format(value, unit, range_, res, text):
    assert " ".join(dm40.format_value(value, unit, range_, res)) == text


def test_set_function_and_errors():
    m = dm40.Dm40(SimDm40(0))
    m.set_function("acv", 230)
    r = m.read()
    assert (r.function, r.range, r.autorange) == ("acv", 600, False)
    with pytest.raises(InstrumentError, match="out of range"):
        m.set_function("dcv", 5000)
    for bad in (float("nan"), float("inf"), 0, -1):
        with pytest.raises(InstrumentError):
            m.set_function("dcv", bad)
    with pytest.raises(InstrumentError, match="no ranges"):
        m.set_function("cont", 5)


@pytest.mark.parametrize("key", list(dm40.FUNCTIONS))
def test_every_function_reads(key):
    m = dm40.Dm40(SimDm40(0))
    m.set_function(key)
    r = m.read()
    assert (r.function, r.status) == (key, "ok")
    assert r.text


def test_fair_lock_serves_in_order():
    lock, stop, waits = FairLock(), threading.Event(), []

    def hog():
        while not stop.is_set():
            with lock:
                time.sleep(0.01)

    t = threading.Thread(target=hog)
    t.start()
    for _ in range(10):
        a = time.monotonic()
        with lock:
            waits.append(time.monotonic() - a)
    stop.set()
    t.join()
    assert max(waits) < 0.2


@pytest.fixture
def shared(tmp_path_factory):
    # A short path: macOS limits socket paths to 104 bytes.
    import shutil
    import tempfile
    from pathlib import Path
    folder = Path(tempfile.mkdtemp(prefix="ac", dir="/tmp"))
    server = share.ShareServer(SimDm40(0), folder / "s.sock", dm40_guard.check)
    yield folder / "s.sock", server
    server.close()
    shutil.rmtree(folder)


def test_sharing(shared):
    path, server = shared
    assert path.stat().st_mode & 0o777 == 0o600
    links = [dm40.Dm40(share.SharedLink(path), shared=True) for _ in range(3)]
    results = []
    threads = [threading.Thread(target=lambda m=m: results.extend(m.read().status for _ in range(20))) for m in links]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results == ["ok"] * 60
    # The owner vets messages too, not only the program that sends them.
    with pytest.raises(BY_KIND["refused"]):
        links[0]._transport.query("DBG:RESET")
    assert links[0].read().status == "ok"
    server.close()
    with pytest.raises(TransportError):
        links[0].read()
    assert not path.exists()
    [m.close() for m in links]


def test_leftover_socket_is_replaced(shared):
    path, old = shared
    new = share.ShareServer(SimDm40(0), path, dm40_guard.check)
    old.close()
    assert path.exists()  # the old owner does not remove the new one's
    link = share.SharedLink(path)
    assert link.query("*IDN?").startswith("Alientek")
    link.close()
    new.close()


def test_cli(tmp_path, capsys):
    assert cli.main(["dm40", "read", "--sim", "--json", "-n", "2"]) == 0
    lines = [json.loads(x) for x in capsys.readouterr().out.splitlines()]
    assert [x["status"] for x in lines] == ["ok", "ok"]
    file = tmp_path / "a.csv"
    assert cli.main(["dm40", "log", str(file), "--sim", "-n", "3"]) == 0
    assert len(file.read_text().splitlines()) == 4
    before = file.read_text()
    assert cli.main(["dm40", "log", str(file), "--sim", "-n", "1"]) == 1  # never overwrites
    assert file.read_text() == before
    capsys.readouterr()
    assert cli.main(["dm40", "scpi", "DBG:RESET", "--sim", "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["error"] == "refused"


@pytest.mark.parametrize("value,unit,text", [(-1e-9, "V", "0.0000"), (-0.01, "°C", "0.0"), (-0.2, "V", "-0.2000")])
def test_no_negative_zero(value, unit, text):
    assert dm40.format_value(value, unit, 6.0 if unit == "V" else None)[0] == text
