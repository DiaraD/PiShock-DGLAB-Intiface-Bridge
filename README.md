# PiShock · DG-LAB → Intiface Bridge v0.4.0

A **Windows 10/11 desktop app** that makes PiShock shockers (via the PiShock cloud API) and DG-LAB controllers (via Bluetooth LE) show up in **Intiface Central** as independent devices. Apps such as **OSC Goes Brrr** can then select and drive each output separately.

| Hardware | How it connects | Appears in Intiface as (default) |
|---|---|---|
| PiShock shocker | PiShock cloud WebSocket | Up to 3 devices: Vibration (Lovense Hush), Beep (Lush), Shock (Domi) |
| DG-LAB Opossum vibration controller (V1) | Bluetooth LE | Channel A + Channel B (Lovense Ambi each) |
| DG-LAB Coyote 3.0 e-stim | Bluetooth LE | Channel A + Channel B (Lovense Domi each) |
| DG-LAB Coyote 2.0 | Bluetooth LE (connect only) | Not exposed — output protocol not implemented |

The Lovense names are **compatibility labels only**. Each output has its own stable address, and on the **Intiface** page you can choose which Lovense model it shows as.

**New in 0.4.0:**
- The Waveforms page is rebuilt in the style of the DG-LAB app.
- All of DG-LAB's official waveforms are included: 24 for the Coyote and 20 for the Opossum.
- A new step editor where you paint your own waveforms.
- A **Settings** page in the sidebar.
- A selectable "Shows as" model for every output.
- New defaults: vibration 2 s, beep 2 s, beep cooldown 2 s.
- Every timing value may now be 0.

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
3. **DG-LAB devices page** (optional) — put the controller in pairing mode (Opossum: press power five times; Coyote 3.0: switch it on) and close the DG-LAB phone app. Click **Scan**, select it, then **Remember & connect**. Remembered controllers reconnect by themselves later.
4. Switch on **Expose** for each DG-LAB channel you want.

## The pages

- **Dashboard** — everything live at a glance. Each shocker shows its three outputs: expose switch, Intiface state and last command. Each DG-LAB channel shows its expose switch, a mini waveform with playhead, a quick waveform selector and its live level. Recent activity sits at the bottom.
- **PiShock** — account, shockers (add, remove, test, expose).
- **DG-LAB devices** — remembered controllers (reconnect, rename, forget, auto-reconnect), pairing and scan comparison.
- **Waveforms** — laid out like the DG-LAB app (details below).
- **Intiface** — the Device WebSocket address, connection test, setup checklist, and every virtual device with its address, live state and a **Shows as** drop-down.
- **Activity log** — filter by *Problems*, *PiShock*, *DG-LAB* or *Intiface*. Credentials are never logged.
- **Settings** (bottom of the sidebar) — PiShock timing & limits with *Reset to defaults*, the theme (dark/light), and the folder holding `settings.json` and `bridge.log`.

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
- The Coyote's own soft limit still applies; the bridge never changes it.
- "Streaming" or a PiShock "ACK" means the write or acknowledgement succeeded. **Neither proves what the hardware physically did.** Test off-body first.

## Sessions: bridge-side safety

The session console isn't built yet. Until something starts a session, the bridge behaves exactly as before. Once a session begins, `pishock_bridge/session_guard.py` enforces these rules in the bridge itself, next to the hardware:

- **Paused or stopped:**
  - Every DG-LAB frame carries level 0. This is checked on every 100 ms frame, whatever the input says.
  - PiShock commands are refused.
  - A PiShock STOP (`m=e`) goes to every shocker on pause, stop and end, and also when a session begins.
- **Ceilings:** during a session, the Coyote "Strength at 100 %", the Opossum intensity and the PiShock shock level are clamped to the session ceilings.
- **The console is the only source of output:**
  - From the moment a session begins, every virtual device is withdrawn from Intiface (Expose is forced off). Intiface input and the test buttons are refused.
  - The console drives claimed DG-LAB channels and the thigh pulse directly, through the guard.
  - Exposure stays off after the session ends, until `unlock_exposure()` is called.
