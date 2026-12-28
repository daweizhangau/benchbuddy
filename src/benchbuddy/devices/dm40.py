"""DM40A/B/C multimeter running OpenDM40, over USB or Bluetooth."""

import math
import re
import sys
import threading
from dataclasses import dataclass, replace
from datetime import datetime

from .. import bridge
from ..errors import DeviceBusy, DeviceNotFound, InstrumentError
from ..transports import ble, share, usbtmc
from ..transports.sim import SimDm40
from . import dm40_guard
from .dm40_files import Files
from .dm40_scope import Generator, Scope

NAME = "dm40"
TITLE = "Alientek DM40 multimeter (OpenDM40)"
VID, PID = 0x1209, 0xD040
STOCK_HINT = "No DM40 with OpenDM40 found on USB. Plug it in and switch it on (the stock firmware is not supported)."

OVERLOAD, NAN = 9.9e37, 9.91e37

_V = (0.06, 0.6, 6, 60, 600, 1000)
_A = (0.0006, 0.006, 0.06, 0.6, 6, 10)


@dataclass(frozen=True)
class Function:
    key: str  # name on the command line
    scpi: str  # as FUNCtion? and CONFigure name it
    title: str
    unit: str
    ranges: tuple = ()


FUNCTIONS = {
    f.key: f
    for f in (
        Function("dcv", "VOLT", "DC voltage", "V", _V),
        Function("acv", "VOLT:AC", "AC voltage", "V", _V),
        Function("acdcv", "VOLT:ACDC", "AC+DC voltage", "V", _V),
        Function("autov", "VOLT:AUTO", "Voltage, AC or DC", "V", _V),
        Function("dci", "CURR", "DC current", "A", _A),
        Function("aci", "CURR:AC", "AC current", "A", _A),
        Function("acdci", "CURR:ACDC", "AC+DC current", "A", _A),
        Function("autoi", "CURR:AUTO", "Current, AC or DC", "A", _A),
        Function("res", "RES", "Resistance", "Ω", (60, 600, 6e3, 6e4, 6e5, 6e6, 6e7)),
        Function("cont", "CONT", "Continuity", "Ω"),
        Function("diode", "DIOD", "Diode", "V"),
        Function("cap", "CAP", "Capacitance", "F", (6e-8, 6e-7, 6e-6, 6e-5, 6e-4, 6e-3, 6e-2)),
        Function("freq", "FREQ", "Frequency", "Hz"),
        Function("temp", "TEMP", "Temperature", "°C"),
        Function("power", "POW", "Power", "W"),
    )
}
_BY_SCPI = {f.scpi: f for f in FUNCTIONS.values()}
RATES = {"slow": "SLOW", "medium": "MED", "fast": "FAST"}
SENSORS = {  # name: (as the meter calls it, title)
    "k": ("TCK", "K thermocouple"),
    "pt100": ("PT100", "PT100"),
    "pt1000": ("PT1000", "PT1000"),
    "ntc10k-3950": ("NTC10K3950", "NTC 10 kΩ, B 3950"),
    "ntc10k-3435": ("NTC10K3435", "NTC 10 kΩ, B 3435"),
    "ntc100k-3950": ("NTC100K3950", "NTC 100 kΩ, B 3950"),
    "ntc-user": ("NTCUSER", "NTC set on the meter"),
}
COUPLINGS = {"dc": "DC", "ac": "AC", "acdc": "ACDC"}  # of the power meter
# FETCh:POWer:ALL? in its order; the first is the reading itself.
POWER = (
    "real_w", "apparent_va", "reactive_var", "power_factor", "voltage_v", "current_a", "frequency_hz", "energy_wh",
    "energy_time_s", "dc_voltage_v", "dc_current_a", "energy_vah", "burden_v",
)
COLUMNS = ["time", "elapsed_s", "function", "value", "unit", "status", "range", "alert"]
POWER_COLUMNS = list(POWER[1:])
WIRING = (
    "Power meter wiring: break the return (−) wire. Load − goes to the A jack, COM to the source's −, "
    "and V to the + wire on the source side. 10 A at most."
)

ALERTS = {
    "OVERLOAD": "Current input overloaded",
    "AJACK": "A lead is in the A jack while not measuring current",
    "APROT": "A jack protection is active",
    "VJACK": "Voltage on V/Ω while measuring current",
    "LIVE": "The circuit is powered",
    "DC": "The input has DC on it",
    "AC": "The input has AC on it",
    "FUSE": "No current for 60 s: check the fuse and leads",
}

_PREFIXES = {-12: "p", -9: "n", -6: "µ", -3: "m", 0: "", 3: "k", 6: "M"}


