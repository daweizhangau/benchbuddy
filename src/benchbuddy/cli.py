"""`benchbuddy`: command line for people, scripts and AI assistants."""

import argparse
import getpass
import json
import os
import re
import signal
import sys
import threading
import time

from . import __version__, bridge, homeassistant
from .csvlog import CsvLog
from .devices import DEVICES, dl16, dm40, hp15, uart
from .devices import dm40_files as files_of
from .devices import dm40_scope as ds
from .errors import CompanionError

EPILOG = """examples:
  benchbuddy list                         what is connected
  benchbuddy dm40 read                    one reading
  benchbuddy dm40 read --json             the same as JSON, for scripts and AI
  benchbuddy dm40 set dcv --range 6       DC voltage, 6 V range
  benchbuddy dm40 watch -i 1              a reading every second until Ctrl-C
  benchbuddy dm40 log bench.csv -d 60     one minute to a CSV file
  benchbuddy dm40 limits --above 3.4 --below 3.2    have readings checked
  benchbuddy dm40 files                   recordings and screenshots on the meter
  benchbuddy dm40 get LOG001.CSV          copy one to this computer
  benchbuddy dm40 scope --time 1ms --volts 500mV    set up the oscilloscope
  benchbuddy dm40 capture wave.csv        its whole record as time and volts
  benchbuddy dm40 decode --baud 9600 --wait 10     wait for a serial message and show its bytes
  benchbuddy dm40 gen --wave sine --freq 1k --vpp 1       set up the generator
  benchbuddy dm40 gen on                  switch its output on
  benchbuddy dm40 read --bluetooth        without the USB cable
  benchbuddy dl16 capture                 what the logic analyzer sees on each channel
  benchbuddy dl16 capture bus.sr --rate 20M --time 50ms   save it for PulseView
  benchbuddy dl16 capture --trigger 1=falling --decode uart:rx=1,baud=9600
  benchbuddy dl16 record long.sr --rate 1M --channels 0-3   until Ctrl-C
  benchbuddy hp15 watch                   the hot plate's temperature
  benchbuddy hp15 set --t1 200 --soldering 235,90    its settings, while it is not heating
  benchbuddy homeassistant setup --host homeassistant.local --user bench    show the hot plate there
  benchbuddy homeassistant run            keep it up to date without the window
  benchbuddy gui                          the window
  benchbuddy mcp                          for AI apps; see docs/ai-guide.md

exit codes: 0 fine, 1 error (the reason is on stderr, or in "error" with --json),
2 wrong usage
"""


def _positive(text):
    v = float(text)
    if not v > 0:
        raise argparse.ArgumentTypeError("must be above 0")
    return v


def _count(text):
    v = int(text)
    if v < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return v


def _quantity(text):
    try:
        return ds.quantity(text)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from None


def _offset(text):
    return "auto" if text == "auto" else _quantity(text)


def _with(parse):
    """An argument type from a function that raises ValueError."""

    def convert(text):
        try:
            return parse(text)
        except ValueError as e:
            raise argparse.ArgumentTypeError(str(e)) from None

    return convert


def _stage(text):
    parts = [int(x) if x.strip() else None for x in text.split(",")]
    if len(parts) != 2:
        raise ValueError("give °C,seconds, such as 230,90")
    return tuple(parts)


