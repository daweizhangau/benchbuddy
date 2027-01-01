"""`benchbuddy mcp`: the instruments as tools for AI apps (Model Context Protocol).

A thin layer over the same device code as the command line, so the same limits
hold. Raw SCPI is left out: it would get around the permissions an AI app keeps
for each tool, such as asking before the generator is switched on. Like a
command, each call opens the instrument and lets go of it, so the window and the
command line can be used in between.
"""

import functools
import threading
import time
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import Field

from . import __version__
from .csvlog import CsvLog
from .devices import DEVICES, dl16, dm40, hp15, uart
from .devices import dm40_scope as ds
from .errors import CompanionError

INSTRUCTIONS = f"""BenchBuddy reads and controls real instruments on the user's bench: \
a DM40 multimeter with an oscilloscope (OSC jack) and a signal generator (OUT jack), a DL16 logic analyzer and an HP15 hot plate.

- Ask the user before dm40_generator_on, and before dm40_generator_set while the output is on: it is a real signal \
on a real circuit. Ask what OUT is connected to. The output stays on until it is switched off.
- Ask the user before changing the multimeter to current, resistance, continuity, diode or capacitance. \
You cannot move the leads or see the circuit.
- A multimeter value counts only when status is "ok". If alert is not null, stop and tell the user. \
limit is low or high when a reading is outside the limits set on the meter.
- {ds.GROUND_NOTE} {ds.OUT_NOTE}
- {dl16.GROUND_NOTE}
- Nothing here heats the HP15. Ask the user before changing its settings: \
they act the next time it heats, up to 350 °C. If hot is true, warn the user not to touch it.
- All numbers are in plain units: V, A, ohm, F, Hz, s."""

MAX_SECONDS = 45  # many apps give up on a call after a minute
MAX_ITEMS = 300  # decoded items in one answer

READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)
CHANGE = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)
OUTPUT = ToolAnnotations(read_only_hint=False, destructive_hint=True, open_world_hint=False)

Wait = Annotated[float, Field(gt=0, le=MAX_SECONDS)]


def _new_file(text, endings):
    path = Path(text).expanduser()
    if not path.is_absolute():
        raise CompanionError("Give the whole path of the file, such as ~/Desktop/capture.csv.")
    if path.suffix.lower() not in endings:
        raise CompanionError(f"The file name must end in {' or '.join(endings)}.")
    if path.exists():
        raise CompanionError(f"{path} already exists. Choose another name.")
    return path


def _saving(path, save):
    try:
        return save(path)
    except FileExistsError:
        raise CompanionError(f"{path} already exists. Choose another name.") from None
    except OSError as e:
        raise CompanionError(f"Cannot write {path}: {e.strerror}.") from None


