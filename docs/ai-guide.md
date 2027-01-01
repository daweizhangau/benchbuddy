# BenchBuddy for AI assistants

How to use BenchBuddy to measure things on a real electronics bench. It reaches a
DM40 multimeter, which also has an oscilloscope and a signal generator, a DL16
logic analyzer and an HP15 hot plate. You are talking to real hardware wired to a real circuit that you
cannot see.

There are two ways in, over the same code with the same limits:

- **Command line**, if you can run commands: `benchbuddy ... --json`. It is
  in the Python environment that BenchBuddy was installed in: run
  `conda activate benchbuddy` first, or use the whole path of the command.
- **MCP tools**, if your app offers them (`dm40_read`, `dl16_capture` and so on).
  Setting that up is [at the end](#set-up-the-mcp-server).

## Safety rules

1. **Ask before switching the generator on** (`gen on`, `dm40_generator_on`). Read
   its settings first, say what will come out, ask what the OUT jack is connected
   to, and wait for a yes. The output stays on after you finish. Offer to switch it
   off when the work is done.
2. **Ask before changing the generator's settings while it is on.** They act at once.
3. **Ask before measuring anything but voltage.** Changing the function does not move
   the leads. Current needs them in another jack and in series with the circuit.
   Resistance, continuity, diode and capacitance need a circuit without power.
4. **If `alert` is not null, stop and tell the person.** It is the meter's warning
   about a wrong or dangerous connection.
5. **OSC, OUT and the DL16 share ground with the computer.** Never suggest connecting
   them to mains, or to a circuit that is not isolated from the computer. Only the
   multimeter inputs are isolated. Never connect OUT to a voltage source.
6. **A refused command is final.** Do not look for another way to send it. The meter's
   calibration cannot be redone at home, so the app sends only commands known to be
   safe. Never read, change or share anything in `backups/`.
7. **Ask before changing the HP15's settings.** They decide how hot it gets, up to 350 °C,
   the next time someone heats it. BenchBuddy cannot start heating, and refuses changes
   while the plate heats: do not look for a way around either. If `hot` is true, warn the person not to touch it.
8. **Delete a file on the meter only when the person asked for that file to go**, by its name.
   It cannot be undone. Offer to copy it first.

Reading is always fine: `list`, `info`, `read`, `files`, `get`, and `scope`, `gen`, `power`, `limits`
and `sensor` without options.
`dl16 capture` and `dl16 record` only listen, but connecting to the analyzer switches its PWM outputs off.

## What to use

| To | Command | MCP tool |
|---|---|---|
| see what is connected | `benchbuddy list --json` | `list_instruments` |
| take a reading | `benchbuddy dm40 read --json` | `dm40_read` |
| take several | `benchbuddy dm40 read -n 10 --json` | `dm40_read` with `count` |
| record for a while | `benchbuddy dm40 log run.csv -i 1 -d 60` | `dm40_read` with `count`, `interval_s`, `file` (45 s at most) |
| choose function and range | `benchbuddy dm40 set dcv --range 6 --json` | `dm40_set_function` |
| see voltage, current, power factor and energy | `benchbuddy dm40 power --json` | `dm40_read`, in `power` |
| set the power meter's coupling, restart its energy count | `benchbuddy dm40 power --coupling dc --reset-energy` | `dm40_set_power` |
| warn outside limits | `benchbuddy dm40 limits --below 3.2 --above 3.4 --json` | `dm40_set_limits` |
| choose the temperature sensor | `benchbuddy dm40 sensor pt100` | `dm40_set_sensor` |
| see the change since the first reading | `benchbuddy dm40 watch --relative -n 10 --json` | |
| list the files on the meter | `benchbuddy dm40 files --json` | `dm40_files` |
| copy one of them | `benchbuddy dm40 get LOGS/LOG001.CSV run.csv` | `dm40_file_save` |
| delete one on the meter, if asked to | `benchbuddy dm40 delete SHOTS/S000.BMP --yes --json` (USB only) | |
| choose the reading rate | `benchbuddy dm40 rate slow` | `dm40_set_rate` |
| see scope settings, Vpp, RMS, frequency | `benchbuddy dm40 scope --json` | `dm40_scope_read` |
| see the shape of a signal | `benchbuddy dm40 capture - --points 400` (CSV) | `dm40_scope_waveform` |
| set up the scope | `benchbuddy dm40 scope --time 1ms --volts 500mV --json` | `dm40_scope_setup` |
| save the scope's record | `benchbuddy dm40 capture wave.csv --json` | `dm40_scope_capture` |
| read the bytes of a serial line | `benchbuddy dm40 decode --baud 9600 --wait 10 --json` | `dm40_scope_decode` |
| see the generator | `benchbuddy dm40 gen --json` | `dm40_generator_read` |
| set up the generator | `benchbuddy dm40 gen --wave sine --freq 1k --vpp 1 --json` | `dm40_generator_set` |
| switch its output | `benchbuddy dm40 gen on` / `off` | `dm40_generator_on` / `dm40_generator_off` |
| read the hot plate | `benchbuddy hp15 read --json` | `hp15_read` |
| record its temperature | `benchbuddy hp15 log run.csv -i 1 -d 600` | |
| see its firmware version, presets and reflow profile | `benchbuddy hp15 info --json` | `hp15_info` |
| change a preset | `benchbuddy hp15 set --t1 200 --json` | `hp15_set_preset` |
| change the reflow profile | `benchbuddy hp15 set --soldering 235,90 --json` | `hp15_set_reflow` |
| see whether Home Assistant is set up | `benchbuddy homeassistant status --json` | |
| look at logic signals | `benchbuddy dl16 capture --channels 0-3 --time 50ms --json` | `dl16_capture` |
| record them for longer | `benchbuddy dl16 record bus.sr --rate 1M --time 60 --channels 0-3 --json` | `dl16_record` (45 s at most) |

- Over Bluetooth, copying a screenshot from the meter takes about 3½ minutes (1.5 kB/s), and
  readings wait meanwhile. Use USB for it, or ask first.
- Functions: `dcv acv acdcv autov dci aci acdci autoi res cont diode cap freq temp power`.
- The command line takes `500mV`, `1ms` or `2.5k`. The MCP tools take plain numbers
  in V, A, Ω, F, Hz and s.
- Files are always new: nothing is overwritten. The MCP tools need the whole path.
- `--sim` uses simulated devices, for trying things out. Never report simulated
  values as measurements.
- `--bluetooth` reaches the meter without the cable. Only use it if the person says so.
- `benchbuddy <device> <command> --help` lists every option.
- [Home Assistant](home-assistant.md) can follow the hot plate. Leave `homeassistant setup`
  and its password to the person, and never read `~/.benchbuddy/homeassistant.json`. Do not
  start `homeassistant run --sim` unasked: it switches real lights and fans.

## Reading the answers

The examples are from `--json`, one object per line. The MCP tools return the same
fields, with multimeter readings in a `readings` list.

### Multimeter

```json
{"time": "2026-12-27T22:07:05.111+00:00", "function": "dcv", "status": "ok", "value": 3.29871, "unit": "V", "text": "3.29871 V", "range": 6.0, "autorange": true, "alert": null, "limit": null}
```

- Use `value` only when `status` is `ok`. It is `null` for `overload` (more than the
  range), `no_reading` (nothing yet) and `logging` (the meter runs its own data logger).
- `value` is in the plain unit. `text` is how the meter shows it.
- A few millivolts or less can simply mean that the leads touch nothing. Say so
  instead of reporting 0 V as a finding.
- `alert` can be `OVERLOAD`, `AJACK` (a lead is in the A jack while not measuring
  current), `APROT`, `VJACK` (voltage on V/Ω while measuring current), `LIVE` (the
  circuit is powered), `DC`, `AC` or `FUSE`.

- `limit` is `low`, `high` or `ok`, or `null` without limits. The meter keeps limits for
  each function, so they may be from an earlier job: `dm40 limits` shows them.
- With the function `temp`, `sensor` says which sensor the meter counts on. With the wrong
  one the temperature is wrong too, and nothing else shows it: ask which one is connected.
- With the function `power`, `power` has the rest: `voltage_v`, `current_a`, `apparent_va`,
  `reactive_var`, `power_factor`, `frequency_hz`, `energy_wh`, `energy_vah`, `energy_time_s`,
  `dc_voltage_v`, `dc_current_a`, `burden_v` (what the meter itself takes away) and `coupling`.
  A value the meter does not have is `null`, such as the frequency of DC. In DC the power
  factor is always 1.
- `burden_v` matters for small loads: at a few mA the meter puts 47.5 Ω in series.
- The power meter needs a wire of the circuit broken, at 10 A at most: the load's − to the A
  jack, COM to the source's −, V to the + wire on the source side. Only suggest it for a
  low-voltage DC circuit, switched off while it is wired.
- Ask before you restart the energy count: the old count is lost.

### Oscilloscope

```json
{"time": 0.0002, "volts": 1.0, "coupling": "dc", "offset": 0.0, "level": 0.5, "slope": "rising", "sweep": "auto", "source": "ch1", "sample_rate": 22016000.0, "state": "TD", "measurements": {"vpp": 2.0, "mean": 0.0, "rms": 0.7071068, "frequency": 1000.0}}
```

- `time` and `volts` are for one division. The screen is 10 divisions wide.
- `state`: `TD` triggered, `AUTO` running without a trigger, `WAIT` waiting for one,
  `STOP` stopped, `RUN` rolling.
- In `WAIT` all measurements are `null`: the meter only has those of its previous capture.
  `dm40_scope_waveform` still gives that trace then, with `old: true`.
- `frequency` is `null` when the signal is under 0.3 divisions, too small to tell from
  noise. For a small signal, use fewer volts per division.
- `state` `AUTO`, a small `vpp` and `frequency` `null` usually mean no signal. An open
  input can read about 0.1 V off zero.
- `clipped: true` in a capture means the signal is larger than the screen: use more
  volts per division.
- For a good frequency reading, set the time so that 2 to 10 periods fit the screen.

#### Serial decoding

```json
{"baud": 9600, "format": "8N1", "level_v": 1.65, "count": 2, "errors": 0, "cut": false, "hex": "48 69", "text": "Hi", "items": [{"time_s": 0.0, "value": 72, "error": null}, {"time_s": 0.001041667, "value": 105, "error": null}]}
```

- To catch a message: DC coupling, trigger level between low and high, slope `falling` for a
  line that rests high, and a time that lets the message fit after the middle of the screen
  (one byte at 9600 baud takes about 1 ms). Then decode with a wait and have it sent.
- Without a wait, a running scope makes a new capture, which can miss a message that it
  already showed. A stopped scope is decoded as it is, and so is a saved CSV:
  `benchbuddy dm40 decode wave.csv --baud 9600 --json`.
- `errors` counts bytes with a wrong stop bit or parity. Several usually mean the wrong baud
  rate, or a line that rests low (`--invert`). No errors do not prove the settings right.
- `cut: true`: a message seems to begin or end outside the capture, so its bytes can be missing
  or wrong. Use more time per division. The meter now and then triggers in the middle of a
  message, also with a wait: then decode again and have it sent again.
- Over Bluetooth a capture has at most 1000 points and each bit needs 2.8. With the trigger in
  the middle, 8 to 16 bytes fit after it: 16 at 9600 baud and 2 ms per division, 10 at 115200
  baud and 100 µs. Use USB or the DL16 for more.

### Generator

```json
{"on": false, "wave": "square", "frequency": 1000.0, "vpp": 3.0, "offset": 1.5, "duty": 50.0, "low": 0.0, "high": 3.0}
```

- `low` and `high` are the voltages that come out while `on` is true.
- The output stays between 0 and 3 V. Squares go to 10 MHz, the other waves to 50 kHz.
- A square above 50 kHz always swings from 0 to 3 V, so the app refuses a smaller
  amplitude there.

### Hot plate

```json
{"temperature": 33, "unit": "°C", "mode": "main", "target": null, "stage": null, "heater_w": 0, "input_v": 20.2, "supply_w": 100, "fan": false, "timer_s": null, "raw": "21 00 64 ca 19 00 96 00 50 00", "hot": false, "time": "2026-12-28T00:22:27.383+00:00", "text": "33 °C  Not heating  0 W  20.2 V in"}
```

- `mode` is what the plate's screen shows: `main`, `reflow`, `heat`, `settings` or `info`.
- `target` and `stage` are `null` unless `mode` is `reflow` or `heat`. `stage` is `heating`,
  `soaking`, `soldering` or `cooling`, or the preset `T1` to `T3` in `heat`.
- `timer_s` is the plate's own timer, `null` like `target`.
- `heater_w` is the heating power now. `supply_w` is only a setting in its menu.
- `hot` means 60 °C or more. The plate stays hot long after the heating stops, and from
  about 45 °C it can still burn when touched for longer. Never say that it is safe to touch.
- It is on Bluetooth only, so `list` does not show it. `not_found` can mean that it
  sleeps or that the phone app has it.

### Logic analyzer

`benchbuddy dl16 capture --time 5ms --channels 1 --decode uart:rx=1 --json`, shortened:

```json
{"rate_hz": 20000000, "duration_s": 0.005, "trigger_s": null, "channels": {"1": {"edges": 142, "first_level": 1, "last_level": 1, "high_percent": 78.295, "frequency_hz": null, "duty_percent": null, "shortest_pulse_s": 8.65e-06}}, "file": null, "decoded": [{"decoder": "uart", "pins": {"rx": 1}, "items": [{"start_s": 0.0001, "end_s": 0.0001868, "line": "RX", "text": "H", "value": 72, "error": null}]}]}
```

- Without `--json` the decoded text comes in one line, which is easier to read:
  `uart RX: Hello from BenchBuddy\r\n`. The MCP tool has it in `text`, and lists
  only the first 300 items.
- `edges: 0` means the line never changed. An input with nothing connected reads low
  too, so ask about the wiring before you conclude that a signal is dead.
- `frequency_hz` is `null` when the signal is not regular, as with data.
- `shortest_pulse_s` helps to find an unknown baud rate: 1 divided by it. 8.65 µs is
  about 115200.
- Sample at 4 times the fastest signal or more. Rates go up to 250 MHz. If the time is
  too long for the rate, the error says how long it can be.
- Set the threshold to about half the supply: 1.6 V for 3.3 V logic, 2.5 V for 5 V.
- To catch something rare, trigger on it: `--trigger 1=falling --wait 30`.
- `dl16 record` has no gap and no trigger. The command line needs `--time`, or it records
  until Ctrl-C. Rate times channels can be up to 320 million. If `problem` is there, the
  recording ended early, and what came before is complete.
- Save as `.sr` for PulseView and sigrok-cli, which decode many more protocols.

### Errors

The exit code is 1 and the answer is `{"error": "<kind>", "message": "..."}`. The MCP
tools give the same as `<kind>: <message>`.

| Kind | What to do |
|---|---|
| `not_found` | ask the person to plug the device in and switch it on |
| `busy` | another program has it; ask them to close it, or wait 5 seconds after a capture in the window |
| `link` | the connection was lost; check the cable, then try once more |
| `refused` | not allowed; read the message, and do not work around it |
| `instrument` | the device did not accept it or had nothing to give; the message says why |
| `error` | something in the request, such as a file that exists already |

## Working together

- The person can keep the BenchBuddy window open. It shares the meter with you, so
  they see what you change.
- The person may use the meter's keys at any time. Read the settings again before
  relying on them.
- Say what you measured and how: function, range, and where the probes were
  according to them.
- When you change the function or the scope, tell the person, and put it back if they
  were using it.

Checking a UART line could go like this: capture channel 1 for 50 ms, see edges with
a shortest pulse of 104 µs, conclude 9600 baud, capture again with
`--decode uart:rx=1,baud=9600`, and report the text and any errors.

## Set up the MCP server

Only needed for apps that cannot run commands, or to give an AI permission tool by
tool. It needs the `mcp` extra, as in the README's Install part.

The app starts the server itself, with the whole path of the command. To get that
path, run `which benchbuddy` in the environment, and put it in place of
`/path/to/benchbuddy`. With the Mac app from the `.dmg` it is
`/Applications/BenchBuddy.app/Contents/MacOS/benchbuddy`, and Python is not needed.

**Claude desktop app:** Settings > Developer > Edit Config, then add this and restart
the app:

```json
{
  "mcpServers": {
    "benchbuddy": {
      "command": "/path/to/benchbuddy",
      "args": ["mcp"]
    }
  }
}
```

**Claude Code:**

```bash
claude mcp add benchbuddy -- /path/to/benchbuddy mcp
```

**Other apps:** a local (stdio) server with the same command and argument.

- Let the app ask each time for `dm40_generator_on`, `dm40_generator_set`,
  `hp15_set_preset` and `hp15_set_reflow`. The server marks these four as risky, but whether to ask is up to the app.
- Add `"--bluetooth"` after `"mcp"` to reach the meter over Bluetooth, or `"--sim"`
  for simulated devices.
- There is no tool for raw SCPI messages, because it could switch the generator on
  past those permissions. Nothing for firmware, calibration, restart, debugging
  or deleting files exists either.