def build_parser():
    p = argparse.ArgumentParser(
        prog="benchbuddy", description="Read and control Alientek bench tools.",
        epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="command", required=True)

    js = argparse.ArgumentParser(add_help=False)
    js.add_argument("--json", action="store_true", help="machine-readable output, one JSON object per line")
    sim = argparse.ArgumentParser(add_help=False)
    sim.add_argument("--sim", action="store_true", help="use a simulated meter")

    sim.add_argument("--bluetooth", action="store_true", help="connect over Bluetooth instead of USB")

    sub.add_parser("list", parents=[js], help="show instruments connected over USB")
    sub.add_parser("gui", parents=[sim], help="open the window")
    sub.add_parser("mcp", parents=[sim], help="serve the instruments to an AI app over MCP (the app starts this itself)")

    simulated = argparse.ArgumentParser(add_help=False)
    simulated.add_argument("--sim", action="store_true", help="use a simulated analyzer")
    logic = sub.add_parser("dl16", help="DL16 logic analyzer").add_subparsers(dest="action", required=True)
    logic.add_parser("info", parents=[js, simulated], help="model and firmware")
    a = logic.add_parser("capture", parents=[js, simulated], help="record the inputs once", epilog=dl16.GROUND_NOTE)
    a.add_argument("file", nargs="?", help="new file to save: .sr (PulseView), .vcd or .csv")
    a.add_argument("--rate", type=_quantity, default=20e6, help="samples a second, 1M to 250M (default 20M)")
    a.add_argument("--time", type=_quantity, default=0.1, help="how long to record, such as 5ms (default 100ms)")
    a.add_argument("--channels", type=_with(dl16.parse_channels), default=tuple(dl16.CHANNELS), help="such as 0-3,8 (default all, 0-15)")
    a.add_argument("--threshold", type=_quantity, default=1.6, help="volts above which an input is high (default 1.6)")
    a.add_argument("--trigger", type=_with(dl16.parse_trigger), action="append", default=[], metavar="CHANNEL=KIND",
                   help=f"start on this, such as 2=rising ({', '.join(dl16.TRIGGERS)}); repeat it to need several at once")
    a.add_argument("--before", type=float, default=10, metavar="PERCENT", help="part of the recording from before the trigger (default 10)")
    a.add_argument("--wait", type=_positive, default=10, metavar="SECONDS", help="how long to wait for the trigger (default 10)")
    a.add_argument("--decode", type=_with(dl16.parse_decoder), action="append", default=[], metavar="DECODER",
                   help="uart:rx=1,baud=9600 or i2c:scl=0,sda=1 or spi:clk=0,mosi=1,miso=2,cs=3,mode=0; can be repeated")

    c = logic.add_parser("record", parents=[js, simulated], help="record the inputs without a gap until Ctrl-C", epilog=dl16.GROUND_NOTE)
    c.add_argument("file", nargs="?", help="new file to save: .sr (PulseView), .vcd or .csv")
    c.add_argument("--rate", type=_quantity, default=1e6, help="samples a second (default 1M); rate x channels can be up to 320M")
    c.add_argument("--time", type=_quantity, help="stop after this long, such as 60 (default: Ctrl-C, or the longest that fits)")
    c.add_argument("--channels", type=_with(dl16.parse_channels), default=tuple(dl16.CHANNELS), help="such as 0-3,8 (default all, 0-15)")
    c.add_argument("--threshold", type=_quantity, default=1.6, help="volts above which an input is high (default 1.6)")
    c.add_argument("--decode", type=_with(dl16.parse_decoder), action="append", default=[], metavar="DECODER", help="as for capture")

    plate_sim = argparse.ArgumentParser(add_help=False)
    plate_sim.add_argument("--sim", action="store_true", help="use a simulated hot plate")
    plate = sub.add_parser("hp15", help="HP15 hot plate, over Bluetooth").add_subparsers(dest="action", required=True)
    plate.add_parser("info", parents=[js, plate_sim], help="its firmware, presets T1 to T3 and reflow profile")
    plate.add_parser("read", parents=[js, plate_sim], help="temperature and state")
    for name, text in (("watch", "show the temperature until Ctrl-C"), ("log", "record the temperature to a new CSV file")):
        w = plate.add_parser(name, parents=[js, plate_sim], help=text)
        if name == "log":
            w.add_argument("file")
        w.add_argument("-i", "--interval", type=_positive, default=1, help="seconds between readings (default 1)")
        w.add_argument("-n", "--count", type=_count, help="stop after this many")
        w.add_argument("-d", "--duration", type=_positive, help="stop after this many seconds")
    w = plate.add_parser(
        "set", parents=[js, plate_sim], help="change its settings while it is not heating",
        epilog="This never starts heating. Leave out a value to keep it, such as --soldering ,90 for the time only.",
    )
    for n in (1, 2, 3):
        w.add_argument(f"--t{n}", type=int, metavar="°C", help=f"preset T{n}, {hp15.PRESET_LIMITS[0]} to {hp15.PRESET_LIMITS[1]}")
    for stage, (t, s) in hp15.REFLOW_LIMITS.items():
        w.add_argument(f"--{stage}", type=_with(_stage), metavar="°C,SECONDS", help=f"reflow stage, {t[0]} to {t[1]} °C and {s[0]} to {s[1]} s")
    plate.add_parser("bluetooth-bridge", parents=[js, plate_sim])  # no help: started by bridge.py

    home = sub.add_parser("homeassistant", help="show the hot plate's state in Home Assistant, over MQTT; see docs/home-assistant.md")
    home = home.add_subparsers(dest="action", required=True)
    h = home.add_parser("setup", parents=[js], help="say where its MQTT broker is; the password is asked for",
                        epilog="To set it up from a script, give the password on standard input.")
    h.add_argument("--host", required=True, help="name or address of the broker, often that of Home Assistant, such as homeassistant.local")
    h.add_argument("--port", type=_count, help=f"default {homeassistant.PORT}, or {homeassistant.TLS_PORT} with --tls")
    h.add_argument("--user", default="", help="user name at the broker")
    h.add_argument("--tls", action="store_true", help="encrypt the connection")
    home.add_parser("status", parents=[js], help="what is set up, and whether the broker answers")
    home.add_parser("run", parents=[plate_sim], help="report the hot plate until Ctrl-C; the window does it by itself")
    home.add_parser("remove", parents=[js], help="take the plate out of Home Assistant and forget the settings")

    meter = sub.add_parser("dm40", help="DM40 multimeter (OpenDM40)").add_subparsers(dest="action", required=True)
    both = [js, sim]
    meter.add_parser("info", parents=both, help="model, serial number and firmware")
    r = meter.add_parser("read", parents=both, help="take readings")
    r.add_argument("-n", "--count", type=_count, default=1, help="how many (default 1)")
    for name, text in (("watch", "show readings until Ctrl-C"), ("log", "record readings to a new CSV file")):
        w = meter.add_parser(name, parents=both, help=text)
        if name == "log":
            w.add_argument("file")
        w.add_argument("-i", "--interval", type=_positive, help="seconds between readings (default: every reading)")
        w.add_argument("-n", "--count", type=_count, help="stop after this many")
        w.add_argument("-d", "--duration", type=_positive, help="stop after this many seconds")
        if name == "watch":
            w.add_argument("--relative", action="store_true", help="also show the difference to the first reading")
    s = meter.add_parser("set", parents=both, help="choose what to measure")
    s.add_argument("function", choices=list(dm40.FUNCTIONS), metavar="function", help=", ".join(dm40.FUNCTIONS))
    s.add_argument("--range", help="largest value to expect in V, A, ohm or F, or 'auto' (default)")
    q = meter.add_parser("power", parents=both, help="everything the power meter measures", epilog=dm40.WIRING)
    q.add_argument("--coupling", choices=list(dm40.COUPLINGS), help="what to measure; the meter remembers it")
    q.add_argument("--reset-energy", action="store_true", help="count the energy from 0 again")
    q = meter.add_parser("sensor", parents=both, help="show or set the temperature sensor (the meter remembers it)")
    q.add_argument("sensor", nargs="?", choices=list(dm40.SENSORS))
    q = meter.add_parser("limits", parents=both, help="show or set the limits of the function that is selected")
    q.add_argument("--above", type=_quantity, metavar="VALUE", help="a reading above this is high")
    q.add_argument("--below", type=_quantity, metavar="VALUE", help="a reading below this is low")
    q.add_argument("--off", action="store_true", help="remove the limits")
    meter.add_parser("files", parents=both, help="list the recordings, screenshots and scope captures on the meter")
    q = meter.add_parser("get", parents=both, help="copy one of them to this computer")
    q.add_argument("name", help="as `files` lists it, such as LOGS/LOG001.CSV")
    q.add_argument("file", nargs="?", help="new file (default: the same name here); a screenshot can be .png or .bmp")
    q = meter.add_parser("delete", parents=both, help="delete one of them on the meter, for good (USB only)")
    q.add_argument("name", help="as `files` lists it, such as SHOTS/S000.BMP")
    q.add_argument("--yes", action="store_true", help="do not ask")
    rt = meter.add_parser("rate", parents=both, help="show or set the reading rate (the meter remembers it)")
    rt.add_argument("rate", nargs="?", choices=list(dm40.RATES))
    o = meter.add_parser("scope", parents=both, help="show, set up, run or stop the oscilloscope (OSC jack)", epilog=ds.GROUND_NOTE)
    o.add_argument("do", nargs="?", choices=["show", "run", "stop", "single", "auto"], default="show",
                   help="auto presses the meter's AUTO key (its Oscilloscope page must be open)")
    o.add_argument("--time", type=_quantity, help="time per division, such as 1ms")
    o.add_argument("--volts", type=_quantity, help="volts per division at the probe tip, such as 500mV")
    o.add_argument("--offset", type=_quantity, help="volts added to move the trace up or down")
    o.add_argument("--level", type=_quantity, help="trigger level in volts")
    for name in ("coupling", "slope", "sweep", "source"):
        o.add_argument(f"--{name}", choices=list(ds.SETTINGS[name][1]))
    k = meter.add_parser("capture", parents=both, help="save the oscilloscope's whole record to a new CSV file", epilog=ds.GROUND_NOTE)
    k.add_argument("file", help="CSV file, or - for standard output")
    k.add_argument("--points", type=_count, help="thin it out to at most this many points (over Bluetooth 1000 is the most)")
    k.add_argument("--wait", type=_positive, metavar="SECONDS", help="wait this long for a single trigger first")
    u = meter.add_parser(
        "decode", parents=both, help="show the bytes of a serial line (UART) on the oscilloscope", epilog=ds.GROUND_NOTE,
    )
    u.add_argument("file", nargs="?", help="decode this capture (CSV) instead; needs no meter")
    u.add_argument("--baud", type=_count, required=True, help="such as 9600")
    u.add_argument("--wait", type=_positive, metavar="SECONDS", help="wait this long for a single trigger first")
    u.add_argument("--bits", type=int, choices=range(5, 10), default=8, help="data bits, 5 to 9 (default 8)")
    u.add_argument("--parity", choices=list(uart.PARITIES), default="none")
    u.add_argument("--stop", type=int, choices=(1, 2), default=1, help="stop bits (default 1)")
    u.add_argument("--invert", action="store_true", help="the line rests low, such as RS-232")
    u.add_argument("--level", type=_quantity, help="volts above which the line is high (default: the middle of the signal)")
    g = meter.add_parser("gen", parents=both, help="show, set up or switch the signal generator (OUT jack)", epilog=f"{ds.OUT_NOTE} {ds.GROUND_NOTE}")
    g.add_argument("output", nargs="?", choices=["on", "off"], help="switch the output; settings alone do not switch it")
    g.add_argument("--wave", choices=list(ds.WAVES))
    g.add_argument("--freq", type=_quantity, help="1 Hz to 50 kHz, squares to 10 MHz, such as 2.5k")
    g.add_argument("--vpp", type=_quantity, help="amplitude, 0 to 3 V peak to peak")
    g.add_argument("--offset", type=_offset, help="centre level in volts, or 'auto' for a wave from 0 V up")
    g.add_argument("--duty", type=_quantity, help="duty cycle of a square, 0 to 100 %%")
    meter.add_parser("bluetooth-bridge", parents=both)  # no help: started by bridge.py
    c = meter.add_parser("scpi", parents=both, help="send a SCPI message (only commands that are safe for the meter)")
    c.add_argument("message")
    return p


