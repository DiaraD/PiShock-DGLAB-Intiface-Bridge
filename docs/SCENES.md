# Scenes

A scene is a JSON file of steps the bridge plays by itself: levels, ramps, pulses, waveform changes, waits, Pawprint button and motion waits, signals from other programs, loops and random branches.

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
| `wait_for` | `event`, `timeout`?, `else`?, `sensor`?, `name`? | `event`: `press`, `release`, `motion`, `still` (Pawprint; `sensor` = an ID or `"any"`), or `signal` with a `name`. Only events from the moment the step starts count. On timeout it jumps to the `else` label, or simply continues |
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

## Driving a scene from another program

A scene tool can either send whole scenes (`scene.play` with a `scene` object) or play a file and steer it with signals: put `{"do": "wait_for", "event": "signal", "name": "next"}` where the scene should wait, and send `{"type": "scene.signal", "name": "next"}` (API) or `/bridge/scene/signal next` (OSC). Listen to `scene.step` and `scene.event` to follow along.
