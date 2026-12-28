"""Tells Home Assistant what the HP15 does, over MQTT. It only reports.

It publishes and subscribes to nothing, so nothing in Home Assistant or on the
broker can reach the plate. The device and its entities are described with MQTT
discovery, so Home Assistant adds them by itself.

Without a fresh reading an entity is "unavailable", never "off" or an old value:
nobody knows then whether the plate is hot. Three things see to that:
- "offline" on the plate's topic when the plate is lost or let go,
- "offline" on the program's topic, sent by the broker when BenchBuddy is gone,
- `expire_after`, when neither came through.
States are not retained, so a restarted Home Assistant gets no old ones.
"""

import json
import os
import secrets
import socket
import ssl
import sys
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, field

from . import __version__
from .devices import hp15
from .errors import CompanionError, DeviceBusy, TransportError
from .transports import share

PORT, TLS_PORT = 1883, 8883
EVERY = 5  # s between messages while nothing important changes
EXPIRES = 30  # s without a message until Home Assistant calls it unavailable
COOLED = 57  # °C; a used plate counts as in use until it is below this, not at the 60 °C it may waver around
SURE = 3  # readings in a row that must say so


class MqttError(TransportError):
    pass


# Settings, for the window and the command line alike


@dataclass(frozen=True)
class Config:
    host: str
    port: int = PORT
    user: str = ""
    password: str = field(default="", repr=False)
    tls: bool = False
    id: str = field(default_factory=lambda: secrets.token_hex(4))  # of this computer, in topic names


def _folder():
    return share.socket_path("x").parent


def _path():
    return _folder() / "homeassistant.json"


def load():
    """The saved Config, or None."""
    try:
        return Config(**json.loads(_path().read_text()))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError) as e:
        raise CompanionError(f"Cannot use {_path()} ({type(e).__name__}). Set Home Assistant up again.") from None


def save(config):
    """Only this user can read the file: it holds the password."""
    _folder().mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=_folder(), prefix="homeassistant-")  # mode 600
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(asdict(config), f)
        os.replace(name, _path())
    except BaseException:
        os.unlink(name)
        raise


def forget():
    _path().unlink(missing_ok=True)


# What Home Assistant gets


def topics(config):
    base = f"benchbuddy/{config.id}"
    return {
        "app": f"{base}/app", "plate": f"{base}/hp15/connection", "state": f"{base}/hp15/state",
        "discovery": f"homeassistant/device/benchbuddy_{config.id}_hp15/config",
    }


def discovery(config):
    """The plate as a device with sensors. No entity here takes a command."""
    t, uid = topics(config), f"benchbuddy_{config.id}_hp15"
    app = {"topic": t["app"]}

    def entity(platform, key, name, **more):
        return {
            "platform": platform, "unique_id": f"{uid}_{key}", "name": name, "default_entity_id": f"{platform}.hp15_{key}",
            "state_topic": t["state"], "value_template": f"{{{{ value_json.{key} }}}}", "expire_after": EXPIRES,
            "availability": [app, {"topic": t["plate"]}], "availability_mode": "all",
        } | more

    connection = entity("binary_sensor", "connection", "Connection", device_class="connectivity", entity_category="diagnostic",
                        state_topic=t["plate"], payload_on="online", payload_off="offline", availability=[app])
    del connection["value_template"], connection["expire_after"]
    degrees = {"device_class": "temperature", "unit_of_measurement": "°C"}
    return {
        "device": {"identifiers": [uid], "name": "HP15 hot plate", "manufacturer": "Alientek", "model": "HP15"},
        "origin": {"name": "BenchBuddy", "sw_version": __version__},
        "components": {
            "in_use": entity("binary_sensor", "in_use", "In use", icon="mdi:soldering-iron"),
            "heating": entity("binary_sensor", "heating", "Heating", device_class="running"),
            "hot": entity("binary_sensor", "hot", "Too hot to touch", device_class="heat"),
            "temperature": entity("sensor", "temperature", "Temperature", state_class="measurement", **degrees),
            "target": entity("sensor", "target", "Target", **degrees),
            "power": entity("sensor", "power", "Heater power", device_class="power", unit_of_measurement="W", state_class="measurement"),
            "mode": entity("sensor", "mode", "Mode", device_class="enum", options=list(hp15.MODE_TITLES.values())),
            "connection": connection,
        },
    }