def _show(args, reading, first=None):
    """`first`: the reading to show the difference to."""
    relative = None
    if first and first.function == reading.function and None not in (first.value, reading.value):
        relative = reading.value - first.value
    if args.json:
        extra = {"relative": relative} if first else {}
        print(json.dumps(reading.as_dict() | extra, ensure_ascii=False), flush=True)
        return
    note = {"no_reading": "no reading yet", "logging": "the meter is busy with its own data logger"}.get(reading.status)
    alert = reading.alert and f"! {dm40.ALERTS.get(reading.alert, reading.alert)}"
    limit = {"low": "BELOW THE LIMIT", "high": "ABOVE THE LIMIT"}.get(reading.limit)
    change = relative is not None and "change " + " ".join(dm40.format_value(relative, reading.unit, reading.range, reading.resolution))
    print("  ".join(filter(None, [f"{reading.text:>14}", reading.title, change, limit, note, alert])), flush=True)


def _watch(args, meter):
    first = None

    def sink(r):
        nonlocal first
        if args.relative and r.value is not None and (first is None or first.function != r.function):
            first = r  # also after someone chose another function
        _show(args, r, first)

    _stream(args, meter, sink)


def _power(args, meter):
    if args.coupling or args.reset_energy:
        meter.set_power(args.coupling, args.reset_energy)
    r = meter.read()
    if r.function != "power":
        raise CompanionError("The meter does not show its power meter. Choose it with: benchbuddy dm40 set power")
    _show(args, r)
    if args.json:
        return
    for name, text in dm40.power_text(r.power or {}).items():
        print(f"{name:15} {text}")


