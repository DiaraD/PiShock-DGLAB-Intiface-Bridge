# PiShock · DG-LAB → Intiface Bridge v0.5.0

A **Windows 10/11 desktop app** that connects PiShock shockers (via the PiShock cloud API) and DG-LAB controllers and sensors (via Bluetooth LE) to the programs that drive them:

- **Intiface Central** — every output shows up as its own device, so apps such as **OSC Goes Brrr** can select and drive each one separately.
- **Anything else** — a local **WebSocket API**, plain **HTTP** and **OSC** let a scene player, a game, Streamer.bot, TouchDesigner, VRChat or your own script set levels, send pulses, switch waveforms and receive events.
- **Scenes** — the bridge can play a written sequence of steps itself (with an editor in the app), including waiting for the DG-LAB **Pawprint** button or reacting to **Civet** pressure.

| Hardware | How it connects | Appears in Intiface as (default) |
|---|---|---|
| PiShock shocker | PiShock cloud WebSocket | Up to 3 devices: Vibration (Lovense Hush), Beep (Lush), Shock (Domi) |
| DG-LAB Opossum vibration controller (V1) | Bluetooth LE | Channel A + Channel B (Lovense Ambi each) |
| DG-LAB Coyote 3.0 e-stim | Bluetooth LE | Channel A + Channel B (Lovense Domi each) |
| DG-LAB Coyote 2.0 e-stim | Bluetooth LE | Channel A + Channel B (Lovense Domi each) — new in 0.5.0, see *Coyote 2.0* below |
| DG-LAB Pawprint button sensor (PPS) | Bluetooth LE | Not an output: button, gestures, motion and battery go to scenes, the API and OSC |
| DG-LAB Civet edging sensor | Bluetooth LE | Not an output: pressure, clench level, squeeze/relax and battery go to scenes, the API and OSC; guided calibration that follows pressure loss |

The Lovense names are **compatibility labels only**. Each output has its own stable address, and on the **Intiface** page you can choose which Lovense model it shows as.

**New in 0.5.0:**
- The bridge is now a hub with Intiface as one way in: a **WebSocket API**, **HTTP** and **OSC** for other programs ([docs/API.md](docs/API.md)), with per-output *Allow external control* switches (off by default).
- A **scene player** with ramps, pulses, waveform changes, random waits, loops, signals, Pawprint and Civet waits, and *follow* (a sensor steering an output) ([docs/SCENES.md](docs/SCENES.md)), plus a **scene editor** in the app.
- New devices: **Coyote 2.0** output, **Pawprint** (press, single/double/long press, motion) and **Civet** (pressure, with guided calibration, drift-following clench detection, a prolonged test and an idle leak test).
- New **Control** and **Scenes** pages, a *Connect at launch* option, and `--headless` mode.
- A hands-on [test checklist](docs/TEST_CHECKLIST.md) for trying everything with real hardware.

See [CHANGELOG.md](CHANGELOG.md).

## Requirements

- Windows 10/11; a Bluetooth LE adapter for DG-LAB.
- Intiface Central with its **Device WebSocket Server** enabled (usually port `54817`).
- For PiShock: your username, API key, and the numeric hub (clientId) and shocker IDs. Not needed for DG-LAB-only use.
- To build: Python 3.11–3.13 on the build PC. The finished `.exe` needs no Python.

## Build

Run `build_windows.bat`. It creates a virtual environment, installs dependencies, runs the test suite, and produces `dist\PiShock-Intiface-Bridge.exe`. To run without building: `pip install -r requirements.txt`, then `python main.py`.

## First run

The Dashboard shows a three-step checklist until something is configured.