class Session:
    """Whether the plate is in use: from when it heats until it has cooled down.

    A lost connection does not end it. When the plate comes back cold, it is "on"
    again for a moment and then "off", so an automation that waits for the change
    from on to off is not left waiting.
    """

    def __init__(self):
        self.on, self._cool = False, 0

    def update(self, s):
        if s.heating or s.hot or self.on and s.celsius >= COOLED:
            self.on, self._cool = True, 0
        elif self.on:
            self._cool += 1
            self.on = self._cool < SURE
        return self.on

    def lost(self):
        self._cool = 0


def state(s, in_use):
    onoff = lambda v: "ON" if v else "OFF"
    celsius = lambda v: round(v if s.unit == "°C" else (v - 32) / 1.8)
    return {
        "in_use": onoff(in_use), "heating": onoff(s.heating), "hot": onoff(s.hot),
        "temperature": celsius(s.temperature), "target": None if s.target is None else celsius(s.target),
        "power": s.heater_w, "mode": hp15.MODE_TITLES.get(s.mode),
    }


# The connection to the broker


def _client(config, suffix=""):
    import paho.mqtt.client as mqtt

    # Always the same name: the broker then drops a dead connection when the new one comes,
    # and does not announce "offline" for it later.
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"benchbuddy-{config.id}{suffix}")
    if config.user:
        client.username_pw_set(config.user, config.password)
    if config.tls:
        client.tls_set()
    client.connect_timeout = 8
    return client


def _why(error, config):
    """What went wrong, in words that help."""
    where = f"{config.host}, port {config.port}"
    if isinstance(error, socket.gaierror):
        return f"There is no computer called {config.host} on the network. Check the address."
    if isinstance(error, ssl.SSLCertVerificationError):
        return f"The encryption certificate of {where} is not trusted by this computer."
    if isinstance(error, ssl.SSLError):
        return f"{where} does not answer with encryption."
    if isinstance(error, ConnectionRefusedError):
        return f"{config.host} runs no MQTT broker on port {config.port}. In Home Assistant, install and start the Mosquitto broker app."
    if isinstance(error, OSError):
        hint = " On a Mac, also look in System Settings > Privacy & Security > Local Network." if sys.platform == "darwin" else ""
        return f"No answer from {where}. Is it switched on, and on this network?{hint}"
    text = str(error)
    if text in ("Not authorized", "Bad user name or password"):
        return "The MQTT broker refused the user name or password."
    return f"The MQTT broker refused the connection: {text}."


def _deliver(message, seconds=3):
    try:
        message.wait_for_publish(seconds)
        return message.is_published()
    except (RuntimeError, ValueError):  # not connected
        return False


def _once(config, use=None):
    """Connect once, or say why that fails. `use` gets the client."""
    client, answer, done = _client(config, "-setup"), [], threading.Event()

    def on_connect(_client, _data, _flags, reason, _properties):
        answer.append(reason)
        done.set()

    client.on_connect = on_connect
    try:
        client.connect(config.host, config.port, 30)
    except (OSError, ValueError) as e:
        raise MqttError(_why(e, config)) from None
    client.loop_start()
    try:
        if not done.wait(8):
            raise MqttError(f"{config.host} answers on port {config.port}, but not as an MQTT broker.")
        if answer[0].is_failure:
            raise MqttError(_why(answer[0], config))
        if use:
            use(client)
    finally:
        client.disconnect()
        client.loop_stop()


def test(config):
    """Raise MqttError unless the broker lets this Config in."""
    _once(config)


def remove(config):
    """Take the plate out of Home Assistant."""

    def clear(client):
        t = topics(config)
        if not all([_deliver(client.publish(t[k], "", qos=1, retain=True), 5) for k in ("discovery", "plate", "app")]):
            raise MqttError("The MQTT broker did not confirm that. Try again.")

    with _claim("Close the other BenchBuddy that tells Home Assistant about the plate first."):
        _once(config, clear)


def switch_off(config):
    """Remove the plate and forget the settings, also when the broker is gone. Returns what to tell the user."""
    try:
        remove(config)
        text = "Removed from Home Assistant."
    except MqttError as e:
        text = f"Switched off, but Home Assistant may still list the plate; delete it there. {e}"
    forget()
    return text