def _limits(args, meter):
    if args.off or args.above is not None or args.below is not None:
        if args.off and (args.above is not None or args.below is not None):
            raise CompanionError("Give limits or --off, not both.")
        meter.set_limits(args.below, args.above)
    _show(args, meter.read()) if args.json else print(meter.read().limits_text)


def _files(args, meter):
    files, free = meter.files.list()
    if args.json:
        print(json.dumps({"files": [f.as_dict() for f in files], "free_bytes": free}))
        return
    for f in files:
        print(f"{f.name:20} {f.kind:14} {f.size / 1000:8.1f} kB on the meter")
    if not files:
        print("No recordings or screenshots on the meter.")


def _get(args, meter):
    path = args.file or files_of.suggested(args.name)
    pace, due = files_of.Pace(), time.monotonic() + 1

    def progress(count, total, _):
        nonlocal due
        if time.monotonic() >= due:
            due = time.monotonic() + 0.5
            print(f"\r{pace.text(count, total)}\033[K", end="", file=sys.stderr, flush=True)

    watched = sys.stderr.isatty() and not args.json
    try:
        size = meter.files.save(args.name, path, progress if watched else None)
    finally:
        if watched:
            print("\r\033[K", end="", file=sys.stderr, flush=True)
    print(json.dumps({"file": path, "bytes": size}) if args.json else f"Saved to {path}")


