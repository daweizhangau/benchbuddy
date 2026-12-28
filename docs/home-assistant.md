# The hot plate in Home Assistant

BenchBuddy can report the HP15 to [Home Assistant](https://www.home-assistant.io/), so
lights, air filter and ventilation follow it while you solder. Home Assistant can only
watch the plate. BenchBuddy listens to nothing it says, so no automation can heat the
plate or change its settings.

## Set it up

You need an MQTT broker and the MQTT integration in Home Assistant, usually the
Mosquitto broker app ([how to](https://www.home-assistant.io/integrations/mqtt/)). A
user name and password for BenchBuddy can be added in the settings of that app.

**In the window:** open the settings: **BenchBuddy > Settings…** in the menu, ⌘, on a Mac or
Ctrl+, on Linux, or **Home Assistant…** on the Hot plate tab. Fill in the broker's address,
user name and password. **Test connection** only tries them. **Save** tries them too, and
saves them if the broker accepts them.

**On the command line:**

```bash
benchbuddy homeassistant setup --host homeassistant.local --user bench
```

It asks for the password. A device called *HP15 hot plate* then appears in Home
Assistant by itself, under **Settings > Devices & services > MQTT**, once BenchBuddy runs.

## Keep it running

BenchBuddy has to run for Home Assistant to know anything. Either is enough:

- the window, on any tab. It looks for the plate in the background.
- `benchbuddy homeassistant run`, without the window, until Ctrl-C. You can open the
  window next to it: they share the plate, and only one of them reports.

While this is on, BenchBuddy stays connected to the plate, also when it is cool. The
phone app can then not connect: close BenchBuddy first.

A plate that is switched on is found within about half a minute.

## What Home Assistant gets

| Entity | Meaning |
|---|---|
| `binary_sensor.hp15_in_use` | on from when it heats until it has cooled below 57 °C. **Use this one for automations** |
| `binary_sensor.hp15_heating` | on while a heating program runs, including the cooling stage of a reflow |
| `binary_sensor.hp15_hot` | on from 60 °C |
| `sensor.hp15_temperature`, `sensor.hp15_target` | °C; Home Assistant converts them if you use °F |
| `sensor.hp15_power` | heater power in W |
| `sensor.hp15_mode` | Not heating, Constant temperature, Reflow, In its menu, Info page |
| `binary_sensor.hp15_connection` | whether BenchBuddy is connected to the plate |

Changes of state are sent at once, temperature and power every 5 seconds.

**Unavailable does not mean off.** When BenchBuddy, the network or the plate is gone, nobody
knows whether the plate is hot. All entities but the connection then become `unavailable`,
at once or after 30 seconds at most. They never turn to off for that reason. If the plate
comes back cool, *In use* is on for a moment and then off, so an automation still sees it end.

## Automation

Paste this in a new automation (**Edit in YAML**) and put in your own entities. The fan
runs on for 5 minutes. If contact is lost while it runs, it keeps running, and you get a
message after an hour.

```yaml
alias: Soldering
mode: restart
triggers:
  - trigger: state
    entity_id: binary_sensor.hp15_in_use
    to: "on"
    id: start
  - trigger: state
    entity_id: binary_sensor.hp15_in_use
    from: "on"
    to: "off"
    id: stop
  - trigger: state
    entity_id: binary_sensor.hp15_in_use
    to: "unavailable"
    for: "01:00:00"
    id: lost
actions:
  - choose:
      - conditions:
          - condition: trigger
            id: start
        sequence:
          - action: homeassistant.turn_on
            target:
              entity_id: [light.workbench, switch.air_filter, fan.ventilation]
      - conditions:
          - condition: trigger
            id: stop
        sequence:
          - delay: "00:05:00"
          - action: homeassistant.turn_off
            target:
              entity_id: [light.workbench, switch.air_filter, fan.ventilation]
      - conditions:
          - condition: trigger
            id: lost
          - condition: state
            entity_id: fan.ventilation
            state: "on"
        sequence:
          - action: persistent_notification.create
            data:
              title: Is the hot plate off?
              message: BenchBuddy lost contact with it an hour ago. The ventilation is still on.
```

Do not use `for:` with `to: "off"` to let the fan run on. Switching the plate off makes it
unavailable, which cancels the wait, and the fan would never stop.

To try the automation without heating anything, close BenchBuddy and run a simulated
plate. Home Assistant cannot tell it from the real one:

```bash
benchbuddy homeassistant run --sim
```

It heats to 220 °C and stays there, so it tests the start. Test the stop with the real plate.

**This is a convenience, not a safety device.** Do not rely on it as fume extraction or to
notice a plate that was left on.

## Problems

`benchbuddy homeassistant status` says whether the broker answers. In the window, hold the
pointer over the **Home Assistant** button.

| What you see | What to do |
|---|---|
| "refused the user name or password" | use a login of the MQTT broker |
| "No answer from" on a Mac | allow BenchBuddy, or your terminal, in System Settings > Privacy & Security > Local Network |
| "Bluetooth on a Mac needs the app" | the copy of BenchBuddy you started has no app of its own, such as a second checkout. Start the installed `benchbuddy`, or build the app there ([README](../README.md)). Until then the plate stays unavailable |
| "Another BenchBuddy on this computer already tells Home Assistant" | only one program reports: end the other one, with Ctrl-C if it runs in a terminal |
| connected, but no device in Home Assistant | the MQTT integration must be set up there, with the discovery prefix `homeassistant` (the default) |
| entities named `..._2` | the names were taken, such as by BenchBuddy on another computer; each computer reports its own device |

**Remove** in the settings, or `benchbuddy homeassistant remove`, takes the device out of
Home Assistant and forgets the settings.

## Privacy

Address, user name and password are in `~/.benchbuddy/homeassistant.json`, which only your user
can read. The password is not encrypted there. Without `--tls` it also crosses your network
unencrypted, as is usual for MQTT at home. For encryption the broker's certificate must be one
that your computer trusts.

## For developers

[homeassistant.py](../src/benchbuddy/homeassistant.py) has the settings, the messages and the
connection, [gui/homeassistant.py](../src/benchbuddy/gui/homeassistant.py) the button and
[gui/settings.py](../src/benchbuddy/gui/settings.py) the Settings window.
The tests run against a small broker in [mini_broker.py](../tests/mini_broker.py), so they need no
network. `<id>` is a random name of the computer:

| Topic | Content | Retained |
|---|---|---|
| `homeassistant/device/benchbuddy_<id>_hp15/config` | the [discovery](https://www.home-assistant.io/integrations/mqtt/#mqtt-discovery) message | yes |
| `benchbuddy/<id>/hp15/state` | JSON with a value for each entity | no: an old one could look current |
| `benchbuddy/<id>/hp15/connection` | `online` or `offline`: the plate | yes |
| `benchbuddy/<id>/app` | `online` or `offline`: BenchBuddy, also its MQTT last will | yes |
