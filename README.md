# BenchBuddy

Read and control bench tools from macOS and Linux, with a window for people and
a command line for scripts and AI assistants. It works with the Alientek DM40,
DL16 and HP15. This is an unofficial project, not made or endorsed by Alientek.
ALIENTEK is a trade mark of its owner and is used here only to say which devices
this works with.

**Use at your own risk.** BenchBuddy is a hobby project, not a safety device, and comes
with no warranty. Read [Safety](#safety) before you connect anything.

| | |
|---|---|
| ![Meter tab: a voltage with its trend](docs/images/meter.png) | ![Scope tab: a sine wave](docs/images/scope.png) |
| ![Logic tab: a clock and a serial line](docs/images/logic.png) | ![Hot plate tab: heating up, with the warning bar](docs/images/plate.png) |

The pictures show simulated instruments.

| Device | State |
|---|---|
| DM40A / DM40B / DM40C multimeter with [OpenDM40](https://github.com/opendm40/opendm40) 0.4.x | multimeter readings, power meter, limits, trend and CSV; the files on the meter; oscilloscope; signal generator; over USB or Bluetooth |
| HP15 mini hot plate | live temperature, trend and CSV, presets and reflow profile, [Home Assistant](docs/home-assistant.md); no heating control; over Bluetooth |
| DL16 logic analyzer | captures up to 250 MHz, continuous recording, triggers, UART, SPI and I2C decoding, files for PulseView; over USB |

**The meter needs the [OpenDM40](https://github.com/opendm40/opendm40) firmware.** Nothing here
works with Alientek's own, which has no USB instrument interface. OpenDM40 is a separate
project that replaces the meter's firmware, at your own risk: follow its instructions, and
back up the meter's calibration as they describe. The HP15 and the DL16 keep the firmware they have.

Tested with a DM40C (hardware V1.2, OpenDM40 0.4.1), a standard DL16 (hardware
2, FPGA 222) and an HP15 (one heating run, to 127 °C) on macOS. The tests
with simulated devices also pass on Linux, but no real device has been tried there yet.

## Install

On a Mac with an Apple chip, the `.dmg` has everything in it: see
[BenchBuddy on a Mac](docs/install-mac.md). It is on the
[releases page](https://github.com/daweizhangau/benchbuddy/releases), and you can build it
yourself. To install from the code instead, read on.

Needs Python 3.12 or newer. Get the code first:

```bash
git clone https://github.com/daweizhangau/benchbuddy.git && cd benchbuddy
```

With conda, in this folder:

```bash
conda create -n benchbuddy python=3.13
```

```bash
conda activate benchbuddy && pip install -e '.[gui,mcp]'
```

After `conda activate benchbuddy` the command is `benchbuddy`. Leave out `gui` or
`mcp` if you do not need the window or the
[MCP server](docs/ai-guide.md#set-up-the-mcp-server).

With [uv](https://docs.astral.sh/uv/) instead, `uv sync --extra gui --extra mcp`
installs into `.venv`, and the command is `.venv/bin/benchbuddy`.

### Linux

Give your user access to the meter and the analyzer, then plug them in again:

```bash
printf '%s\n' 'SUBSYSTEM=="usb", ATTR{idVendor}=="1209", ATTR{idProduct}=="d040", TAG+="uaccess"' 'SUBSYSTEM=="usb", ATTR{idVendor}=="1a86", ATTR{idProduct}=="ffcc", TAG+="uaccess"' | sudo tee /etc/udev/rules.d/70-benchbuddy.rules && sudo udevadm control --reload
```

## Use

```bash
benchbuddy gui
```

```bash
benchbuddy dm40 read --json
```

To look around without an instrument, add `--sim`: `benchbuddy gui --sim`.

| Command | What it does |
|---|---|
| `benchbuddy list` | instruments connected over USB |
| `benchbuddy gui` | the window |
| `benchbuddy dm40 info` | model, serial number, firmware |
| `benchbuddy dm40 read [-n 5]` | take readings |
| `benchbuddy dm40 watch [-i 1]` | readings until Ctrl-C |
| `benchbuddy dm40 log bench.csv [-i 1] [-d 60]` | record to a new CSV file |
| `benchbuddy dm40 set dcv [--range 6]` | choose the function and range |
| `benchbuddy dm40 power [--coupling dc] [--reset-energy]` | voltage, current, power factor and energy while the function is power |
| `benchbuddy dm40 limits [--below 3.2] [--above 3.4] [--off]` | warn when a reading is too low or too high |
| `benchbuddy dm40 sensor [pt100]` | show or set the temperature sensor |
| `benchbuddy dm40 files` | recordings, screenshots and scope captures on the meter |
| `benchbuddy dm40 get SHOTS/S000.BMP [shot.png]` | copy one of them to this computer |
| `benchbuddy dm40 delete SHOTS/S000.BMP [--yes]` | delete one of them on the meter, for good (USB only) |
| `benchbuddy dm40 rate [slow\|medium\|fast]` | show or set the reading rate |
| `benchbuddy dm40 scope [auto\|run\|stop\|single] [--time 1ms] [--volts 500mV] ...` | show or change the oscilloscope |
| `benchbuddy dm40 capture wave.csv [--wait 10]` | save the scope's whole record as time and volts |
| `benchbuddy dm40 decode [wave.csv] --baud 9600 [--wait 10] ...` | show the bytes of a serial line (UART), from the scope or a saved capture |
| `benchbuddy dm40 gen [on\|off] [--wave sine] [--freq 1k] [--vpp 1] ...` | show, set up or switch the signal generator |
| `benchbuddy dm40 scpi 'CONF?'` | send a SCPI message |
| `benchbuddy dl16 info` | the analyzer's model and firmware |
| `benchbuddy dl16 capture [bus.sr] [--rate 20M] [--time 5ms] ...` | record the logic inputs, and save them if you name a file |
| `benchbuddy dl16 record [long.sr] [--rate 1M] [--time 60] ...` | record without a gap, until Ctrl-C if you give no time |
| `benchbuddy hp15 read` | the hot plate's temperature and state |
| `benchbuddy hp15 watch [-i 1]` | the same until Ctrl-C |
| `benchbuddy hp15 log run.csv [-i 1] [-d 600]` | record it to a new CSV file |
| `benchbuddy hp15 info` | its firmware version, presets T1 to T3 and reflow profile |
| `benchbuddy hp15 set [--t1 200] [--soldering 235,90] ...` | change its presets or reflow profile while it is not heating |
| `benchbuddy homeassistant setup --host ... --user ...` | [report the plate to Home Assistant](docs/home-assistant.md) from now on |
| `benchbuddy homeassistant run` | do that without the window |
| `benchbuddy mcp` | the instruments as tools for AI apps; the app starts it itself |

Functions: `dcv acv acdcv autov dci aci acdci autoi res cont diode cap freq temp power`.

`--json` prints one JSON object per line. `--sim` uses a simulated device.
`--bluetooth` connects to the meter without the cable.

### The window

It opens as you left it: size, tab, USB or Bluetooth, the Logic tab's settings and the
charts. What the instruments themselves are set to is read from them, so opening the window
changes nothing on them. All sounds are on again at each start, on purpose.

### Multimeter

- **Power** shows voltage, current, power factor and energy next to the power. Break the
  return (−) wire of the load: the load's − goes to the A jack, COM to the source's −, and
  V to the + wire on the source side. 10 A at most. Checked on a real meter
  with DC, 24 mW. AC and larger currents have not been tried.
- **Limits…** makes the meter warn when a reading is too low or too high. It keeps them for
  each function, and marks its own screen too.
- **Relative** shows the difference to the reading of the moment you press it, or with
  `dm40 watch --relative` to the first one. CSV files keep the real values.
- **Files on the meter…** lists what the meter recorded itself. Screenshots become PNG,
  recordings CSV. **Delete…** removes the chosen file for good, after asking; that needs USB,
  because the meter refuses it over Bluetooth. Finder can show a deleted file until you plug
  the cable in again. While it copies you
  see the speed and the time left, and **Cancel** stops it; the readings wait meanwhile.
  Over Bluetooth a screenshot takes about 3½ minutes, because the meter's radio module
  sends 1.5 kB a second: a rough picture comes first and gets sharper. Over USB it takes
  about a second.
- **Open recording…** shows a CSV file again, from BenchBuddy or from the meter. The Hot
  plate tab has it as well. Scroll to zoom; the statistics are those of the part in view.

### Bluetooth

Switch on **Settings > Other > Bluetooth** on the meter and close the phone app:
the meter takes one connection at a time. It needs no pairing. Then add
`--bluetooth` to a command, or choose Bluetooth at the bottom right of the window, which
remembers it.

On a Mac, build the app once. macOS lets an app use Bluetooth, not a command:

```bash
packaging/macos/build_app.sh "$(which python)"
```

It makes `dist/BenchBuddy.app`, which opens the window. macOS asks once
whether it may use Bluetooth. The commands start it in the background, and it
keeps the connection for a minute after the last one, so the first command takes
some seconds and the next ones do not. The app uses the Python you
built it with, so build it again if you move that or this folder.

What differs from USB, measured on a DM40C:

| | USB | Bluetooth |
|---|---|---|
| Readings at medium rate | about 4 a second | about 2.6 a second |
| Scope picture | about 20 a second at most | about 3 a second |
| `capture` | up to 44032 points, 10 bits | up to 1000 points, 8 bits |
| Auto (scope) | yes | no, the meter refuses key presses |

The meter's Bluetooth link has no password. Anyone near can connect to it and
change its settings while it is on and free.

### Hot plate

The HP15 connects over Bluetooth, without pairing. Its USB-C port is for power and
firmware updates and gives no readings, so leave it on its charger. Never power it
from the DC and the USB-C port at the same time.

- On a Mac, build the app first, as described under Bluetooth above.
- Close the phone app: the plate takes one connection at a time. BenchBuddy lets go
  of it when you leave the Hot plate tab, once the plate is cool and nothing is being
  recorded, and up to a minute after a command. With Home Assistant set up it stays
  connected. If the plate was connected when you closed BenchBuddy, the next start looks
  for it again, for a minute behind another tab.
- If it is not found, press a button on the plate. It sleeps after a while.
- Start and stop heating with the plate's own buttons. BenchBuddy cannot.
- From 60 °C the bar at the bottom warns and flashes slowly, from amber through red to
  purple as the plate gets hotter, also under the other tabs once you have opened the Hot
  plate tab. When a hot or heating plate is lost it says that the plate may be hot.
- Below 60 °C the bar shows only on the Hot plate tab and says Heating, Warm (from 45 °C)
  or not hot. Warm metal can still burn when touched for longer, so check for yourself.
- Three beeps mean too hot to touch, or that a hot or heating plate was lost. Two rising
  tones mean the target is reached, two falling ones that the plate is below 60 °C.
- A quiet constant tone plays from 60 °C, higher and louder the hotter the plate is.
  **Tone** sets the loudest it gets, all the way left is off, and it is remembered. The tone
  also stops when readings stop, after three beeps.
- **Mute all** turns every sound off until you start BenchBuddy again. The bar stays. On
  Linux the tone needs `pacat` or `aplay`.
- T1 to T3 and the reflow profile can be changed while the plate shows its main page
  and is not heating. They count the next time you heat it. The limits are those of
  firmware 1.2, the first with Bluetooth. Changes of T1 and of a reflow time were
  checked on a real plate.
- Lights, air filter and ventilation can follow the plate through
  [Home Assistant](docs/home-assistant.md).
- Fahrenheit has not been tested. The presets and the reflow profile are always in °C.

### Logic analyzer

```bash
benchbuddy dl16 capture bus.sr --rate 20M --time 50ms --channels 0-3 --trigger 1=falling --decode uart:rx=1,baud=9600
```

- Channels are 0 to 15, as printed on the DL16. Files call them D0 to D15.
- In the window a capture opens on a few cycles of the first signal. Pinch or scroll to
  zoom, scroll sideways to move, or double-click a trace to zoom to that one.
- `.sr` opens in [PulseView](https://sigrok.org/wiki/PulseView) and sigrok-cli,
  which decode many more protocols. `.vcd` and `.csv` list only the changes.
- `--decode` takes `uart:rx=1,baud=9600`, `i2c:scl=0,sda=1` or
  `spi:clk=0,mosi=1,miso=2,cs=3,mode=0`, and can be repeated.
- `--trigger 1=rising` starts on an edge (`rising`, `falling`, `edge`) or a level
  (`high`, `low`). Time 0 in the window is the trigger; `trigger_s` in the JSON
  is where it is in the recording.
- `--threshold` is about half the supply: 1.6 V for 3.3 V logic, 2.5 V for 5 V.
- An input with nothing connected reads low at 1.6 V. It floats near 1.1 V, so with
  a threshold around that it shows random edges.
- All 16 channels fit about 0.27 s at 250 MHz and 12 s at 20 MHz. Fewer channels
  or a lower rate allow more.
- `dl16 record`, or the length **Until I stop it** in the window, records without a gap
  for as long as the computer keeps up. Rate times channels can be up to 320 million:
  20 MHz with all 16. It has no trigger. If the connection breaks, what came before is kept.
  It needs FPGA version 222 or newer. A real DL16 recorded 60 s at 1 MHz on all 16 channels,
  with nothing connected to them.
- The limits are those of the standard DL16 (250 MHz, 1 Gbit), also on a DL16 Plus.
- An analyzer with other hardware than version 2 is refused, before it gets any command
  but the question what it is.
- The analyzer works with one program at a time. The window lets go of it 5 seconds
  after its last capture.
- Connecting switches the PWM0 and PWM1 outputs off. The app cannot switch them on.

### For AI assistants and scripts

Point your AI assistant to the [guide for AI](docs/ai-guide.md): which commands to
use, what the JSON answers mean, and when to ask the person at the bench first. It
also shows how to set up the MCP server, for AI apps that cannot run commands.

For scripts, `--json` prints one object per line. An error gives exit code 1 and
`{"error": "<kind>", "message": "..."}`.

### Using the window and the command line together

The meter works with one program at a time on each connection. The window, `watch` and `log`
share it with the other commands through a socket in `~/.benchbuddy`
that only your user can open.

## Safety

**The HP15 heats to 350 °C.** The app sends it five messages that only ask, and two
that store T1 to T3 and the reflow profile ([hp15.py](src/benchbuddy/devices/hp15.py)).
Before those two it checks that the plate is not heating, and afterwards that the value
was stored. It has no command to start heating or to update the firmware. It is not a safety device
either: do not leave a hot plate alone because the app is watching it. Home Assistant
only gets its state: BenchBuddy subscribes to nothing at the MQTT broker.

**The DL16 shares ground with the computer**, too: never connect it to mains or to
a circuit that is not isolated from the computer. The app sends it only the commands
a capture needs, and never a firmware update (`check` in
[dl16.py](src/benchbuddy/devices/dl16.py)).

**The OSC and OUT jacks share ground with the computer** while the USB cable is
in. Only the multimeter inputs are isolated. Never connect OSC or OUT to mains
or to a circuit that is not isolated from the computer, and never connect OUT to
a voltage source: it has no protection.

The generator's output stays between 0 and 3 V. A square above 50 kHz always
swings the full 0 to 3 V, so the app refuses one with a smaller amplitude. The
output keeps running after the app closes.

The meter's calibration cannot be redone at home. The app only sends commands
from a list of known safe ones
([dm40_guard.py](src/benchbuddy/devices/dm40_guard.py)). It never sends
firmware upload, restart or calibration commands. Of the debug commands it sends
two: which page is shown, and a press of the AUTO key for the scope's auto-set.
It sends nothing else of that kind. On the meter's
disk it can copy and, when you ask for it, delete screenshots, recordings and scope
captures. It writes nothing there, and cannot name any other file, such as the
calibration backup.

`backups/` holds calibration data of one particular meter. Git ignores it. Keep
a copy off this computer.

## Develop

[CONTRIBUTING.md](CONTRIBUTING.md) has the set-up, the checks and the safety rules for
changes. [docs/architecture.md](docs/architecture.md) explains how the code is laid out and
how to add an instrument. AI coding agents start at [AGENTS.md](AGENTS.md).

## Licence

[MIT](LICENSE). The parts from other projects keep their own licences, see Credit.

## Credit

The HP15's messages are described in
[holly-hacker's notes](https://gist.github.com/holly-hacker/dfa54111cbdbe72f97bf5fcd02441307)
on Alientek's app. BenchBuddy's code was written from that description, and checked
against the app and a real HP15 so that the two work together. It contains no code from
Alientek.

The DM40 commands are those of [OpenDM40](https://github.com/opendm40/opendm40) (MIT
licence), whose manual and source BenchBuddy follows.

The DL16 driver comes from
[MichaelMIL/alientek-dl16](https://github.com/MichaelMIL/alientek-dl16) (MIT licence),
with the changes listed in [its folder](src/benchbuddy/vendor/atk_dl16/README.md).

The licences of both are in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