def _delete(args, meter):
    if not args.yes:
        if args.json or not sys.stdin.isatty():
            raise CompanionError("Deleting cannot be undone. Add --yes if it is meant.")
        if input(f"Delete {args.name} on the meter? This cannot be undone. [y/N] ").strip().lower() not in ("y", "yes"):
            print("Nothing was deleted.")
            return
    meter.files.delete(args.name)
    print(json.dumps({"deleted": args.name}) if args.json else f"Deleted {args.name}")


def _scope(args, scope):
    changes = {n: getattr(args, n) for n in ds.SETTINGS if getattr(args, n) is not None}
    if changes:
        scope.set(**changes)
    if args.do != "show":
        getattr(scope, args.do)()
    s, m = scope.read()
    if args.json:
        print(json.dumps(s | {"measurements": m}))
        return

    def eng(v, unit):
        return "----" if v is None else " ".join(dm40.format_value(v, unit))

    print(f"{ds.STATES.get(s['state'], s['state'])}, {eng(s['sample_rate'], 'S/s')}")
    print(f"time {eng(s['time'], 's')}/div   volts {eng(s['volts'], 'V')}/div   {s['coupling']} coupling   offset {eng(s['offset'], 'V')}")
    print(f"trigger {s['source']} {s['slope']} at {eng(s['level'], 'V')}, {s['sweep']} sweep")
    if s["state"] == "WAIT":
        print("No measurements until it triggers")
        return
    print(f"Vpp {eng(m['vpp'], 'V')}   mean {eng(m['mean'], 'V')}   RMS {eng(m['rms'], 'V')}   frequency {eng(m['frequency'], 'Hz')}")


def _decode(args, scope=None):
    options = {n: getattr(args, n) for n in ("bits", "parity", "stop", "invert", "level")}
    if scope:
        s = scope.serial(args.baud, args.wait, **options)
    elif args.wait:
        raise CompanionError("--wait is for the meter. Leave it out to decode a file.")
    else:
        s = uart.decode(*uart.load(args.file), args.baud, **options)
    if args.json:
        print(json.dumps(s.as_dict()))
        return
    print(f"{len(s.items)} bytes at {s.baud} baud, {s.form}, level {' '.join(dm40.format_value(s.level, 'V'))}")
    if s.items:
        print(f"hex   {s.hex}\ntext  {s.text}")
    if s.errors:
        print(f"Note: {s.errors} of them have a wrong stop bit or parity. Check the baud rate, and --invert if the line rests low.", file=sys.stderr)
    if s.cut:
        print("Note: a message seems to begin or end outside the capture, so bytes there may be missing or wrong.", file=sys.stderr)


