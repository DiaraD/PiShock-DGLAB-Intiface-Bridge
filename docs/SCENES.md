# Scenes

A scene is a JSON file of steps the bridge plays by itself: levels, ramps, pulses, waveform changes, waits, Pawprint presses and gestures, Civet pressure, signals from other programs, loops and random branches.

**The easiest way: let an AI write it.** On the Scenes page, under *Write with AI*, describe what you want in your own words, for example "five different 10-minute warm-ups on channel A with random pauses" or "a game: press the paw within 3 seconds of the light turning red, 10 rounds, a short pulse when too slow". *Write it* asks the model on your Open WebUI server (set up under Settings → Session), checks the answer and has it fixed if needed; you then look it over and save. *Copy instructions for any AI* gives you the same brief for Claude, ChatGPT or any other chat. The editor shows every step *in plain words* underneath, so you can read a scene without reading JSON.

The **Scenes** page has an editor: *New*, or *Edit* / *Duplicate* / *Delete* on a file. It checks the scene as you type (including whether its outputs allow external control) and has *Insert step* and *Insert ID* lists. *Save & play* saves and starts it.

- Put scene files in the **scenes** folder (`%APPDATA%\PiShockIntifaceBridge\scenes`; *Scenes → Open folder*). *Add examples* writes two starter files.
- Play them from the **Scenes** page, over the API (`scene.play` with a `name` or a whole `scene` object), over OSC (`/bridge/scene/play <name>`), or headless (`--play <name>`).
- One scene plays at a time; starting another stops the first.
- A scene can only use outputs with **Allow external control** on. This is checked before it starts.
- When a scene ends or is stopped, every level it set is released and its waveform changes are undone. No PiShock STOP is sent.
- The scene is one control source among others: if Intiface or an API client drives the same output higher, the higher level wins.

## Layout

```json
{
  "name": "Warm-up",
  "loop": false,
  "steps": [
    {"do": "set", "output": "dglab:AA:BB:CC:DD:EE:FF:A", "level": 30},
    {"do": "wait", "seconds": 10},
    {"do": "ramp", "output": "dglab:AA:BB:CC:DD:EE:FF:A", "to": 0, "seconds": 5}
  ]
}
```

`"loop": true` starts again from the top after the last step (a `stop` step still ends it). Any step can carry a `"label"`; a step with only a label is a jump target. Unknown fields such as `"note"` are ignored. Output IDs: *Control → Copy IDs*. Levels and intensities are percent (0–100).

## Steps

| `do` | Fields | Notes |
|---|---|---|
| `set` | `output`, `level` | Holds until changed or the scene ends. PiShock vibration keeps repeating while held |
| `ramp` | `output`, `to`, `seconds`, `from`? | Smooth change (10 updates/s); starts from the scene's current level unless `from` is given |
| `pulse` | `output`, `intensity`, `seconds`, `wait`? | PiShock: one command (max 15 s, cooldowns apply; a refused pulse is logged and the scene goes on). The scene waits for the pulse to finish unless `"wait": false`. DG-LAB: that level for that long, then back |
| `pattern` | `output`, `pattern`, `amplitude`? | DG-LAB waveform for the rest of the scene; `null` = the saved one |
| `release` | `output` or `"all"` | Drop the scene's level |
| `wait` | `seconds`, or `min` and `max` | Random wait between `min` and `max` |
| `wait_for` | `event`, `timeout`?, `else`?, `sensor`?, `name`?, `above`?/`below`? | Pawprint: `press`, `release`, `single`, `double`, `long`, `motion`, `still`, and `tilt` / `upright` (needs *Motion & angles* mode and an upright position set on the Dashboard). Civet: `squeeze`, `relax`, `pressure` with `above` and/or `below` (kPa), or `level` with `above`/`below` (% of your calibrated clench; follows pressure loss, so prefer it over `pressure`). Or `signal` with a `name`. `sensor` = an ID or `"any"`. Only events from the moment the step starts count. On timeout it jumps to the `else` label, or simply continues |
| `follow` | `sensor`, `output`, `seconds`, `in_min`, `in_max`, `out_min`, `out_max`, `missing`? | For `seconds`, maps the sensor's live value onto the output (10 updates/s): `in_min`..`in_max` → `out_min`..`out_max` %, clamped. Civet gives kPa, or with `"value": "level"` the clench level in % of your calibrated clench (recommended: it follows pressure loss); Pawprint gives acceleration 0–255 (or `"value": "tilt"` for 0–100 away from upright, or `"value": "voltage"`). Swap `out_min`/`out_max` to invert, e.g. less stimulation the harder the squeeze. Without fresh readings the level holds (`"missing": "zero"` drops it to 0) |
| `zero` | `sensor` | Civet: take the current pressure as zero |
| `calibrate` | `sensor`, `else`? | Civet: run the guided calibration (about 30 s). Its prompts go out as `civet.calibrate` events (API, and `/bridge/civet/<address>/prompt` over OSC), e.g. for a VR overlay. Jumps to `else` if it fails |
| `goto` | `to`, `times`? | Jump to a label. With `times`, jumps that many times and then falls through (the counter resets afterwards, so nested loops work) |
| `random` | `options` | Jump to one of the labels: `["a", "b"]` or `[{"label": "a", "weight": 3}, …]` |
| `light` | `color`, `blink`?, `speed`?, `sensor`? | Pawprint shoulder light (all connected sensors unless `sensor` is given) |
| `emit` | `name`, `data`? | Sends `scene.event` to API clients and `/bridge/scene/event` over OSC |
| `log` | `text` | Writes to the activity log |
| `stop` | – | Ends the scene |