@dataclass(frozen=True)
class Reading:
    time: datetime
    function: str
    status: str  # ok, overload, no_reading, logging
    value: float | None  # in `unit`, None unless status is ok
    unit: str
    range: float | None = None
    autorange: bool | None = None
    resolution: float | None = None
    alert: str | None = None
    lower: float | None = None  # the limits set on the meter, while its limit check is on
    upper: float | None = None
    limit: str | None = None  # low, high or ok; None without limits or a value
    sensor: str | None = None  # of a temperature
    power: dict | None = None  # the rest of the power meter's values, by the names in POWER

    @property
    def title(self):
        return FUNCTIONS[self.function].title

    @property
    def number_and_unit(self):
        """As a meter shows it: ("3.29871", "V"), ("12.04", "mV"), ("OL", "V")."""
        if self.value is None:
            return {"overload": "OL"}.get(self.status, "----"), self.unit
        return format_value(self.value, self.unit, self.range, self.resolution)

    @property
    def text(self):
        number, unit = self.number_and_unit
        return f"{number} {unit}"

    @property
    def limits_text(self):
        """The limits and how the reading compares, for people."""
        if self.lower is None and self.upper is None:
            return f"No limits for {self.title}"
        show = lambda v: " ".join(format_value(v, self.unit))
        parts = [f"{word} {show(v)}" for word, v in (("below", self.lower), ("above", self.upper)) if v is not None]
        state = {"low": "too low", "high": "too high", "ok": "within the limits"}.get(self.limit, "no reading")
        return f"{self.title}: alarm {' or '.join(parts)}; now {self.text}, {state}"

    def as_dict(self):
        return {
            "time": self.time.isoformat(timespec="milliseconds"),
            "function": self.function,
            "status": self.status,
            "value": self.value,
            "unit": self.unit,
            "text": self.text,
            "range": self.range,
            "autorange": self.autorange,
            "alert": self.alert,
            "limit": self.limit,
        } | ({"lower": self.lower, "upper": self.upper} if self.limit else {}) | (
            {"sensor": self.sensor} if self.function == "temp" else {}) | ({"power": self.power} if self.function == "power" else {})

    def csv_row(self):
        """The values for COLUMNS and POWER_COLUMNS, after the two times."""
        more = ["" if self.power is None or self.power[k] is None else repr(self.power[k]) for k in POWER_COLUMNS]
        return [
            self.function, "" if self.value is None else repr(self.value), self.unit, self.status,
            "" if self.range is None else f"{self.range:g}", self.alert or "", *more,
        ]


def _prefix_exp(value):
    if not value:
        return 0
    # A range of 0.06 V is the "60 mV" range, 600 V stays in volts.
    return max(-12, min(6, 3 * math.floor(math.log10(abs(value)) / 3 + 1e-9)))


def _digits(value, decimals):
    text = f"{value:.{decimals}f}"
    return text.removeprefix("-") if float(text) == 0 else text  # no "-0.000"


def format_value(value, unit, range_=None, resolution=None):
    if unit in ("°C", "°F"):
        return _digits(value, 1), unit
    exp = _prefix_exp(range_ or value)
    if unit in ("Ω", "Hz"):
        exp = max(exp, 0)  # nobody reads mΩ or mHz on a hand meter
    if resolution:
        decimals = max(0, min(9, exp - round(math.log10(resolution))))
    else:
        scaled = abs(value) / 10**exp
        decimals = 4 if scaled < 10 else 3 if scaled < 100 else 2
    return _digits(value / 10**exp, decimals), _PREFIXES[exp] + unit


def _number(text):
    try:
        return float(text)
    except ValueError:
        return None


def _present(text):
    """A number, or None for the meter's "overload" and "no value"."""
    value = _number(text)
    return None if value is None or not abs(value) < OVERLOAD * 0.9999 else value


# One message, so all of it belongs to the same moment. An :AUTO? query of a
# function that is not selected answers 1, so "all 1" means autorange.
_READ = "CONF?;SYST:ALER?;UNIT:TEMP?;LOG:STAT?;VOLT:RANG:AUTO?;CURR:RANG:AUTO?;RES:RANG:AUTO?;CAP:RANG:AUTO?;" \
        "TEMP:TRAN?;CALC:LIM:STAT?;CALC:LIM:LOW?;CALC:LIM:UPP?;READ?"
_CONF = re.compile(r'"([A-Z:]+)(?: ([^,"]+),([^"]+))?"')