def _capture(args, scope):
    to_stdout = args.file == "-"
    if to_stdout and args.json:
        raise CompanionError("--json needs a file name, not '-'.")
    if not to_stdout and os.path.exists(args.file):
        raise CompanionError(f"{args.file} already exists. Choose another name.")
    w = scope.capture(args.points, args.wait)
    try:
        w.write(sys.stdout) if to_stdout else w.save(args.file)
    except BrokenPipeError:
        raise
    except OSError as e:
        raise CompanionError(f"Cannot write {args.file}: {e.strerror}.") from None
    if args.json:
        print(json.dumps({
            "file": args.file, "points": len(w.volts), "start_s": w.start, "step_s": w.step,
            "min_v": min(w.volts), "max_v": max(w.volts), "clipped": w.clipped,
        }))
        return
    print(f"{len(w.volts)} points, one every {' '.join(dm40.format_value(w.step, 's'))}", file=sys.stderr)
    if w.clipped:
        print("Note: the signal goes past the converter's limits. Use more volts per division.", file=sys.stderr)


def _stream(args, meter, sink):
    start = due = time.monotonic()
    n = 0
    while True:
        asked = time.monotonic()
        sink(meter.read())
        n += 1
        now = time.monotonic()
        if (args.count and n >= args.count) or (args.duration and now - start >= args.duration):
            return
        if args.interval:
            due = max(due + args.interval, now)
            if args.duration and due - start > args.duration:
                time.sleep(max(0, start + args.duration - now))
                return
        else:
            due = max(now, asked + 0.05)  # some states answer at once
        time.sleep(due - now)


def _record(args, device, columns, show):
    try:
        log = CsvLog(args.file, columns)
    except FileExistsError:
        raise CompanionError(f"{args.file} already exists. Choose another name.") from None
    except OSError as e:
        raise CompanionError(f"Cannot write {args.file}: {e.strerror}.") from None

    def sink(r):
        log.add(r)
        show(r)

    try:
        _stream(args, device, sink)
    finally:
        log.close()
        print(f"{log.rows} readings in {args.file}", file=sys.stderr)


def _hp15(args):
    hold = args.action == "bluetooth-bridge"

    def show(s):
        print(json.dumps(s.as_dict(), ensure_ascii=False) if args.json else s.text, flush=True)

    plate = hp15.open_device(serve=hold or args.action in ("watch", "log"), simulate=args.sim)
    try:
        if hold:
            bridge.serve(plate)
        elif args.action in ("info", "set"):
            if args.action == "set":
                stages = {s: getattr(args, s) for s in hp15.STAGES if getattr(args, s)}
                presets = {n: t for n in (1, 2, 3) if (t := getattr(args, f"t{n}")) is not None}
                if not stages and not presets:
                    raise CompanionError("Say what to change, such as --t1 200.")
                for n, t in presets.items():
                    plate.set_preset(n, t)
                if stages:
                    plate.set_reflow(stages)
            info = plate.info()
            if args.json:
                print(json.dumps(info))
                return
            if info["version"]:
                print(f"{'firmware':10} {info['version']['firmware']}")
            for name, t in info["presets_c"].items():
                print(f"{name:10} {t} °C")
            for stage, v in info["reflow"].items():
                print(f"{stage:10} {v['temperature_c']} °C, {v['time_s']} s")
        elif args.action == "read":
            show(plate.read())
        elif args.action == "watch":
            _stream(args, plate, show)
        else:
            _record(args, plate, hp15.COLUMNS, show)
    finally:
        plate.close()