## Example: press the paw in time

```json
{
  "name": "Press the paw",
  "steps": [
    {"do": "light", "color": "green"},
    {"do": "set", "output": "dglab:AA:BB:CC:DD:EE:FF:A", "level": 20},
    {"label": "round"},
    {"do": "wait", "min": 4, "max": 12},
    {"do": "light", "color": "red", "blink": "yellow", "speed": "fast"},
    {"do": "wait_for", "event": "press", "timeout": 3, "else": "too-slow"},
    {"do": "light", "color": "green"},
    {"do": "goto", "to": "round", "times": 5},
    {"do": "stop"},
    {"label": "too-slow"},
    {"do": "light", "color": "purple"},
    {"do": "pulse", "output": "dglab:AA:BB:CC:DD:EE:FF:A", "intensity": 60, "seconds": 2},
    {"do": "goto", "to": "round"}
  ]
}
```

## Example: edging with the Civet

```json
{
  "name": "Edge",
  "steps": [
    {"do": "calibrate", "sensor": "civet:11:22:33:44:55:77", "else": "no-sensor"},
    {"label": "build"},
    {"do": "ramp", "output": "dglab:AA:BB:CC:DD:EE:FF:A", "to": 60, "seconds": 30},
    {"do": "wait_for", "event": "squeeze", "timeout": 120},
    {"do": "release", "output": "dglab:AA:BB:CC:DD:EE:FF:A"},
    {"do": "wait_for", "event": "relax"},
    {"do": "wait", "seconds": 15},
    {"do": "goto", "to": "build", "times": 4},
    {"do": "stop"},
    {"label": "no-sensor"},
    {"do": "log", "text": "Civet calibration failed"}
  ]
}
```

Or let the clench level steer the output directly for two minutes: 60 % when relaxed, down to 0 at a full calibrated clench. Because it uses `level` rather than kPa, it keeps working as the Civet slowly loses pressure:

```json
{"do": "follow", "sensor": "civet:11:22:33:44:55:77", "output": "dglab:AA:BB:CC:DD:EE:FF:A",
 "value": "level", "seconds": 120, "in_min": 10, "in_max": 100, "out_min": 60, "out_max": 0}
```

## Driving a scene from another program

A scene tool can either send whole scenes (`scene.play` with a `scene` object) or play a file and steer it with signals: put `{"do": "wait_for", "event": "signal", "name": "next"}` where the scene should wait, and send `{"type": "scene.signal", "name": "next"}` (API) or `/bridge/scene/signal next` (OSC). Listen to `scene.step` and `scene.event` to follow along.
