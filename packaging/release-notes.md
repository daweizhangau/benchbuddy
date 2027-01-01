**New in 0.2.0**, all for the DM40's oscilloscope:

- `benchbuddy dm40 decode --baud 9600` shows the bytes of a serial line (UART), from the scope or from a saved capture. AI apps have it as a tool.
- While the scope waits for a trigger, the measurements of its previous capture are left out, and the old trace is marked.
- No more made-up frequency on a flat line: a signal under 0.3 divisions gives none.

BenchBuddy is for the DM40 multimeter (with the OpenDM40 firmware), the DL16 logic analyzer and the HP15 hot plate. This is an unofficial project, not made or endorsed by Alientek. Use it at your own risk.

**Mac with an Apple chip, macOS 14.4 or newer:** download `BenchBuddy-{version}-arm64.dmg` and follow [BenchBuddy on a Mac](https://github.com/daweizhangau/benchbuddy/blob/v{version}/docs/install-mac.md), because macOS asks for an extra step at the first start.

**Linux:** install from the code, see the [README](https://github.com/daweizhangau/benchbuddy/blob/v{version}/README.md#install).

SHA-256 of the .dmg: `{sum}`