def _homeassistant(args):
    def done(text, **more):
        print(json.dumps(more) if args.json else text)

    config = homeassistant.load() if args.action != "setup" else None
    if args.action == "setup":
        try:
            old = {"id": homeassistant.load().id}
        except (AttributeError, CompanionError):  # none, or damaged
            old = {}
        password = ""
        if args.user:
            password = getpass.getpass("Password at the MQTT broker: ") if sys.stdin.isatty() else sys.stdin.readline().rstrip("\r\n")
        port = args.port or (homeassistant.TLS_PORT if args.tls else homeassistant.PORT)
        config = homeassistant.Config(args.host, port, args.user, password, args.tls, **old)
        homeassistant.test(config)
        homeassistant.save(config)
        done("Saved. Open the window or use `benchbuddy homeassistant run`, and the plate shows up in Home Assistant.", configured=True, broker_ok=True)
    elif args.action == "status" and not config:
        done("Not set up.", configured=False)
    elif not config:
        raise CompanionError("Home Assistant is not set up. Use `benchbuddy homeassistant setup`, or Settings in the window.")
    elif args.action == "status":
        homeassistant.test(config)
        done(f"Set up with {config.host}, port {config.port}. The broker answers.", configured=True, broker_ok=True, host=config.host, port=config.port)
    elif args.action == "remove":
        text = homeassistant.switch_off(config)
        done(text, configured=False, message=text)
    else:
        signal.signal(signal.SIGTERM, signal.default_int_handler)  # also say goodbye when a service manager stops it
        homeassistant.run(config, args.sim, lambda text: print(text, file=sys.stderr, flush=True))


def _dm40(args):
    hold = args.action == "bluetooth-bridge"
    with_others = hold or args.action in ("watch", "log")
    if args.action == "set" and args.range not in (None, "auto"):
        try:
            range_ = float(args.range)
        except ValueError:
            raise CompanionError("--range takes a number such as 6 or 0.6, or 'auto'.") from None
    else:
        range_ = None
    if args.action == "decode" and args.file:
        return _decode(args)
    meter = dm40.open_device(serve=with_others, simulate=args.sim, bluetooth=args.bluetooth or hold)
    try:
        if hold:
            bridge.serve(meter)
        elif args.action == "info":
            info = meter.info()
            print(json.dumps(info) if args.json else "\n".join(f"{k:11} {v}" for k, v in info.items()))
        elif args.action == "read":
            for _ in range(args.count):
                _show(args, meter.read())
        elif args.action == "watch":
            _watch(args, meter)
        elif args.action == "log":
            _record(args, meter, dm40.columns(meter.function()), lambda r: _show(args, r))
        elif args.action == "set":
            meter.set_function(args.function, range_)
            _show(args, meter.read())
        elif args.action == "rate":
            if args.rate:
                meter.set_rate(args.rate)
            rate = {v: k for k, v in dm40.RATES.items()}.get(meter.rate(), "unknown")
            print(json.dumps({"rate": rate}) if args.json else rate)
        elif args.action == "sensor":
            if args.sensor:
                meter.set_sensor(args.sensor)
            sensor = meter.sensor()
            print(json.dumps({"sensor": sensor}) if args.json else sensor)
        elif args.action in ("power", "limits", "files", "get", "delete"):
            {"power": _power, "limits": _limits, "files": _files, "get": _get, "delete": _delete}[args.action](args, meter)
        elif args.action == "scope":
            _scope(args, meter.scope)
        elif args.action == "capture":
            _capture(args, meter.scope)
        elif args.action == "decode":
            _decode(args, meter.scope)
        elif args.action == "gen":
            on = {"on": True, "off": False}.get(args.output)
            state = meter.generator.set(args.wave, args.freq, args.vpp, args.offset, args.duty, on)
            print(json.dumps(state.as_dict()) if args.json else state.text)
        elif args.action == "scpi":
            reply = meter.scpi(args.message)
            if args.json:
                print(json.dumps({"reply": reply}))
            elif reply is not None:
                print(reply)
    finally:
        meter.close()


def _until_stopped(args, analyzer):
    """Ctrl-C ends the recording and keeps it."""
    stop, shown = threading.Event(), 0

    def progress(seconds, _):
        nonlocal shown
        if sys.stderr.isatty() and seconds - shown >= 1:
            shown = seconds
            print(f"\rRecording, {seconds:.0f} s. Ctrl-C stops and keeps it.", end="", file=sys.stderr, flush=True)

    old = signal.signal(signal.SIGINT, lambda *_: stop.set())
    try:
        rec = analyzer.record(round(args.rate), args.channels, args.threshold, args.time, stop, progress)
    finally:
        signal.signal(signal.SIGINT, old)
        if shown:
            print(file=sys.stderr)
    if rec.problem:
        print(f"Note: {rec.problem}", file=sys.stderr)
    return rec