- **Thigh pulse:**
  - Uses the shortest session pulse: 1000 ms, or 300 ms once the harness has heard the hub honour it.
  - Disabled until harness test k passes.
  - Until the STOP test passes, a stop is assumed to land up to one pulse late.

For the console, the API is:
- `begin(Ceilings)`, `pause()`, `stop()`, `resume(confirmation)` and `end()`
- `claim_dg()` and `set_dg_level()` for DG-LAB channels
- `BridgeService.session_pulse()` for the thigh pulse

## PawPrint buttons

PawPrint wireless buttons (`47L120…`) share the Coyote 3.0 and Opossum Bluetooth service, so they are listed as **input-only** devices. They never appear among scan matches and can never be paired or saved as an output.

`pishock_bridge/pawprint.py` implements the published PawPrint protocol, using only the buttons' built-in controls:
- press/release and raw modes
- the shoulder lights, battery, trigger and cancel messages
- the required 0x50 command after every connection
- a heartbeat: each ping re-sends the current 0x50 and waits for the button's 0x51 reply

Nothing is connected to the buttons; the external voltage input isn't used. Everything is logged to CSV. The test harness for the five open hardware questions is described in [PAWPRINT_TESTS.md](PAWPRINT_TESTS.md).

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

## Verification status

- **Automated tests: 184 passed** on Linux (the GUI tests need Tk and were skipped there).
- Previously: **152 passed.** They cover all 24 official Coyote waveforms reproduced byte-for-byte, Custom per-step frequencies, the zero rules, "Shows as" re-registration, and 7 GUI tests driving the real window.
- Developed on Linux with headless stand-ins for Tk and `websockets`. Your Windows build has since passed the 0.3.0 suite with real Tk; `build_windows.bat` re-runs everything with the real libraries.
- Not verified on real PiShock or DG-LAB hardware or a real Intiface installation.

## Protocol and data sources

- [DG-LAB Opossum protocol](https://github.com/dungeonlab-open/dglab-bluetooth-protocol/blob/main/opossum-vibrate-controller/README.md) · [Coyote 3.0](https://github.com/dungeonlab-open/dglab-bluetooth-protocol/blob/main/coyote/v3/README.md) · [Coyote 2.0](https://github.com/dungeonlab-open/dglab-bluetooth-protocol/blob/main/coyote/v2/README.md)
- [DG-LAB official waveform data (dglab-kit-python, GPL-3.0)](https://github.com/dungeonlab-open/dglab-kit-python)
- [Buttplug Lovense protocol](https://buttplug.io/stpihkal/protocols/lovense/) · Buttplug device config (single-vibrator Lovense models)

## Source map

| Path | Purpose |
|---|---|
| `pishock_bridge/ui/` | Interface: `app.py` (window, events, persistence), `pages/` (one module per page), `widgets.py`, `waveform.py` (tiles, preview, step editor), `theme.py` |
| `pishock_bridge/gui.py` | Entry point kept for `main.py` / PyInstaller |
| `pishock_bridge/pishock.py`, `controller.py` | PiShock cloud broker and command policy |
| `pishock_bridge/intiface.py`, `service.py` | Virtual Intiface devices for PiShock, worker thread |
| `pishock_bridge/dglab_patterns.py`, `dglab_official.py` | Waveform engine; official DG-LAB waveform data |
| `pishock_bridge/dglab_*.py` | DG-LAB scanning, connection, packets, audio import, virtual channels |
| `pishock_bridge/models.py`, `credentials.py` | Settings (`%APPDATA%\PiShockIntifaceBridge\settings.json`) and DPAPI key storage |
| `pishock_bridge/session_guard.py` | Bridge-side session gate: stopped state, ceilings, Intiface exclusion, STOP path |
| `pishock_bridge/pawprint.py` | PawPrint protocol, BLE link, ping heartbeat and CSV event log |
| `pishock_bridge/pawprint_harness/` | The five hardware tests: `runner.py` (CLI), `analysis.py` (CSV analysis), `status.py` (order, results, fallbacks) |
| `tests/` | Automated tests (`pytest`) |