def parse_reading(reply, now):
    fields = reply.split(";")
    conf = _CONF.fullmatch(fields[0])
    if len(fields) != 13 or not conf or conf[1] not in _BY_SCPI:
        raise InstrumentError(f"Unexpected reply from the meter: {reply[:80]!r}")
    func = _BY_SCPI[conf[1]]
    alert, temp_unit, logging, *autos, sensor, limiting, lower, upper, raw = fields[1:]
    value = _number(raw)
    if logging == "1":
        status = "logging"  # the meter answers "overload" then, which it is not
    elif value is None or value >= NAN * 0.9999:
        status = "no_reading"
    elif abs(value) >= OVERLOAD * 0.9999:
        status = "overload"
    else:
        status = "ok"
    has_range = bool(func.ranges)
    lower, upper = (_present(x) if limiting == "1" else None for x in (lower, upper))
    limit = None
    if status in ("ok", "overload") and (lower, upper) != (None, None):
        limit = "low" if lower is not None and value < lower else "high" if upper is not None and value > upper else "ok"
    return Reading(
        time=now,
        function=func.key,
        status=status,
        value=value if status == "ok" else None,
        unit="°F" if func.key == "temp" and temp_unit == "F" else func.unit,
        range=_number(conf[2] or ""),
        autorange=all(a == "1" for a in autos) if has_range else None,
        resolution=_number(conf[3] or ""),
        alert=None if alert == "NONE" else alert,
        lower=lower, upper=upper, limit=limit,
        sensor=next((k for k, v in SENSORS.items() if v[0] == sensor), sensor) if func.key == "temp" else None,
    )


def parse_power(reply):
    values = reply.split(",")
    if len(values) != len(POWER):
        raise InstrumentError(f"Unexpected reply from the power meter: {reply[:80]!r}")
    return dict(zip(POWER, map(_present, values)))


def power_text(power):
    """{name: value with its unit} of the power meter's values there are, for people."""
    units = {
        "voltage_v": ("Voltage", "V"), "current_a": ("Current", "A"), "apparent_va": ("Apparent power", "VA"),
        "reactive_var": ("Reactive power", "var"), "power_factor": ("Power factor", ""), "frequency_hz": ("Frequency", "Hz"),
        "energy_wh": ("Energy", "Wh"), "energy_time_s": ("Counted for", "s"),
    }
    out = {}
    for key, (name, unit) in units.items():
        if (v := power.get(key)) is None:
            continue
        if key == "energy_time_s":
            out[name] = f"{int(v) // 3600}:{int(v) // 60 % 60:02}:{int(v) % 60:02}"
        else:
            out[name] = f"{v:.3f}" if not unit else " ".join(format_value(v, unit))
    if power.get("coupling"):
        out["Coupling"] = {"dc": "DC", "ac": "AC", "acdc": "AC+DC"}[power["coupling"]]
    return out


def columns(function):
    """The CSV columns for a recording that starts with this function."""
    return COLUMNS + (POWER_COLUMNS if function == "power" else [])


