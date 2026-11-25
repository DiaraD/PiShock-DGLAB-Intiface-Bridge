# PiShock · DG-LAB → Intiface Bridge v0.3.0

A **Windows 10/11 desktop app** that makes PiShock shockers (via the PiShock cloud API) and DG-LAB controllers (via Bluetooth LE) show up in **Intiface Central** as independent devices. Apps such as **OSC Goes Brrr** can then select and drive each output separately.

| Hardware | How it connects | Appears in Intiface as |
|---|---|---|
| PiShock shocker | PiShock cloud WebSocket (no USB, no hub Wi-Fi changes) | Up to 3 devices: Vibration (Lovense Hush), Beep (Lush), Shock (Domi) |
| DG-LAB Opossum vibration controller (V1) | Bluetooth LE | Channel A + Channel B (Lovense Ambi each) |
| DG-LAB Coyote 3.0 e-stim | Bluetooth LE | Channel A + Channel B (Lovense Domi each) |
| DG-LAB Coyote 2.0 | Bluetooth LE (connect only) | Not exposed — output protocol not implemented |

The Lovense names are **compatibility labels only**. Every output has its own stable address, so you can tell them apart and rename them in Intiface.

**What's new in 0.3.0:** a redesigned interface (dark/light theme, sidebar pages, live dashboard) plus a set of reliability fixes. See [CHANGELOG.md](CHANGELOG.md). Two of them change how things feel: the Opossum intensity response is now linear, and DG-LAB channels drop to zero when Intiface goes away. Both are explained under [Output behaviour](#output-behaviour).

## Requirements

- Windows 10/11; a Bluetooth LE adapter for DG-LAB.
- Intiface Central with its **Device WebSocket Server** enabled (usually port `54817`).
- For PiShock: your username, API key, and the numeric hub (clientId) and shocker IDs. Not needed for DG-LAB-only use.
- To build: Python 3.11–3.13 on the build PC. The finished `.exe` needs no Python.

## Build

Run `build_windows.bat`. It creates a virtual environment, installs dependencies, runs the test suite, and produces `dist\PiShock-Intiface-Bridge.exe`.

## First run

The Dashboard shows a three-step checklist until something is configured.

1. **Intiface page** — in Intiface Central, enable the Device WebSocket Server. Under *Manage Websocket Devices*, add protocol `lovense` with Device Address **`LVSDevice`** (exactly that — not `localhost` or `127.0.0.1`). Click **Test connection**. The test registers a temporary, non-physical device for a few seconds and never sends output.
2. **PiShock page** (optional) — enter your username and API key, then **Save** and **Connect**. The key is encrypted with Windows DPAPI and never logged. Shockers are discovered automatically; you can also add them by numeric ID. Select a shocker and switch on the outputs to expose. Use **Test beep** to confirm you have the right ID.
3. **DG-LAB devices page** (optional) — put the controller in pairing mode (Opossum: press power five times; Coyote 3.0: switch it on) and close the DG-LAB phone app. Then click **Scan**, select the controller and click **Remember & connect**. Remembered controllers reconnect by themselves on later launches.
4. Switch on **Expose** for each DG-LAB channel you want (Dashboard or Waveforms page). Each exposed output appears in Intiface; the **Intiface** page lists every virtual device, its address and whether Intiface has registered it.

## The pages

- **Dashboard** — everything live at a glance: PiShock connection and, per shocker, three output tiles. Each tile has an expose switch, the Intiface registration state and the last command, e.g. `20% for 4s · ACK`. Each DG-LAB controller gets two channel tiles with an expose switch, a mini waveform with playhead, a quick pattern selector, the live input level and the Bluetooth stream state. Recent activity sits at the bottom.
- **PiShock** — account, shockers (add, remove, test, expose), and timing and limits grouped into *Durations*, *Cooldowns* and *Limits & triggers*. Hover a setting's name to see what it does. Fields show red while a value is invalid, and an **Unsaved changes** marker appears until you save. Switches save on their own.
- **DG-LAB devices** — remembered controllers (reconnect, rename, forget, auto-reconnect), pairing, and a two-scan comparison for controllers that don't show up.
- **Waveforms** — per controller, Channel A and Channel B editors side by side (stacked on narrow windows):
  - Drag the orange points to shape the curve, double-click to add a point, right-click to remove one. Editing a preset turns it into an editable *Custom* curve.
  - *Between points* chooses Step, Linear or Sine interpolation.
  - Number fields can be typed, dragged with the `⇕` grip, or stepped with ↑/↓ (PgUp/PgDn for ×10).
  - **Import audio…** turns MP3/WAV/FLAC/OGG into a 25 ms intensity envelope. **Import/Export JSON** uses the bridge's `pishock-dglab-envelope-v1` format.
  - Changes apply automatically about 300 ms after you stop editing.
