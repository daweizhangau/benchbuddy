# Contributing

## Set up

```bash
conda create -n benchbuddy python=3.13
```

```bash
conda activate benchbuddy && pip install -e '.[gui,mcp]' pytest pytest-cov ruff
```

You need no instrument: `--sim` gives every command and the window a simulated one, and
the tests use nothing else.

## Before you push

```bash
ruff check
```

```bash
pytest --cov
```

GitHub runs both for each push to `main` or `develop` and each pull request, on Linux and
macOS. Without a screen, set `QT_QPA_PLATFORM=offscreen` for the tests.

Work on a branch, and open a pull request against `main`, or against `develop` while there is one.

- A change of behaviour comes with a test. Test through the simulated device, and with bytes
  from a real one where there are any. Say so when a reply is made up from a description.
- What people or AI assistants can see goes into the [README](README.md) and the
  [guide for AI](docs/ai-guide.md) in the same commit. When the window looks different, take the
  README's pictures again: `python tools/screenshots.py docs/images`.
- Say in the commit what was tried on a real device and what was not.

## Release

1. Set the version in `pyproject.toml` and `src/benchbuddy/__init__.py`, and say what is new in
   [release-notes.md](packaging/release-notes.md).
2. When the checks of that commit on `main` are green, tag it: `git tag v0.1.0 && git push origin v0.1.0`.
3. GitHub builds the `.dmg`, tries it with simulated devices and puts it on a draft release
   ([release.yml](.github/workflows/release.yml)). Look at the draft and publish it.

## Safety rules

These devices can hurt people or lose their calibration for good. A change must not:

- send the DM40 anything that is not on the list in
  [dm40_guard.py](src/benchbuddy/devices/dm40_guard.py). Calibration, firmware and restart
  stay off it, and so does deleting anything but a screenshot, recording or scope capture;
- start or steer heating on the HP15. Only the messages in `READS` and `WRITES` of
  [hp15.py](src/benchbuddy/devices/hp15.py) exist. Other hot plates use the same numbers for
  other things, so never send them to another model;
- send the DL16 a firmware update, or any command to an analyzer it does not know (`check` and
  `check_identity` in [dl16.py](src/benchbuddy/devices/dl16.py));
- let a tool for AI switch on an output without being marked as risky.

A test holds each of these lists. If one fails, the list is what needs a second look, not
the test.

## Never commit

- `backups/` or anything else from one particular meter: calibration, chip ID, serial number.
- Code or files from Alientek's software. Protocol notes are written in your own words, with
  their source.