1. **Intiface page** — in Intiface Central, enable the Device WebSocket Server. Under *Manage Websocket Devices*, add protocol `lovense` with Device Address **`LVSDevice`** (exactly that). Click **Test connection**; it registers a temporary, non-physical device for a few seconds and never sends output.
2. **PiShock page** (optional) — enter your username and API key, then **Save** and **Connect**. The key is encrypted with Windows DPAPI and never logged. Select a shocker and switch on the outputs to expose; **Test beep** confirms you have the right ID.
3. **DG-LAB devices page** (optional) — put the device in pairing mode (Opossum: press power five times; Coyote 3.0 / 2.0 and Pawprint: switch it on; Civet: press power five times until the Bluetooth icon is yellow) and close the DG-LAB phone app. Click **Scan**, select it, then **Remember & connect**. Remembered devices reconnect by themselves later. A Pawprint named `47L120100` has old firmware; update it in the DG-LAB app first.
4. Switch on **Expose** for each DG-LAB channel you want in Intiface.
5. **Control page** (optional) — to let other programs in, switch on *Allow external control* for the outputs they may use, then turn on the WebSocket API and/or OSC.

## The pages

- **Dashboard** — everything live at a glance. Each shocker shows its three outputs: expose switch, Intiface state and last command. Each DG-LAB channel shows its expose switch, a mini waveform with playhead, a quick waveform selector and its live level. Recent activity sits at the bottom.
- **PiShock** — account, shockers (add, remove, test, expose).
- **DG-LAB devices** — remembered controllers (reconnect, rename, forget, auto-reconnect), pairing and scan comparison.
- **Waveforms** — laid out like the DG-LAB app (details below).
- **Intiface** — the Device WebSocket address, connection test, setup checklist, and every virtual device with its address, live state and a **Shows as** drop-down.
- **Control** — *Allow external control* per output, the WebSocket API (port, token, connected clients), HTTP (port, curl example), OSC (ports, hold time, VRChat avatar-parameter map), LAN access, and *Release all external*.
- **Scenes** — play, stop and signal scene files; an editor with live checking, step templates and ID lists; *Add examples*; a short step reference.
- **Activity log** — filter by *Problems*, *PiShock*, *DG-LAB*, *Intiface* or *API · OSC · Scenes*. Credentials are never logged.
- **Settings** (bottom of the sidebar) — PiShock timing & limits with *Reset to defaults*, *Connect to PiShock when the app starts*, the theme (dark/light), and the folder holding `settings.json` and `bridge.log`.

## External control, scenes and the Pawprint

How it fits together:
- Every output can be driven by several **sources** at once: Intiface, each API client, OSC, and the scene player. The output follows the **highest** level any of them holds.
- A source's levels are **released** when it goes away (API client disconnects, scene ends). Nothing resumes by itself after you turn a permission off.
- **Allow external control** (Control page) is separate from **Expose** (Intiface). Both are off by default.
- All PiShock rules still apply to every source, and the bridge still never sends an automatic STOP.
- The API and OSC listen on this PC only unless you allow your network. The API needs a token (shown on the Control page; it is stored in `settings.json`). OSC has no password.
- **Pawprint:** the bridge runs it in raw sensor mode (100 ms reports) and turns that into *press*, *release*, *single/double/long press*, *motion* and *battery* events. Motion sensitivity and long-press time are set on its Dashboard tile. Scenes can wait for the events; API clients and OSC receive them. Its shoulder light can be set from the Dashboard, a scene or the API.
- **Civet:** pressure in kPa every 100 ms. The Civet only reports pressure, and it slowly loses some by itself while the resting point shifts with position, so the bridge does the clench detection:
  - **Calibrate…** (Dashboard tile) walks you through relaxing, then clenching and releasing three times. It learns your resting level, clench strength and the sensor's noise. Without calibration a fixed *Squeeze at* kPa level is used.
  - After calibration the **level** is measured against a resting **baseline** that follows falling pressure and slow shifts, pauses while you clench, and is measured in % of your calibrated clench. With *Adapt to weakening clenches* on, it also follows clenches that get weaker as the pressure drops, within safe limits. Short spikes are ignored, and a steady shift isn't taken for an endless clench. When the signal has faded too far, the tile says to calibrate again.
  - **Sensitivity** (Low / Medium / High) sets where a clench starts: 65 / 50 / 35 % of your calibrated clench.
  - **Prolonged test…** asks you to clench at random moments for 5–180 minutes, records everything, replays the recording with every sensitivity and adapt setting, and offers the best one.
  - **Idle leak test…** records the pressure while the Civet lies inflated and untouched, and reports how fast it falls and whether that slows down.
  - Recordings go to the `civet_logs` folder next to `settings.json`. `python -m pishock_bridge.civet_tune <file>` replays one and prints the comparison again.
  - Events: *squeeze*, *relax*, *level*, *status*, plus calibration and test prompts, which reach scenes, API clients and OSC (e.g. to show prompts in VR). Scenes can calibrate, wait for a squeeze or a level, or let the level steer an output with *follow*.
  - *Zero* takes the current pressure as zero.