class Dm40:
    def __init__(self, transport, server=None, shared=False, bluetooth=False):
        self._transport = transport
        self._server = server
        self.shared = shared  # True when another program holds the link
        self.bluetooth = bluetooth  # slower, and some commands need USB
        self._set_lock = threading.Lock()
        self.scope = Scope(self)
        self.generator = Generator(self)
        self.files = Files(self)

    def scpi(self, message, timeout=8.0):
        """Send a vetted message; its reply, or None if it holds no query."""
        dm40_guard.check(message)
        return self._transport.query(message, timeout)

    def scpi_bytes(self, message, timeout=8.0):
        """The same for a reply that holds a binary block."""
        dm40_guard.check(message)
        return self._transport.query_bytes(message, timeout)

    def info(self):
        maker, model, serial, firmware = (self.scpi("*IDN?").split(",") + [""] * 4)[:4]
        return {"device": NAME, "maker": maker, "model": model, "serial": serial, "firmware": firmware,
                "connection": "bluetooth" if self.bluetooth else "usb"}

    def read(self):
        """The next fresh reading (0.1 to 0.4 s, up to 4 s after a function change)."""
        reading = parse_reading(self.scpi(_READ), datetime.now().astimezone())
        if reading.function == "power" and reading.status != "logging":
            reply = self.scpi("FETC:POW:ALL?;POW:COUP?")
            if "," in reply:  # else someone just chose another function on the meter
                values, _, coupling = reply.partition(";")
                power = parse_power(values) | {"coupling": {v: k for k, v in COUPLINGS.items()}.get(coupling)}
                reading = replace(reading, power=power)
        return reading

    def function(self):
        """The key of the function that is selected."""
        conf = _CONF.fullmatch(self.scpi("CONF?"))
        return _BY_SCPI[conf[1]].key if conf and conf[1] in _BY_SCPI else None

    def apply(self, command):
        """Send a setting and raise if the meter did not accept it."""
        with self._set_lock:
            reply = self.scpi(f"*CLS;{command};SYST:ERR?")
        code, _, text = reply.partition(",")
        if code.strip() not in ("0", "+0"):
            text = text.strip('"')
            raise InstrumentError(f"The meter refused {command}: {text}.")

    def set_function(self, key, range_=None):
        func = FUNCTIONS[key]
        if range_ is None:
            self.apply(f"CONF:{func.scpi}")
            return
        if not func.ranges:
            raise InstrumentError(f"{func.title} has no ranges to choose from.")
        if not math.isfinite(range_) or range_ <= 0:
            raise InstrumentError("A range must be above 0.")
        self.apply(f"CONF:{func.scpi} {range_:.6G}")

    def sensor(self):
        """The key of the temperature sensor that is selected."""
        code = self.scpi("TEMP:TRAN?")
        return next((k for k, v in SENSORS.items() if v[0] == code), code)

    def set_sensor(self, key):
        """Choose the temperature sensor. The meter remembers it."""
        self.apply(f"TEMP:TRAN {SENSORS[key][0]}")

    def set_limits(self, lower=None, upper=None):
        """Limits for the function that is selected, in its plain unit. Without any: none."""
        given = [x for x in (lower, upper) if x is not None]
        if not all(math.isfinite(x) and abs(x) < 1e30 for x in given):
            raise InstrumentError("A limit must be a number.")
        if len(given) == 2 and not lower < upper:
            raise InstrumentError("The lower limit must be below the upper one.")
        commands = ["CALC:LIM:CLE", "CALC:LIM:STAT OFF"]
        if lower is not None:
            commands.append(f"CALC:LIM:LOW {lower:.7G}")
        if upper is not None:
            commands.append(f"CALC:LIM:UPP {upper:.7G}")
        self.apply(";".join(commands))

    def set_power(self, coupling=None, reset_energy=False):
        """The power meter's coupling (dc, ac, acdc), and its energy count from 0 again."""
        if self.function() != "power":
            raise InstrumentError("The meter does not show its power meter. Choose Power first.")
        commands = [f"POW:COUP {COUPLINGS[coupling]}"] if coupling else []
        if reset_energy:
            commands.append("POW:ENER:RES")
        if commands:
            self.apply(";".join(commands))

    def rate(self):
        return self.scpi("RATE?")

    def set_rate(self, key):
        self.apply(f"RATE {RATES[key]}")

    @property
    def in_use(self):
        """Whether another program is going through this one."""
        return self._server is not None and self._server.in_use

    @property
    def alive(self):
        return getattr(self._transport, "alive", True)

    def close(self):
        if self._server:
            self._server.close()
        self._transport.close()


def _socket(dev):
    return share.socket_path(f"dm40-{dev.bus}-{dev.address}")


def list_connected():
    return [{"device": NAME, "title": TITLE, "usb": f"{d.bus}-{d.address}"} for d in usbtmc.find(VID, PID)]


def open_device(serve=False, simulate=False, bluetooth=False, stop=None):
    """Open the first connected meter.

    If another program has it, go through that program. With `serve`, let other
    programs go through this one. `stop`, an Event, ends a search over Bluetooth.
    """
    if simulate:
        return Dm40(SimDm40(), bluetooth=bluetooth)
    if bluetooth:
        return _open_bluetooth(serve, stop)
    found = usbtmc.find(VID, PID)
    if not found:
        raise DeviceNotFound(STOCK_HINT)
    path = _socket(found[0])
    try:
        link = usbtmc.UsbTmc(found[0])
    except DeviceBusy:
        if not share.SUPPORTED:
            raise
        return Dm40(share.SharedLink(path), shared=True)
    return Dm40(link, _share(link, path) if serve else None)


def _share(link, path):
    if not share.SUPPORTED:
        return None
    try:
        return share.ShareServer(link, path, dm40_guard.check)
    except OSError as e:
        print(f"Note: other programs cannot share the meter ({e}).", file=sys.stderr)
        return None


def _open_bluetooth(serve, stop):
    path = share.socket_path("dm40-bluetooth")
    if share.SUPPORTED:
        try:
            return Dm40(share.SharedLink(path), shared=True, bluetooth=True)
        except DeviceBusy:
            pass  # no program has the connection
    if bridge.NEEDED:
        return Dm40(bridge.connect(path), bluetooth=True)
    link = ble.Ble(stop)
    return Dm40(link, _share(link, path) if serve else None, bluetooth=True)