def create(simulate=False, bluetooth=False):
    server = MCPServer("BenchBuddy", instructions=INSTRUCTIONS, version=__version__, log_level="WARNING")
    # An app may call several tools at once, but an instrument takes one program at a time.
    meter_lock, analyzer_lock, plate_lock = threading.Lock(), threading.Lock(), threading.Lock()

    def tool(annotations):
        def register(f):
            @functools.wraps(f)
            def call(*args, **kwargs):
                try:
                    return f(*args, **kwargs)
                except (CompanionError, ValueError) as e:
                    raise ToolError(f"{getattr(e, 'kind', 'error')}: {e}") from e

            return server.tool(annotations=annotations)(call)

        return register

    def with_meter(use):
        with meter_lock:
            meter = dm40.open_device(simulate=simulate, bluetooth=bluetooth)
            try:
                return use(meter)
            finally:
                meter.close()

    def with_analyzer(use):
        with analyzer_lock:
            analyzer = dl16.open_device(simulate=simulate)
            try:
                return use(analyzer)
            finally:
                analyzer.close()

    def with_plate(use):
        with plate_lock:
            plate = hp15.open_device(simulate=simulate)
            try:
                return use(plate)
            finally:
                plate.close()

    @tool(READ)
    def list_instruments() -> dict[str, Any]:
        """Which instruments are connected over USB. Instruments on Bluetooth, such as the HP15 hot plate, are not listed."""
        return {"instruments": [d for m in DEVICES.values() for d in m.list_connected()], "simulated": simulate}

    # Multimeter

    @tool(READ)
    def dm40_info() -> dict[str, Any]:
        """The multimeter's model, serial number, firmware and reading rate."""
        return with_meter(lambda m: m.info() | {"rate": {v: k for k, v in dm40.RATES.items()}.get(m.rate(), "unknown")})

    @tool(CHANGE)
    def dm40_read(
        count: Annotated[int, Field(ge=1, le=200, description="how many readings")] = 1,
        interval_s: Annotated[float, Field(ge=0, le=MAX_SECONDS, description="time between them; 0 is as fast as the meter goes")] = 0,
        file: Annotated[str | None, Field(description="also save them to this new .csv file (whole path)")] = None,
    ) -> dict[str, Any]:
        """Take multimeter readings with the function and range the meter has now.

        Changes nothing on the meter. `value` is null unless `status` is "ok"; the others are overload,
        no_reading and logging. `alert` is the meter's warning about a wrong or dangerous connection.
        Stops early after 45 seconds: compare the number of readings with `count`.
        """
        path = file and _new_file(file, (".csv",))

        def use(meter):
            log = _saving(path, lambda p: CsvLog(p, dm40.columns(meter.function()))) if path else None
            try:
                readings, start = [], time.monotonic()
                while True:
                    asked = time.monotonic()
                    r = meter.read()
                    readings.append(r.as_dict())
                    if log:
                        log.add(r)
                    due = asked + max(interval_s, 0.05)  # some states answer at once
                    if len(readings) >= count or max(due, time.monotonic()) - start > MAX_SECONDS:
                        return {"readings": readings, "file": path and str(path)}
                    time.sleep(max(0, due - time.monotonic()))
            finally:
                if log:
                    log.close()

        return with_meter(use)

    @tool(CHANGE)
    def dm40_set_function(
        function: Literal[tuple(dm40.FUNCTIONS)],
        range: Annotated[float | None, Field(gt=0, description="largest value to expect, in V, A, ohm or F; leave out for autorange")] = None,
    ) -> dict[str, Any]:
        """Choose what the multimeter measures, and return a first reading.

        dcv, acv, acdcv, autov: voltage. dci, aci, acdci, autoi: current. res, cont, diode, cap, freq, temp, power.
        The leads stay where they are: ask the user first for anything but voltage.
        """

        def use(meter):
            meter.set_function(function, range)
            return meter.read().as_dict()

        return with_meter(use)

    @tool(CHANGE)
    def dm40_set_rate(rate: Literal[tuple(dm40.RATES)]) -> dict[str, Any]:
        """Set the multimeter's reading rate. Slow is the most precise. The meter remembers it."""
        with_meter(lambda m: m.set_rate(rate))
        return {"rate": rate}

    @tool(CHANGE)
    def dm40_set_limits(
        lower: Annotated[float | None, Field(description="a reading below this is low; plain unit of the function")] = None,
        upper: Annotated[float | None, Field(description="a reading above this is high")] = None,
    ) -> dict[str, Any]:
        """Set the limits for the function the multimeter has now, and return a reading. Without any, the limits are removed.

        Each reading then says in `limit` whether it is low, high or ok. The meter shows it too.
        """

        def use(meter):
            meter.set_limits(lower, upper)
            return meter.read().as_dict()

        return with_meter(use)

    @tool(CHANGE)
    def dm40_set_sensor(sensor: Literal[tuple(dm40.SENSORS)]) -> dict[str, Any]:
        """Tell the multimeter which temperature sensor is connected: ask the user. The meter remembers it."""
        with_meter(lambda m: m.set_sensor(sensor))
        return {"sensor": sensor}

    @tool(CHANGE)
    def dm40_set_power(
        coupling: Annotated[Literal[tuple(dm40.COUPLINGS)] | None, Field(description="what the power meter measures")] = None,
        reset_energy: Annotated[bool, Field(description="count energy_wh and energy_time_s from 0 again: ask the user first")] = False,
    ) -> dict[str, Any]:
        """Change the power meter's coupling or restart its energy count, and return a reading.

        Works while the function is power. dm40_read then returns voltage, current, power factor and energy in `power`.
        """

        def use(meter):
            meter.set_power(coupling, reset_energy)
            return meter.read().as_dict()

        return with_meter(use)

    @tool(READ)
    def dm40_files() -> dict[str, Any]:
        """The recordings, screenshots and scope captures that were made on the meter itself."""

        def use(meter):
            files, free = meter.files.list()
            return {"files": [f.as_dict() for f in files], "free_bytes": free}

        return with_meter(use)

    @tool(CHANGE)
    def dm40_file_save(
        name: Annotated[str, Field(description="as dm40_files lists it, such as LOGS/LOG001.CSV")],
        file: Annotated[str, Field(description="new file (whole path): .csv, or .png or .bmp for a screenshot")],
    ) -> dict[str, Any]:
        """Copy one of the meter's files to this computer. Nothing changes on the meter, and there is no tool to delete there."""
        path = _new_file(file, (".csv", ".dlg", ".png", ".bmp"))
        return {"file": str(path), "bytes": with_meter(lambda m: m.files.save(name, path))}

    # Oscilloscope

    def scope_state(meter):
        s, m = meter.scope.read()
        return s | {"measurements": m}

    @tool(READ)
    def dm40_scope_read() -> dict[str, Any]:
        """The oscilloscope's settings and its measurements (Vpp, mean, RMS, frequency). Changes nothing.

        state: STOP stopped, WAIT waiting for a trigger, AUTO running without a trigger, TD triggered, RUN rolling.
        In WAIT all measurements are null, because the meter only has those of its previous capture. frequency is
        also null when the signal is too small to tell from noise (under 0.3 divisions).
        """
        return with_meter(scope_state)

    @tool(READ)
    def dm40_scope_waveform() -> dict[str, Any]:
        """The trace on the oscilloscope's screen: 400 points over 10 divisions. Changes nothing.

        Point i is at start_s + i * step_s, counted from the trigger. clipped: the signal goes past the
        converter's limits, so use more volts per division. old: the scope waits for a trigger and this is still
        its previous capture, not what the input does now.
        """
        w = with_meter(lambda m: m.scope.screen())
        return {"state": w.state, "old": w.old, "start_s": w.start, "step_s": w.step, "clipped": w.clipped, "volts": [float(f"{v:.4g}") for v in w.volts]}

    @tool(CHANGE)
    def dm40_scope_setup(
        time_per_div_s: float | None = None,
        volts_per_div: Annotated[float | None, Field(description="at the probe tip")] = None,
        offset_v: Annotated[float | None, Field(description="volts added to move the trace up or down")] = None,
        trigger_level_v: float | None = None,
        coupling: Literal["dc", "ac"] | None = None,
        slope: Literal["rising", "falling"] | None = None,
        sweep: Literal["auto", "normal", "single"] | None = None,
        source: Annotated[Literal["ch1", "gen"] | None, Field(description="what to trigger on: the input or the generator")] = None,
        action: Annotated[Literal["run", "stop", "single", "auto"] | None, Field(
            description="done after the settings; auto presses the meter's AUTO key (USB only, Oscilloscope page open)")] = None,
    ) -> dict[str, Any]:
        """Change the oscilloscope's settings, or run or stop it. Give only what should change.

        The meter picks the nearest step it has, so use the settings that come back.
        """
        given = {"time": time_per_div_s, "volts": volts_per_div, "offset": offset_v, "level": trigger_level_v,
                 "coupling": coupling, "slope": slope, "sweep": sweep, "source": source}

        def use(meter):
            meter.scope.set(**{k: v for k, v in given.items() if v is not None})
            if action:
                getattr(meter.scope, action)()
            return scope_state(meter)

        return with_meter(use)

    @tool(CHANGE)
    def dm40_scope_capture(
        file: Annotated[str, Field(description="new .csv file (whole path) with time_s and volts")],
        points: Annotated[int | None, Field(ge=1, description="thin it out to this many at most; default all, up to 44032 (1000 over Bluetooth)")] = None,
        wait_s: Annotated[Wait | None, Field(description="first wait this long for a single trigger; the scope then stays stopped")] = None,
    ) -> dict[str, Any]:
        """Save the oscilloscope's whole record to a file. A running scope pauses for it.

        To look at a signal without a file, use dm40_scope_waveform.
        """
        path = _new_file(file, (".csv",))
        w = with_meter(lambda m: m.scope.capture(points, wait_s))
        _saving(path, w.save)
        return {"file": str(path), "points": len(w.volts), "start_s": w.start, "step_s": w.step,
                "min_v": min(w.volts), "max_v": max(w.volts), "clipped": w.clipped}

    @tool(CHANGE)
    def dm40_scope_decode(
        baud: Annotated[int, Field(ge=1, le=10_000_000)],
        wait_s: Annotated[Wait | None, Field(description="first wait this long for a single trigger; the scope then stays stopped")] = None,
        bits: Annotated[int, Field(ge=5, le=9)] = 8,
        parity: Literal[tuple(uart.PARITIES)] = "none",
        stop_bits: Annotated[int, Field(ge=1, le=2)] = 1,
        invert: Annotated[bool, Field(description="true for a line that rests low, such as RS-232")] = False,
        level_v: Annotated[float | None, Field(description="above this is high; default the middle of the signal")] = None,
        file: Annotated[str | None, Field(description="decode this saved capture (whole path of a .csv) instead; needs no meter")] = None,
    ) -> dict[str, Any]:
        """Decode a serial line (UART) at the OSC jack into bytes. A running scope pauses for it.

        To catch a message, set the trigger level between low and high and the slope to the start of a message
        (falling for a line that rests high), then give wait_s. The whole message must fit the 10 divisions.
        hex and text hold all bytes; items has the first with their times from the trigger. errors counts bytes with a
        wrong stop bit or parity: usually the wrong baud. cut: a message seems to begin or end outside the capture,
        so its first or last bytes may be missing or wrong. For long messages use the DL16.
        """
        options = {"bits": bits, "parity": parity, "stop": stop_bits, "invert": invert, "level": level_v}
        if file is None:
            s = with_meter(lambda m: m.scope.serial(baud, wait_s, **options))
        elif wait_s is not None:
            raise ToolError("wait_s is for the meter. Leave it out to decode a file.")
        else:
            s = uart.decode(*uart.load(Path(file).expanduser()), baud, **options)
        return s.as_dict() | {"items": s.items[:MAX_ITEMS]}

    # Signal generator

    @tool(READ)
    def dm40_generator_read() -> dict[str, Any]:
        """The signal generator's settings, whether its output is on, and the lowest and highest voltage of the signal."""
        return with_meter(lambda m: m.generator.state().as_dict())

    @tool(OUTPUT)
    def dm40_generator_set(
        wave: Literal[tuple(ds.WAVES)] | None = None,
        frequency_hz: Annotated[float | None, Field(description="1 Hz to 50 kHz, squares to 10 MHz")] = None,
        vpp: Annotated[float | None, Field(description="0 to 3 V peak to peak")] = None,
        offset_v: Annotated[float | Literal["auto"] | None, Field(description="centre level, or auto for a signal from 0 V up")] = None,
        duty_percent: Annotated[float | None, Field(description="squares only, 0 to 100")] = None,
    ) -> dict[str, Any]:
        """Change the signal generator's settings. Give only what should change.

        Never switches the output on, but if it is on already the signal changes at once:
        check with dm40_generator_read, and ask the user first in that case.
        """
        return with_meter(lambda m: m.generator.set(wave, frequency_hz, vpp, offset_v, duty_percent).as_dict())

    @tool(OUTPUT)
    def dm40_generator_on() -> dict[str, Any]:
        """Switch the signal generator's output on, with the settings it has now.

        Puts a real signal on the OUT jack until it is switched off. Always read the settings first, tell the
        user what will come out, ask what OUT is connected to, and wait for their yes.
        """
        return with_meter(lambda m: m.generator.set(on=True).as_dict())

    @tool(CHANGE)
    def dm40_generator_off() -> dict[str, Any]:
        """Switch the signal generator's output off."""
        return with_meter(lambda m: m.generator.set(on=False).as_dict())

    # Logic analyzer

    def logic_answer(rec, path, decoders):
        if path:
            rec.save(path)
        out = rec.as_dict() | {"file": path and str(path)}
        if decoders:
            out["decoded"] = [_decoded(d, rec) for d in decoders]
        return out

    @tool(CHANGE)
    def dl16_info() -> dict[str, Any]:
        """The logic analyzer's model and firmware. Connecting to it switches its PWM outputs off."""
        return with_analyzer(lambda a: a.info())

    @tool(CHANGE)
    def dl16_capture(
        rate_hz: Annotated[Literal[tuple(dl16.RATES)], Field(description="at least 4 times the fastest signal")] = 20_000_000,
        duration_s: Annotated[float, Field(gt=0, le=MAX_SECONDS)] = 0.1,
        channels: Annotated[str, Field(description="such as 0-3,8")] = "0-15",
        threshold_v: Annotated[float, Field(ge=-5, le=5, description="an input above this is high; about half the supply")] = 1.6,
        trigger: Annotated[list[str], Field(description="start on this, such as 2=rising (rising, falling, edge, high, low); several must meet")] = [],
        before_percent: Annotated[float, Field(ge=0, le=100, description="part of the recording from before the trigger")] = 10,
        wait_s: Annotated[Wait, Field(description="how long to wait for the trigger")] = 10,
        decode: Annotated[list[str], Field(description="such as uart:rx=1,baud=9600 or i2c:scl=0,sda=1 or spi:clk=0,mosi=1,miso=2,cs=3,mode=0")] = [],
        file: Annotated[str | None, Field(description="also save it to this new .sr (PulseView), .vcd or .csv file (whole path)")] = None,
    ) -> dict[str, Any]:
        """Record the logic analyzer's inputs once: edges, frequency and duty cycle of each channel, and decoded data.

        An input with nothing connected reads low at 1.6 V, and may show random edges near 1.1 V.
        frequency_hz is null for a signal that is not regular. `decoded` holds the text of each line and the
        first items with their times; `items_total` says how many there were. Connecting switches the
        analyzer's PWM outputs off.
        """
        path = file and _new_file(file, dl16.FORMATS)
        decoders = [dl16.parse_decoder(d) for d in decode]
        pins, triggers = dl16.parse_channels(channels), dict(map(dl16.parse_trigger, trigger))
        rec = with_analyzer(lambda a: a.capture(rate_hz, duration_s, pins, threshold_v, triggers, before_percent, wait_s))
        return logic_answer(rec, path, decoders)

    @tool(CHANGE)
    def dl16_record(
        duration_s: Annotated[float, Field(gt=0, le=MAX_SECONDS)],
        rate_hz: Annotated[Literal[tuple(dl16.RATES)], Field(description="rate x channels can be up to 320 million")] = 1_000_000,
        channels: Annotated[str, Field(description="such as 0-3,8")] = "0-15",
        threshold_v: Annotated[float, Field(ge=-5, le=5, description="an input above this is high; about half the supply")] = 1.6,
        decode: Annotated[list[str], Field(description="as for dl16_capture")] = [],
        file: Annotated[str | None, Field(description="also save it to this new .sr (PulseView), .vcd or .csv file (whole path)")] = None,
    ) -> dict[str, Any]:
        """Record the logic analyzer's inputs without a gap, for longer than dl16_capture can. No trigger.

        The answer is that of dl16_capture. `problem` appears if it ended early; what came before is kept.
        """
        path = file and _new_file(file, dl16.FORMATS)
        decoders = [dl16.parse_decoder(d) for d in decode]
        pins = dl16.parse_channels(channels)
        return logic_answer(with_analyzer(lambda a: a.record(rate_hz, pins, threshold_v, duration_s)), path, decoders)

    # Hot plate

    @tool(READ)
    def hp15_read() -> dict[str, Any]:
        """The hot plate's temperature and state now, over Bluetooth. Changes nothing.

        mode is what the plate's screen shows: main, reflow, heat, settings or info. target and stage are null
        unless it is in reflow or heat. heater_w is the heating power now; supply_w is a setting in its menu.
        timer_s is the plate's own timer, null like target.
        """
        return with_plate(lambda p: p.read().as_dict())

    @tool(READ)
    def hp15_info() -> dict[str, Any]:
        """The hot plate's firmware version, preset temperatures T1 to T3 and reflow profile. Changes nothing."""
        return with_plate(lambda p: p.info())

    @tool(OUTPUT)
    def hp15_set_preset(
        preset: Literal[1, 2, 3],
        temperature_c: Annotated[int, Field(ge=hp15.PRESET_LIMITS[0], le=hp15.PRESET_LIMITS[1])],
    ) -> dict[str, Any]:
        """Store the hot plate's preset T1, T2 or T3. Does not heat, and is refused while the plate heats.

        The plate goes to this temperature the next time someone uses the preset: ask the user first.
        """
        return with_plate(lambda p: p.set_preset(preset, temperature_c))

    @tool(OUTPUT)
    def hp15_set_reflow(
        stage: Literal[hp15.STAGES],
        temperature_c: Annotated[int | None, Field(description="leave out to keep it")] = None,
        time_s: Annotated[int | None, Field(description="leave out to keep it")] = None,
    ) -> dict[str, Any]:
        """Change one stage of the hot plate's reflow profile. Does not heat, and is refused while the plate heats.

        Limits: heating 120-180 °C, 60-120 s; soaking 150-220 °C, 60-150 s; soldering 220-300 °C, 30-250 s;
        cooling 50-80 °C, 180-480 s. Ask the user first: it acts the next time they start a reflow.
        """
        return with_plate(lambda p: p.set_reflow({stage: (temperature_c, time_s)}))

    return server


def _decoded(decoder, rec):
    items = decoder.run(rec)
    lines = {}
    for i in items[:MAX_ITEMS]:
        lines.setdefault(i["line"], []).append(i["text"])
    return {
        "decoder": decoder.kind, "pins": decoder.pins, "items_total": len(items),
        "errors_total": sum(bool(i["error"]) for i in items),
        "text": {k: ("" if decoder.kind == "uart" else " ").join(v) for k, v in lines.items()},
        "items": items[:MAX_ITEMS],
    }