- **Coyote 2.0:** works like the Coyote 3.0 (Expose, waveforms including the official Coyote ones, *Strength at 100 %* in the same units as the DG-LAB app). It takes one pulse set per 100 ms, so each waveform's four 25 ms slots are averaged. DG-LAB's published documents disagree about which socket is A and which is B; if they come out reversed, turn on *Swap A/B* on its Dashboard card.
- **Headless:** `python main.py --headless [--pishock] [--play <scene>]` runs the same hub without a window, with the app's settings. (The packaged `.exe` is a windowed program, so in headless mode it writes only to `bridge.log`; run it from Python to see the console.)

Full reference: [docs/API.md](docs/API.md) (WebSocket API and OSC) and [docs/SCENES.md](docs/SCENES.md). Examples: [`examples/api_client.py`](examples/api_client.py) and [`examples/scenes/`](examples/scenes).

## Waveforms

- **Channel dials** — one ring per channel. On a Coyote the big number is the current strength in device units, as in the DG-LAB app; below it is the maximum (*Strength at 100 %*), which −/+ adjust. On an Opossum it shows the input level, and −/+ adjust the amplitude. Each dial also has the channel's *Expose* switch and Intiface state.
- **Channel A / Channel B tabs** — choose which channel the library and editor below apply to.
- **Library:**
  - **DG-LAB classics:** the official waveforms, shown with their DG-LAB names (呼吸 Breathing, 潮汐 Tide, 连击 Pulsating, …). The Coyote gets its 24; the Opossum gets its own 20 (闹钟 Alarm, 暗涌 Undertow, …).
  - **Basic shapes:** the bridge's own presets (Steady, Pulse, Sine, …).
  - **My waveforms:** your Custom waveform and any imported audio clip, plus *Import audio*, *Import JSON* and *Export JSON*.
- **Editor** — previews one loop slot by slot. On the Coyote it also shows a frequency lane when the waveform sets its own frequencies. Settings: *Amplitude*, *Loop length* (basic shapes and Custom), and on the Coyote *Frequency* and *Strength at 100 %*.
- **✎ Customize** — turns any waveform into editable steps. Official ones keep their exact 100 ms timing and per-step frequencies.
- **Step editor** (Custom) — click or drag across the bars to paint intensities; right-drag paints zero. On the Coyote, a second lane sets each step's frequency. You can choose 2–100 steps and how the signal moves between them (*Hold*, *Ramp*, *Smooth*); there's also *Edit steps as text*.
- Changes apply about 300 ms after you stop editing.

The official waveforms reproduce DG-LAB's frames exactly: the same frequency and intensity bytes every 25 ms (checked by the tests). They come from DG-LAB's own Python kit (`dungeonlab-open/dglab-kit-python`), which is published under **GPL-3.0**. They sit in their own file, `pishock_bridge/dglab_official.py`, with attribution. If you publish builds, check whether GPL obligations apply. Deleting that one file removes them and leaves the basic shapes.

## Output behaviour

