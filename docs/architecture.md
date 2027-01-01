# How BenchBuddy is built

One Python package with several ways in. They share the device modules, so a limit that is
enforced there holds everywhere.

```
cli.py           gui/             mcp_server.py      homeassistant.py
people, scripts  people           AI apps            MQTT, read-only
        \             |               |               /
                    devices/   what an instrument can do, in its own terms
                        |
                   transports/  how bytes get there: USB, Bluetooth, shared, simulated
```

| Path in `src/benchbuddy/` | What is in it |
|---|---|
| `cli.py` | the `benchbuddy` command |
| `mcp_server.py` | the same as tools for AI apps |
| `homeassistant.py` | reports the hot plate over MQTT; see [home-assistant.md](home-assistant.md) |
| `csvlog.py` | writes recordings and reads them again |
| `bridge.py` | on a Mac, reaches Bluetooth through the app |
| `errors.py` | the errors with the `kind` that scripts and AI see |
| `devices/dm40.py` | the meter: functions, readings, power meter, limits, sensors |
| `devices/dm40_scope.py` | its oscilloscope and signal generator |
| `devices/uart.py` | bytes of a serial line from a scope capture |
| `devices/dm40_files.py` | the files on its disk |
| `devices/dm40_guard.py` | the only commands that may be sent to it |
| `devices/hp15.py` | the hot plate, with its simulator |
| `devices/dl16.py` | the logic analyzer, with its simulator |
| `transports/usbtmc.py` | the meter over USB |
| `transports/ble.py` | the meter and the hot plate over Bluetooth |
| `transports/share.py` | several programs over one connection, through a local socket |
| `transports/sim.py` | the simulated meter |
| `gui/window.py` | the window: tabs, status line, warning bar |
| `gui/link.py` | the meter's thread, for the first three tabs |
| `gui/meter.py`, `bench.py`, `logic.py`, `plate.py` | the tabs; `bench.py` has Scope and Generator |
| `gui/records.py` | the recording viewer and the files on the meter |
| `gui/memory.py` | what the window remembers until the next start |
| `gui/settings.py` | the Settings window |
| `gui/homeassistant.py`, `sounds.py` | the Home Assistant button; the hot plate's sounds |
| `vendor/atk_dl16/` | the DL16 driver of another project, with [our changes](../src/benchbuddy/vendor/atk_dl16/README.md) |

`packaging/macos/` builds the Mac app: `build_app.sh` a small one for development, `dmg/` the one with
everything in it ([how](install-mac.md#build-the-disk-image)). `packaging/icon/` has the drawings of the icon: `benchbuddy.svg`
from 48 px up, `benchbuddy-small.svg` below; the window uses the PNGs in `gui/icons/`. `tools/` has the read-only checks used for the backup
of a meter's calibration, and `screenshots.py` for the README's pictures.

## Rules that hold it together

- **A device module checks before it sends.** The meter's commands pass `dm40_guard.check`, the
  hot plate has two short tables of messages, and the analyzer's commands pass `check`. The
  command line, the window and the AI tools hold no safety checks of their own.
- **A transport has `query_bytes(message, timeout)` and `close()`** and can be called from
  several threads.
- **Readings are frozen dataclasses** with `as_dict()` for scripts and AI, and `text` for people.
- **Errors are `CompanionError`s** with a message a person can act on. Anything else that
  escapes is a bug.
- **In the window, only a link's own thread talks to a device.** Tabs give it jobs and hear
  back through Qt signals.
- **Files are never overwritten**, and readings are written as they come, so a crash loses at
  most the last one.

## Add an instrument

1. Write `devices/<name>.py` with `NAME`, `TITLE`, `list_connected()` and
   `open_device(simulate=...)`, and add it to `DEVICES` in `devices/__init__.py`.
2. List the messages it may be sent, and refuse the rest. Refuse a model you have not tested.
3. Write a simulated device that answers like the real one, with recorded bytes if you can.
4. Add its commands to `cli.py`, its tools to `mcp_server.py`, and a tab to `gui/`.
5. Test the list of messages, the parsing, the errors and each way in.
6. Describe it in the README and the [guide for AI](ai-guide.md).
