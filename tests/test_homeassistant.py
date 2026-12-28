import io
import json
import socket
import stat
import threading
from datetime import datetime

import pytest
from mini_broker import MiniBroker

from benchbuddy import cli
from benchbuddy import homeassistant as ha
from benchbuddy.devices import hp15
from benchbuddy.errors import CompanionError, DeviceBusy

HEAT = 2 << 12 | 220


def reading(temperature, state=0, heater=0, more=0):
    return hp15.parse_status(hp15.struct.pack("<HBBBBHH", temperature, 100, 200, 25, heater, state, more), datetime.now())


@pytest.fixture
def broker():
    b = MiniBroker()
    yield b
    b.close()


@pytest.fixture
def config(broker):
    return ha.Config("127.0.0.1", broker.port, id="t1")


@pytest.fixture
def publisher(broker, config):
    p = ha.Publisher(config)
    p.start()
    broker.wait(lambda b: b.retained().get("benchbuddy/t1/app") == "online")
    yield p
    p.close()


def states(broker):
    return [json.loads(p) for t, p, _ in list(broker.messages) if t.endswith("/state")]


def plate_says(broker):
    return broker.retained()["benchbuddy/t1/hp15/connection"]


# What is said about the plate


def test_home_assistant_can_only_watch(config):
    d = ha.discovery(config)
    platforms = {c["platform"] for c in d["components"].values()}
    assert platforms == {"sensor", "binary_sensor"}  # none of those that can be operated
    assert "command" not in json.dumps(d)
    assert "password" not in json.dumps(d).lower()


def test_discovery(config):
    parts = ha.discovery(config)["components"]
    assert len({c["unique_id"] for c in parts.values()}) == len(parts)
    sent = ha.state(reading(30), False)
    for key, c in parts.items():
        assert {"topic": "benchbuddy/t1/app"} in c["availability"]
        if key != "connection":  # that one says that the plate is lost, so it stays available
            assert c["expire_after"] == ha.EXPIRES > 2 * ha.EVERY and c["availability_mode"] == "all"
            assert {"topic": "benchbuddy/t1/hp15/connection"} in c["availability"]
            assert key in sent and c["value_template"] == "{{ value_json." + key + " }}"
    assert set(sent) == set(parts) - {"connection"}


@pytest.mark.parametrize("s, expected", [
    (reading(32), {"in_use": "OFF", "heating": "OFF", "hot": "OFF", "temperature": 32, "target": None, "power": 0, "mode": "Not heating"}),
    (reading(100, HEAT, 90), {"in_use": "ON", "heating": "ON", "hot": "ON", "temperature": 100, "target": 220, "power": 90, "mode": "Constant temperature"}),
    (reading(212, 2 << 12 | 428, 9, 1 << 14),
     {"in_use": "ON", "heating": "ON", "hot": "ON", "temperature": 100, "target": 220, "power": 9, "mode": "Constant temperature"}),
    (reading(30, 7 << 12), {"in_use": "OFF", "heating": "OFF", "hot": "OFF", "temperature": 30, "target": None, "power": 0, "mode": None}),
])
def test_state(s, expected):
    assert ha.state(s, ha.Session().update(s)) == expected


def test_in_use_until_cooled_down():
    session = ha.Session()
    assert [session.update(s) for s in (reading(30), reading(30, HEAT, 90), reading(200), reading(60), reading(59), reading(57))] == [False] + [True] * 5
    assert [session.update(reading(56)) for _ in range(ha.SURE)] == [True, True, False]
    assert not session.update(reading(58))  # does not start again by itself
    assert session.update(reading(60))
    session.lost()
    assert [session.update(reading(25)) for _ in range(ha.SURE)] == [True, True, False]  # seen to end after a gap


# The connection


def test_publishes(broker, publisher):
    assert json.loads(broker.retained()["homeassistant/device/benchbuddy_t1_hp15/config"])["device"]["model"] == "HP15"
    assert plate_says(broker) == "offline"  # nothing read yet
    publisher.status(reading(30))
    broker.wait(lambda b: plate_says(b) == "online")
    topics = [t for t, _, _ in broker.messages]
    assert topics.index("benchbuddy/t1/hp15/state") == len(topics) - 2  # before "online"
    for _ in range(5):
        publisher.status(reading(31))  # not worth a message yet
    publisher.status(reading(31, HEAT, 90))
    broker.wait(lambda b: len(states(b)) == 2)
    assert states(broker)[1]["in_use"] == "ON"
    publisher._sent_at -= ha.EVERY
    publisher.status(reading(33, HEAT, 90))
    broker.wait(lambda b: len(states(b)) == 3)
    assert not any(kept for t, _, kept in broker.messages if t.endswith("/state"))
    assert not broker.subscribed