- **Intiface** — the Device WebSocket address, connection test, setup checklist, and a live table of every virtual device. **Copy list** copies it.
- **Activity log** — filter by *Problems*, *PiShock*, *DG-LAB* or *Intiface*. **Open log folder** opens `%APPDATA%\PiShockIntifaceBridge\`, where `bridge.log` lives. Credentials are never logged.

Use the sidebar link to switch between the dark and light theme. Window size and theme are remembered.

## Output behaviour

**PiShock (unchanged since v0.1.9):**
- Vibration follows the newest non-zero input and ignores brief zero glitches. It is rate-limited, and repeats only while fresh input keeps arriving.
- Beep fires at or above its trigger level after its cooldown.
- Shock sends **one** command with the full configured duration per accepted trigger (e.g. `m=s, d=4000`). The cooldown (default 1 s, 0 allowed) starts after it ends.
- The bridge **never sends an automatic PiShock STOP** (`m=e`): not on slider release, mode change, disconnect or error.
- There is no arming step and no confirmation pop-up; *Expose Shock* is a saved switch.
- If PiShock does not acknowledge a command within 3 s, the failure is shown and logged. The Intiface device stays connected, and nothing is retried.

**DG-LAB (100 ms Bluetooth frames, four 25 ms slots per channel):**
- Intiface levels 0–20 map to 0–100 %. The **level** sets the channel intensity: Opossum B3 0–200, or Coyote absolute strength 0–200 scaled by *Strength at 100 %*. The **pattern** fills the 25 ms slots, scaled by *Amplitude*.
- *Changed in 0.3.0:* on the Opossum the level is now applied once. Before, the level set B3 intensity and also shrank the pattern slots, so 50 % input produced roughly 25 % output. Mid-range levels will now feel stronger than in 0.2.x; 0 % and 100 % are unchanged.
- *Changed in 0.3.0:* when a channel's Intiface connection ends (Intiface closed or crashed), its buffered input is cleared to 0. This matches the PiShock side, instead of replaying the last level indefinitely with nothing controlling it. Switching a channel's *Expose* off lets one normal zero-level frame go out before the stream stops. No new packet types are sent.
- Coyote's own soft limit (set on the device or in the DG-LAB app) still applies; the bridge never changes it.
- "Streaming", or a PiShock "ACK", means the Bluetooth write or broker acknowledgement succeeded. **Neither proves what the hardware physically did.** Test off-body first.

## Troubleshooting

| Symptom | Try |
|---|---|
| Intiface page test: "no DeviceType" | Device WebSocket Server on? Protocol `lovense`, Device Address exactly `LVSDevice`? Same port in both places? |
| PiShock: "HTTP 401/403" | Username or API key wrong. Retries back off up to 30 s. |
| PiShock: test beep ACKed but nothing happens | The hub/shocker IDs are probably wrong (they are numeric, not the names). |
| DG-LAB: "waiting for first BLE write" or "writer ended" | Click **Reconnect**. Make sure the DG-LAB phone app is closed. The writer now continues even if notifications fail, and a hung write is reported after 3 s. |
| DG-LAB controller not found | Pairing mode, phone app closed, then use *Compare two scans* on the DG-LAB page. |
| Controller needs a reset after closing the app | 0.3.0 closes Bluetooth links cleanly on exit. If it still happens, please report it — this has not been verified on hardware yet. |
| Settings reset to defaults | An unreadable `settings.json` is now kept as `settings.invalid-<date>.json` next to it, instead of being overwritten. |

## Verification status

- **Automated tests: 114 passed.** That's the original 93, 15 new regression tests for the 0.3.0 fixes and 6 GUI smoke tests; the GUI tests drive the real window with injected backend events.
- The 0.3.0 changes were developed and tested on Linux with **headless stand-ins** for Tk and `websockets`; no display or package installation was available there. The GUI has **not yet been looked at on a real screen**. Before relying on it, run `build_windows.bat`, which re-runs the whole suite with real Tk/websockets, and check the window.
- No real PiShock, DG-LAB hardware, Intiface installation or Windows WinRT Bluetooth path was available. Hardware behaviour notes from earlier releases (see `HANDOVER.md` in the project package) still apply.

## Protocol sources

- [DG-LAB Opossum protocol](https://github.com/dungeonlab-open/dglab-bluetooth-protocol/blob/main/opossum-vibrate-controller/README.md) · [Coyote 3.0](https://github.com/dungeonlab-open/dglab-bluetooth-protocol/blob/main/coyote/v3/README.md) · [Coyote 2.0](https://github.com/dungeonlab-open/dglab-bluetooth-protocol/blob/main/coyote/v2/README.md)
- [Buttplug Lovense protocol](https://buttplug.io/stpihkal/protocols/lovense/) · [Intiface](https://intiface.com/)

## Source map

| Path | Purpose |
|---|---|
| `pishock_bridge/ui/` | Interface: `app.py` (window, events, persistence), `pages/` (one module per page), `widgets.py`, `waveform.py`, `theme.py` |
| `pishock_bridge/gui.py` | Entry point kept for `main.py` / PyInstaller |
| `pishock_bridge/pishock.py`, `controller.py` | PiShock cloud broker and command policy |
| `pishock_bridge/intiface.py`, `service.py` | Virtual Intiface devices for PiShock, worker thread |
| `pishock_bridge/dglab_*.py` | DG-LAB scanning, connection, packet encoding, patterns, audio import, virtual channels |
| `pishock_bridge/models.py`, `credentials.py` | Settings (`%APPDATA%\PiShockIntifaceBridge\settings.json`) and DPAPI key storage |
| `tests/` | Automated tests (`pytest`) |