def _dl16(args):
    if args.action != "info" and args.file:  # before recording for nothing
        if os.path.exists(args.file):
            raise CompanionError(f"{args.file} already exists. Choose another name.")
        if not args.file.lower().endswith(dl16.FORMATS):
            raise CompanionError("The file name must end in .sr (PulseView), .vcd or .csv.")
    analyzer = dl16.open_device(simulate=args.sim)
    try:
        if args.action == "info":
            info = analyzer.info()
            print(json.dumps(info) if args.json else "\n".join(f"{k:9} {v}" for k, v in info.items()))
            return
        if args.action == "record":
            rec = _until_stopped(args, analyzer)
        else:
            rec = analyzer.capture(
                round(args.rate), args.time, args.channels, args.threshold, dict(args.trigger), args.before, args.wait,
            )
    finally:
        analyzer.close()
    if args.file:
        rec.save(args.file)
    decoded = [{"decoder": d.kind, "pins": d.pins, "items": d.run(rec)} for d in args.decode]
    if args.json:
        print(json.dumps(rec.as_dict() | {"file": args.file} | ({"decoded": decoded} if decoded else {})))
        return

    def eng(v, unit):
        return " ".join(dm40.format_value(v, unit))

    print(f"{eng(rec.seconds, 's')} at {rec.rate // 1_000_000} MHz" + (f", trigger at {eng(rec.trigger / rec.rate, 's')}" if rec.trigger is not None else ""))
    for c, m in rec.summary().items():
        level = "high" if m["first_level"] else "low"
        text = f"{m['edges']} edges, high {m['high_percent']:g} %" if m["edges"] else f"always {level}"
        if m["frequency_hz"]:
            text += f", {eng(m['frequency_hz'], 'Hz')}"
        print(f"D{c:3} {text}")
    for d in decoded:
        lines = {}
        for i in d["items"]:
            lines.setdefault(i["line"], []).append(f"[{i['text']}: {i['error']}]" if i["error"] else i["text"])
        for line, texts in lines.items():
            print(f"{d['decoder']} {line}: {('' if d['decoder'] == 'uart' else ' ').join(texts)}")
        if not lines:
            print(f"{d['decoder']}: nothing decoded")
    if args.file:
        print(f"Saved to {args.file}", file=sys.stderr)


def _list(args):
    found = [d for module in DEVICES.values() for d in module.list_connected()]
    if args.json:
        print(json.dumps(found))
    elif found:
        for d in found:
            print(f"{d['device']:6} {d['title']}  (USB {d['usb']})")
    else:
        print("Nothing found.")


def _join_negative(argv):
    """`--below -500mV` as `--below=-500mV`: argparse would take -500mV for an option."""
    out = []
    for arg in argv:
        if out and re.fullmatch(r"--[a-z-]+", out[-1]) and re.match(r"-\.?\d", arg):
            out[-1] += "=" + arg
        else:
            out.append(arg)
    return out


def main(argv=None):
    args = build_parser().parse_args(_join_negative(sys.argv[1:] if argv is None else argv))
    try:
        if args.command == "list":
            _list(args)
        elif args.command == "gui":
            try:
                from .gui import run
            except ImportError as e:
                raise CompanionError(f"The window needs extra packages ({e.name}). See 'Install' in the README.") from e
            return run(simulate=args.sim, bluetooth=args.bluetooth)
        elif args.command == "mcp":
            try:
                from .mcp_server import create
            except ImportError as e:
                raise CompanionError(f"The MCP server needs extra packages ({e.name}) and Python 3.11. See 'Install' in the README.") from e
            create(simulate=args.sim, bluetooth=args.bluetooth).run()
        elif args.command == "dl16":
            _dl16(args)
        elif args.command == "hp15":
            _hp15(args)
        elif args.command == "homeassistant":
            _homeassistant(args)
        else:
            _dm40(args)
        return 0
    except KeyboardInterrupt:
        return 0
    except BrokenPipeError:
        sys.stderr.close()
        return 0
    except CompanionError as e:
        if getattr(args, "json", False):
            print(json.dumps({"error": e.kind, "message": str(e)}))
        else:
            print(f"benchbuddy: {e}", file=sys.stderr)
        return 1