**PiShock:**
- Vibration follows the newest non-zero input and ignores brief zero glitches. It is rate-limited, and repeats only while fresh input keeps arriving.
- Beep fires at or above its trigger level after its cooldown.
- Shock sends **one** command with the full configured duration per accepted trigger.
- Defaults: vibration 2 s, beep 2 s with a 2 s cooldown, shock 4 s with a 1 s cooldown. Saved settings keep their values; use *Reset to defaults* on the Settings page to adopt the new ones.
- **Any value may be 0:**
  - A duration of 0, or max shock 0 %, means that output is not sent, and the log says why.
  - Max duration 0 means no extra cap.
  - A trigger of 0 % fires on any non-zero input; releasing the slider never fires.
  - Durations go up to 15 s (PiShock's own maximum) and cooldowns up to 10 min.
- Separately, the bridge keeps about 0.8 s between consecutive commands to one shocker, so the hub is not flooded.
- The bridge **never sends an automatic PiShock STOP** (`m=e`). There is no arming step and no confirmation pop-up.
- If PiShock doesn't acknowledge a command within 3 s, the failure is shown and logged. The Intiface device stays connected, and nothing is retried.

**DG-LAB (100 ms Bluetooth frames, four 25 ms slots per channel):**
- Intiface 0–20 maps to 0–100 %. The level sets the channel intensity: Opossum B3 0–200, or Coyote strength scaled by *Strength at 100 %*. The waveform fills the 25 ms slots, scaled by *Amplitude*. On the Coyote each slot also carries a frequency code.
- When a channel's Intiface connection ends, its input is cleared to 0. Switching *Expose* off lets one zero-level frame go out before the stream stops.
- If the Bluetooth link drops, Intiface input is cleared (its session re-sends). Levels still held by a connected API client, OSC or a playing scene come back when the controller reconnects. *Reconnect*, *Forget* and pairing clear everything.
- The Coyote's own soft limit still applies; the bridge never changes it.
- "Streaming" or a PiShock "ACK" means the write or acknowledgement succeeded. **Neither proves what the hardware physically did.** Test off-body first.

## Troubleshooting

| Symptom | Try |
|---|---|
| Intiface test: "no DeviceType" | Device WebSocket Server on? Protocol `lovense`, Device Address exactly `LVSDevice`? Same port in both places? |
| Device vanished from Intiface after changing "Shows as" | Expected: it re-registers under the new model with the same address. Select it again in your app. |
| PiShock: "HTTP 401/403" | Username or API key wrong. Retries back off up to 30 s. |
| PiShock: test beep ACKed but nothing happens | The hub/shocker IDs are probably wrong (numeric, not names). |
| PiShock: log says "not sent (… is 0 s)" | That duration or max shock is set to 0 on the Settings page. |
| DG-LAB: "waiting for first BLE write" / "writer ended" | Click **Reconnect**; make sure the DG-LAB phone app is closed. |
| Settings reset to defaults | An unreadable `settings.json` is kept as `settings.invalid-<date>.json` next to it. |
| API/OSC: "External control is off for …" | Switch on *Allow external control* for that output on the Control page. |
| API/OSC: "Could not listen on port …" | Another program uses that port; pick another on the Control page. |
| Scene: "unknown output" | The scene's output IDs don't match your devices; use *Copy IDs* on the Control page. |
| Pawprint pairs but shows no presses | Check its firmware (`47L120300` is V1.1); close the DG-LAB phone app; click *Reconnect*. |
| Coyote 2.0: channel A plays on the B socket | Turn on *Swap A/B* on its Dashboard card. |
| Coyote 2.0: connects but nothing is felt | Raise *Strength at 100 %*; check the log for write errors. Please report it — the 2.0 driver follows the published protocol but hasn't been tried on hardware. |
| Civet reads a constant offset | Click *Zero* on its Dashboard tile with no pressure applied. |
| Civet triggers too easily / misses clenches | Calibrate again; then run a *Prolonged test…* and use its recommendation. |
| Civet: "Calibrate again" warning | The pressure fell a lot or clenches read much weaker than at calibration. Re-inflate or re-seat it if needed, then calibrate again. |

## Verification status

- **Automated tests: 199 passed.** They cover the WebSocket and HTTP APIs end to end (token, permissions, levels, pulses, vibration freshness, release on disconnect), OSC in and out, scenes (Pawprint and Civet waits, gestures, follow, calibration, timeouts, signals, loops, permission checks), simulated two-hour Civet sessions with pressure loss, position shifts and spikes, the Pawprint, Civet and Coyote 2.0 protocols (the latter through the Bluetooth manager with a fake link), all 24 official Coyote waveforms byte-for-byte, the zero rules, "Shows as" re-registration, and 9 GUI tests driving the real window (including the scene editor).
- Developed on Linux with headless stand-ins for Tk and `websockets`. Your Windows build has since passed the 0.3.0 suite with real Tk; `build_windows.bat` re-runs everything with the real libraries.
- Not verified on real PiShock or DG-LAB hardware (including the Pawprint, Civet and Coyote 2.0) or a real Intiface installation — see [docs/TEST_CHECKLIST.md](docs/TEST_CHECKLIST.md).

## Protocol and data sources

- [DG-LAB Pawprint protocol](https://github.com/dungeonlab-open/dglab-bluetooth-protocol/blob/main/paw-prints/README.md) · [Civet](https://github.com/dungeonlab-open/dglab-bluetooth-protocol/blob/main/civet-edging-sensor/README.md) · [Opossum](https://github.com/dungeonlab-open/dglab-bluetooth-protocol/blob/main/opossum-vibrate-controller/README.md) · [Coyote 3.0](https://github.com/dungeonlab-open/dglab-bluetooth-protocol/blob/main/coyote/v3/README.md) · [Coyote 2.0](https://github.com/dungeonlab-open/dglab-bluetooth-protocol/blob/main/coyote/v2/README.md)
- [DG-LAB official waveform data (dglab-kit-python, GPL-3.0)](https://github.com/dungeonlab-open/dglab-kit-python)
- [Buttplug Lovense protocol](https://buttplug.io/stpihkal/protocols/lovense/) · Buttplug device config (single-vibrator Lovense models)

## Source map

| Path | Purpose |
|---|---|
| `pishock_bridge/ui/` | Interface: `app.py` (window, events, persistence), `pages/` (one module per page), `widgets.py`, `waveform.py` (tiles, preview, step editor), `theme.py` |
| `pishock_bridge/hub/` | The hub: `core.py` (devices, live state, permissions), `server.py` (WebSocket API, HTTP, OSC), `scenes.py` (scene player and files), `osc.py`, `bus.py` (events), `ids.py` |
| `pishock_bridge/mixer.py` | Highest-level-wins mixing of control sources for PiShock |
| `pishock_bridge/dglab_pawprint.py`, `dglab_civet.py` | Pawprint and Civet protocols and sensor sessions |
| `pishock_bridge/civet_detect.py`, `civet_tune.py` | Civet clench detection, calibration, prolonged and leak tests, recordings and the replay tool |
| `pishock_bridge/headless.py` | `main.py --headless` |
| `pishock_bridge/gui.py` | Entry point kept for `main.py` / PyInstaller |
| `pishock_bridge/pishock.py`, `controller.py` | PiShock cloud broker and command policy |
| `pishock_bridge/intiface.py`, `service.py` | Virtual Intiface devices for PiShock, worker thread |
| `pishock_bridge/dglab_patterns.py`, `dglab_official.py` | Waveform engine; official DG-LAB waveform data |
| `pishock_bridge/dglab_*.py` | DG-LAB scanning, connection, packets, audio import, virtual channels |
| `pishock_bridge/models.py`, `credentials.py` | Settings (`%APPDATA%\PiShockIntifaceBridge\settings.json`) and DPAPI key storage |
| `docs/`, `examples/` | API, OSC and scene reference; example client and scenes |
| `tests/` | Automated tests (`pytest`) |