def test_lost_plate_is_not_off(broker, publisher):
    publisher.status(reading(200, HEAT, 90))
    broker.wait(lambda b: plate_says(b) == "online")
    publisher.lost()
    publisher.lost()
    broker.wait(lambda b: plate_says(b) == "offline")
    assert [s["in_use"] for s in states(broker)] == ["ON"]  # and never OFF
    for _ in range(ha.SURE):
        publisher.status(reading(30))
    broker.wait(lambda b: len(states(b)) == 3)
    assert [s["in_use"] for s in states(broker)] == ["ON", "ON", "OFF"]


def test_closing_is_not_off(broker, publisher):
    publisher.status(reading(200, HEAT, 90))
    publisher.close()
    broker.wait(lambda b: b.retained()["benchbuddy/t1/app"] == "offline" == plate_says(b))
    assert [s["in_use"] for s in states(broker)] == ["ON"]
    publisher.status(reading(30))
    publisher.lost()
    publisher.close()


def test_network_failure(broker, config):
    news = []
    p = ha.Publisher(config, lambda ok, text: news.append(ok))
    p.start()
    try:
        broker.wait(lambda b: b.retained().get("benchbuddy/t1/app") == "online")
        p.status(reading(200, HEAT, 90))
        broker.wait(lambda b: len(states(b)) == 1)
        n = len(broker.messages)
        broker.drop()
        broker.wait(lambda b: ("benchbuddy/t1/app", "offline", True) in b.messages[n:])  # the will
        broker.wait(lambda b: b.retained()["benchbuddy/t1/app"] == "online", 10)
        assert len(states(broker)) == 2 and plate_says(broker) == "online"  # that reading is still new
        assert news[:3] == [True, False, True]
        p._read_at -= 60  # such as after the computer slept
        n = len(broker.messages)
        broker.drop()
        broker.wait(lambda b: ("benchbuddy/t1/app", "online", True) in b.messages[n:], 10)
        assert len(states(broker)) == 2 and plate_says(broker) == "offline"
    finally:
        p.close()


def test_one_program_at_a_time(publisher, config):
    with pytest.raises(DeviceBusy, match="Another BenchBuddy"):
        ha.Publisher(config)
    with pytest.raises(DeviceBusy, match="Close the other"):
        ha.remove(config)
    publisher.close()
    ha.Publisher(config).close()


# Settings


def test_settings_are_private():
    c = ha.Config("broker.test", user="u", password="secret")
    assert "secret" not in repr(c) and ha.load() is None
    ha.save(c)
    assert ha.load() == c
    assert stat.S_IMODE(ha._path().stat().st_mode) == 0o600
    assert [p.name for p in ha._folder().iterdir()] == ["homeassistant.json"]
    ha._path().write_text('{"password": "secret"')
    with pytest.raises(CompanionError, match="again") as e:
        ha.load()
    assert "secret" not in str(e.value)
    ha.forget()
    ha.forget()
    assert ha.load() is None


def test_problems_are_explained(config):
    with MiniBroker(("u", "p"))._sock as s:
        c = ha.Config("127.0.0.1", s.getsockname()[1], "u", "wrong")
        with pytest.raises(ha.MqttError, match="refused the user name or password"):
            ha.test(c)
        ha.test(ha.Config(c.host, c.port, "u", "p"))
    with socket.create_server(("127.0.0.1", 0)) as s:
        port = s.getsockname()[1]
    with pytest.raises(ha.MqttError, match="no MQTT broker on port"):
        ha.test(ha.Config("127.0.0.1", port))
    assert "no computer called" in ha._why(socket.gaierror(), config)
    assert "not trusted" in ha._why(ha.ssl.SSLCertVerificationError(), config)
    assert "encryption" in ha._why(ha.ssl.SSLError(), config)
    assert "No answer from" in ha._why(TimeoutError(), config)


def test_remove(broker, publisher, config):
    publisher.status(reading(30))
    publisher.close()
    ha.save(config)
    assert ha.switch_off(config) == "Removed from Home Assistant."
    broker.wait(lambda b: not b.retained())
    assert ha.load() is None
    broker.close()
    ha.save(config)
    assert "delete it there" in ha.switch_off(config) and ha.load() is None


# Command line


def test_command_line(broker, monkeypatch, capsys):
    def run(*args):
        code = cli.main(["homeassistant", *args])
        return code, capsys.readouterr()

    assert json.loads(run("status", "--json")[1].out) == {"configured": False}
    code, out = run("run", "--sim")
    assert code == 1 and "not set up" in out.err
    broker.login = ("u", "secret")
    where = ["setup", "--host", "127.0.0.1", "--port", str(broker.port), "--user", "u", "--json"]
    monkeypatch.setattr("sys.stdin", io.StringIO("wrong\n"))
    assert run(*where)[0] == 1 and ha.load() is None  # only saved when it works
    monkeypatch.setattr("sys.stdin", io.StringIO("secret\n"))
    code, out = run(*where)
    first = ha.load()
    assert code == 0 and first.password == "secret" and "secret" not in out.out + out.err
    monkeypatch.setattr("sys.stdin", io.StringIO("secret\n"))
    assert run(*where)[0] == 0 and ha.load().id == first.id  # still the same device
    code, out = run("status")
    assert code == 0 and "answers" in out.out and "secret" not in out.out
    assert run("remove")[0] == 0 and ha.load() is None