class Publisher:
    """Passes readings on to the broker, and connects again by itself when that is lost.

    status() and lost() may be called from any thread and do not wait for the network.
    """

    def __init__(self, config, on_change=lambda ok, text: None):
        """on_change(ok, text) hears about the connection to the broker, on another thread."""
        self._config, self._topics, self._on_change = config, topics(config), on_change
        self._lock = threading.RLock()
        self._session = Session()
        self._state, self._read_at = None, 0  # the last reading; None without the plate
        self._sent, self._sent_at = None, 0
        self._closed = False
        self._only_one = _claim()
        self._client = _client(config)
        self._client.will_set(self._topics["app"], "offline", qos=1, retain=True)
        self._client.reconnect_delay_set(1, 30)
        self._client.on_connect = self._on_connect
        self._client.on_disconnect = self._on_disconnect
        self._client.on_connect_fail = lambda *_: self._tell(False, f"No answer from {config.host}. It keeps trying.")
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._thread.start()

    def _run(self):
        self._client.connect_async(self._config.host, self._config.port, 20)
        while not self._closed:
            try:
                self._client.loop_forever(retry_first_connection=True)
            except (OSError, ValueError) as e:  # paho passes some of them on
                self._tell(False, _why(e, self._config))
            for _ in range(20):
                if self._closed:
                    return
                time.sleep(0.5)

    def _tell(self, ok, text):
        if not self._closed:
            self._on_change(ok, text)

    def _on_connect(self, client, _data, _flags, reason, _properties):
        if reason.is_failure:
            self._tell(False, _why(reason, self._config))
            return
        with self._lock:
            client.publish(self._topics["discovery"], json.dumps(discovery(self._config)), qos=1, retain=True)
            self._sent = None
            if self._state and abs(time.time() - self._read_at) < EVERY:
                self._send()
            else:
                self._plate("offline")
            client.publish(self._topics["app"], "online", qos=1, retain=True)
        self._tell(True, "Connected")

    def _on_disconnect(self, _client, _data, _flags, reason, _properties):
        if reason.is_failure:
            self._tell(False, f"Lost the connection to {self._config.host}. It keeps trying.")

    def _plate(self, text):
        self._client.publish(self._topics["plate"], text, qos=1, retain=True)

    def _send(self):
        """The state first: Home Assistant must not show the one from before when it hears "online"."""
        self._client.publish(self._topics["state"], json.dumps(self._state))
        if self._sent is None:
            self._plate("online")
        self._sent, self._sent_at = self._state, time.time()

    def status(self, s):
        with self._lock:
            self._state, self._read_at = state(s, self._session.update(s)), time.time()
            if self._closed or not self._client.is_connected():
                return
            quick = lambda v: v and {k: v[k] for k in ("in_use", "heating", "hot", "target", "mode")}
            if quick(self._sent) != quick(self._state) or abs(time.time() - self._sent_at) >= EVERY:
                self._send()

    def lost(self):
        """No plate: it is unknown whether it is hot."""
        with self._lock:
            self._session.lost()
            had, self._state, self._sent = self._state, None, None
            if had and not self._closed and self._client.is_connected():
                self._plate("offline")

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            messages = []
            if self._client.is_connected():
                messages = [self._client.publish(self._topics[k], "offline", qos=1, retain=True) for k in ("plate", "app")]
        end = time.monotonic() + 1.5  # without an answer the broker's own "offline" follows
        for m in messages:
            _deliver(m, max(0.01, end - time.monotonic()))
        self._client.disconnect()
        if self._thread.ident:
            self._thread.join(1)
        self._only_one.close()


def _claim(busy="Another BenchBuddy on this computer already tells Home Assistant about the plate."):
    """Let one program on this computer publish; the file is free again when that one ends."""
    try:
        import fcntl
    except ImportError:
        return open(os.devnull)
    _folder().mkdir(mode=0o700, parents=True, exist_ok=True)
    f = open(_folder() / "homeassistant.lock", "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        raise DeviceBusy(busy) from None
    return f


def run(config, simulate=False, say=print):
    """Publish until interrupted, without the window."""
    publisher = Publisher(config, lambda ok, text: say(f"Home Assistant: {text}"))
    publisher.start()
    told = None

    def tell(text):
        nonlocal told
        if text != told:
            told = text
            say(f"Hot plate: {text}")

    try:
        while True:
            plate = None
            try:
                plate = hp15.open_device(serve=True, simulate=simulate)
                while True:
                    s = plate.read()
                    publisher.status(s)
                    tell("connected")
                    time.sleep(1)
            except CompanionError as e:
                publisher.lost()
                tell(str(e))
                time.sleep(1 if plate else 15)
            finally:
                if plate:
                    plate.close()
    finally:
        publisher.close()