def test_run_without_the_window(broker, config, monkeypatch):
    plates = []

    class Plate(hp15.Hp15):
        def read(self):
            if len(plates) == 1 and len(states(broker)) == 1:
                raise ha.TransportError("Lost it")
            if len(plates) == 2:
                raise KeyboardInterrupt
            return super().read()

    def open_device(**_):
        plates.append(Plate(hp15.SimHp15()))
        return plates[-1]

    monkeypatch.setattr(hp15, "open_device", open_device)
    monkeypatch.setattr(ha.time, "sleep", lambda s: threading.Event().wait(min(s, 0.2)))
    said = []
    with pytest.raises(KeyboardInterrupt):
        ha.run(config, say=said.append)
    assert "Hot plate: connected" in said and "Hot plate: Lost it" in said
    assert plate_says(broker) == "offline" and broker.retained()["benchbuddy/t1/app"] == "offline"


# Window


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("pyqtgraph")
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def until(app, true, seconds=5):
    end = ha.time.monotonic() + seconds
    while not true():
        assert ha.time.monotonic() < end
        app.processEvents()
        ha.time.sleep(0.01)


def test_settings_dialog(app, broker):
    from benchbuddy.gui.settings import SettingsDialog

    broker.login = ("u", "p")
    d = SettingsDialog(None)
    d.show()
    assert d._remove.isHidden() and d._port.value() == ha.PORT
    d._tls.setChecked(True)
    assert d._port.value() == ha.TLS_PORT
    d._tls.setChecked(False)
    d._host.setText(" ")
    d._save.click()
    assert "Fill in" in d._note.text()
    for field, text in ((d._host, " 127.0.0.1 "), (d._user, "u"), (d._password, "x")):
        field.setText(text)
    d._port.setValue(broker.port)
    d._save.click()
    assert not d._save.isEnabled()
    until(app, d._save.isEnabled)
    assert "refused the user name or password" in d._note.text() and d.isVisible() and d.config is None
    d._password.setText("p")
    d._test.click()
    until(app, d._test.isEnabled)
    assert "works" in d._note.text() and d.isVisible() and d.config is None and ha.load() is None  # a test saves nothing
    d._save.click()
    until(app, lambda: not d.isVisible())
    assert (d.config.host, d.config.user, d.config.password) == ("127.0.0.1", "u", "p")
    again = SettingsDialog(d.config)
    assert not again._remove.isHidden()
    again._remove.click()
    assert again.config is None
    fixed = SettingsDialog(None, state="Not now", allowed=False)
    assert fixed._note.text() == "Not now" and not fixed._save.isEnabled() and not fixed._host.isEnabled()


def test_button(app, broker, config):
    from benchbuddy.gui.homeassistant import HomeAssistantButton

    b = HomeAssistantButton(simulate=False)
    b.start()
    assert not b.on and b.text() == "Home Assistant…"
    b.status(reading(30))
    b.lost()
    b.apply(config)
    until(app, lambda: b.text() == "Home Assistant: on")
    b.status(reading(30, HEAT, 90))
    broker.wait(lambda _: states(broker))
    second = HomeAssistantButton(simulate=False)
    second.start()  # another window: waits for its turn
    assert not second.on and "Another BenchBuddy" in second.toolTip() and second._again.isActive()
    second.stop()
    b.apply(None)
    assert not b.on and b.text() == "Home Assistant…" and not broker.retained() and ha.load() is None
    ha.save(config)
    simulated = HomeAssistantButton(simulate=True)
    simulated.start()
    assert not simulated.on and not simulated.isEnabled()  # it would look real there


def test_tab_keeps_the_plate(app, broker, config, monkeypatch):
    from benchbuddy.gui import plate as gui_plate

    monkeypatch.setattr(gui_plate.hp15, "open_device", lambda **_: hp15.Hp15(hp15.SimHp15(cold=True)))
    ha.save(config)
    tab = gui_plate.PlateTab(simulate=False)
    try:
        assert tab.link._wanted.is_set() and tab.link.patient  # although the tab was never shown
        until(app, lambda: states(broker))
        assert states(broker)[0]["in_use"] == "OFF"
        tab.show_tab(True)
        assert not tab.link.patient
        tab.show_tab(False)
        assert tab.link._wanted.is_set()
        tab._home.apply(None)
        assert not tab.link._wanted.is_set()  # lets go of the cool plate again
    finally:
        tab.stop()
