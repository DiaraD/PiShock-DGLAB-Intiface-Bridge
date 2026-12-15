# Changelog

## Unreleased: PawPrint support, session safety, test harness

### Session safety in the bridge (`session_guard.py`)
- A process-wide session guard shared by the PiShock service and every DG-LAB worker.
- **Paused, stopped or ended:**
  - Every DG-LAB frame is level 0, checked per frame.
  - PiShock commands are refused.
  - `Controller.session_stop()` sends `m=e` to every shocker. This is the only automatic STOP in the bridge. It also runs when a session begins.
- **Ceilings enforced in the bridge:** Coyote "Strength at 100 %" (profiles included), Opossum B3 intensity, and PiShock shock level.
- **During a session nothing is registered with Intiface:**
  - Intiface input, test beep and test vibration are refused.
  - The console drives claimed DG-LAB channels directly.
  - Exposure stays locked after the session until explicitly unlocked.
- **Thigh pulse (`Controller.session_pulse`):**
  - Shortest session duration (1000 ms; 300 ms only after the harness verifies it), level capped.
  - Refused until harness test k passes.
  - A stop is assumed to land up to one pulse late until the STOP test passes.

### PawPrint buttons
- `47L120…` names are input-only devices. They never appear among scan matches, the app refuses to pair them, and `pair_initial` refuses them before connecting.
- New `pawprint.py`, using only the buttons' built-in controls (nothing is connected to them; the external voltage input isn't used):
  - encoders checked byte-for-byte against the protocol document's examples
  - message parser
  - BLE link that sends 0x50 immediately after every (re)connection
  - ping heartbeat: re-send the current 0x50 and wait for the 0x51 reply; `PingMonitor` reports a button whose replies stop
  - thread-safe CSV event log

### Test harness (`pawprint_harness/`)
- Five tests in a fixed order: k first, then ping, stop, crash, and the slow j (2 h) last. No tick box or test plug is needed.
- Results come only from the CSV log, and every fallback stays in force until its test passes. See PAWPRINT_TESTS.md.

### Tests
- 39 new automated tests: protocol vectors, link behaviour, the ping heartbeat, PawPrint exclusion, guard states, driver clamps and holds, controller gating, a DG-LAB worker streaming in a session without Intiface, and every analysis on synthetic logs, and error handling in the runner.

## 0.4.0 — 2026-11-25

### Waveforms, in the style of the DG-LAB app
- Gold-on-black theme like the DG-LAB app.
- New Waveforms page: channel dials (Coyote shows the current strength in device units and the maximum, adjusted with −/+), gold Channel A/B tabs, a tile library and an editor for the selected channel.
- All official DG-LAB waveforms from DG-LAB's own `dglab-kit-python` (GPL-3.0; data kept in `dglab_official.py` with attribution): 24 Coyote (挤压, 气泡, …, 呼吸, 潮汐, 连击, …, 挑逗1, 挑逗2) and 20 Opossum. They play at their native 100 ms timing, and on the Coyote with their own per-25 ms frequencies. Tests check that every Coyote waveform is reproduced byte-for-byte.
- Coyote packets now carry per-slot frequency codes (same 4-byte field as before), used by official waveforms and by Custom steps with their own frequencies.
- New step editor replaces the point editor: paint bars by clicking or dragging (right-drag paints zero), with a frequency lane on the Coyote; 2–100 steps (was 32); Hold/Ramp/Smooth between steps; Clear; text editing.
- "Customize" turns any waveform into editable steps; official ones keep their exact timing and frequencies.
- Preview shows the real 25 ms slots, plus the frequency lane when relevant. Dashboard quick selector lists the official waveforms by name.

### Settings and Intiface
- New **Settings** page in the sidebar: PiShock timing & limits (moved from the PiShock page) with −/+ steppers and *Reset to defaults*, the theme switch (moved from the sidebar footer), and the settings/log folder.
- Defaults: vibration 2 s (was 1.6), beep 2 s (was 1.2), beep cooldown 2 s (was 4). Saved settings are not changed automatically.
- Every timing value may be 0. Duration 0 or max shock 0 % means "not sent" (logged); max duration 0 means no extra cap; trigger 0 % fires on any non-zero input but never on release. Durations up to 15 s (PiShock's maximum), cooldowns up to 10 min, input grace up to 5 s.
- **Shows as**: each virtual device (PiShock mode or DG-LAB channel) can present itself as any single-vibrator Lovense model Intiface knows (Hush, Lush, Domi, Ambi, Ferri, Diamo, Calor, Tenera, Mission, Gush). Changing it re-registers just that device; its address stays the same.

### Tests
- 152 automated tests (was 114): official-waveform byte checks, per-step frequencies, zero rules, model re-registration, and new GUI tests for the library, Customize, step painting, dials, Shows as and Settings.


## 0.3.0 — 2026-11-25

### Interface overhaul
- New window: dark and light themes, a sidebar with six pages (Dashboard, PiShock, DG-LAB devices, Waveforms, Intiface, Activity log), status pills in the header (PiShock, Intiface registrations, DG-LAB connections), and a dismissible error banner instead of the "Last error" line.
- Dashboard: per-shocker output tiles (expose switch, Intiface registration state, last command) and per-channel DG-LAB tiles (expose switch, mini waveform with live playhead, quick pattern selector, live level, stream state); recent activity; first-run checklist.
- PiShock page: inline "add by ID" form (replaces pop-up dialogs), show/hide API key, saved-key badge, timing settings grouped with hover help, red highlighting for invalid values, and an "Unsaved changes" marker.
- DG-LAB devices page: tables for remembered and discovered controllers, rename, scan progress, and scan comparison folded into a troubleshooting section.
- Waveforms page: larger editor with axes, a filled curve, hover/drag value readout and a smooth playhead; A and B side by side per controller with a device selector.
- Intiface page: connection test, setup checklist and a live table of every virtual device (copyable).
- Activity log: colour-coded and filterable.
- Crisp text on high-DPI Windows displays; theme and window size are remembered; the mouse wheel scrolls whichever area is under the pointer.
- Code split into `pishock_bridge/ui/` (theme, widgets, waveform canvas, one module per page). `gui.py` remains the entry point.

### Fixes
- **Toggles were silently not applied** when any timing field held a half-typed or invalid value: every toggle re-validated the whole form. Toggles now save and apply on their own.
- **A slow or failed PiShock acknowledgement disconnected the Intiface device** (the exception ended the virtual device session, so it vanished and re-registered). It is now reported ("PiShock command failed (…)") and the session continues. Still no retry and no STOP.
- Vibration publish failures were lost inside a background task; they are now logged and shown on the Dashboard.
- While PiShock was unreachable, connection-loss cleanup ran and logged every 4 s; it now runs only after a real disconnect, and retries back off from 4 s to 30 s. HTTP 401/403 now say to check username and API key.
- DG-LAB writer: notification subscription can no longer block output (4 s timeout, non-fatal); a hung GATT write is reported after 3 s instead of waiting forever. These are likely contributors to the intermittent Coyote "waiting for first BLE write" state (not verified on hardware).
- **Opossum intensity was applied twice** (B3 level and the pattern slots were both scaled by the Intiface level, giving a squared response). The level is now applied once, as on the Coyote.
- When a DG-LAB channel's Intiface connection ended, the last level kept streaming indefinitely. Buffered input is now cleared to 0 (as on the PiShock side). Un-exposing a channel lets one zero-level frame go out before its writer stops.
- Bluetooth links are now closed cleanly when the app exits (they were abandoned with the process). This may help controllers that needed a reset before they would reconnect (not verified on hardware).
- A failed first pairing no longer leaves a phantom "remembered" device retrying in the background.
- A corrupt `settings.json` is kept as `settings.invalid-<date>.json` instead of being overwritten by defaults on the next save.
- WAV import works even if the `soundfile` library cannot load (standard-library fallback).
- The DPAPI error code is now reported correctly; the HTTP User-Agent reports the real version.
- Errors from "Test beep" / "Test vibration" are now logged.

### Tests
- 114 automated tests: the original 93 (two Opossum expectations updated for the scaling fix), 15 regression tests for the fixes above, and 6 GUI smoke tests (`tests/test_gui_smoke.py`, which replaces the old manual `gui_v024_smoke.py` script).
- Developed and tested on Linux with headless stand-ins for Tk and `websockets`, because neither was installable there. `build_windows.bat` re-runs everything with the real libraries. Not verified on a real screen or real hardware.

## 0.2.4 — 2026-11-23

- Responsive DG-LAB dashboard: Channel 1 and Channel 2 display side by side on wide windows (dashboard width ≥ 780 px), or stack on smaller windows.
- Orange point handles are available for Sine and other built-in envelopes. First edit converts the selected channel to Custom using its sampled shape, while leaving other channels unaffected. Imported audio clips remain full-resolution and are not reduced to editable points.
- Added explicit Step, Linear, and Sine point interpolation; preview and 25ms BLE envelope generator use the exact same interpolation. Existing saved Custom profiles default to Step, maintaining backward compatibility.
- Per-channel interpolation changes preview immediately and auto-persist after the existing 300ms editing debounce. Updated waveform controls and buttons to fit two-column cards.
- Added four targeted waveform/interpolation regression tests, plus an Xvfb drag/edit/layout GUI smoke test. **93 tests passed.**
- PiShock command code, DG-LAB BLE encoding, output dispatch, and Bluetooth reconnection behavior unchanged. Windows executable and live hardware compatibility remain unverified.


## 0.2.3 — 2026-11-23

- Added per-channel MP3/WAV/FLAC/OGG audio import, converting RMS amplitude to a 25ms intensity envelope for existing DG-LAB BLE B0 packets. Audio carrier frequencies and stereo encoding are not transmitted as hardware waveforms.
- New Audio Clip profile preserves entire timed recordings (up to 10 min), stores base64 0..100 amplitude samples in configuration, previews the full clip, and loops while Intiface intensity is positive.
- GUI Import MP3/WAV button per channel; imported clips auto-apply and may be exported/imported as native JSON. Tested with provided Tease01.mp3 (20s / 800 samples).
- Added `soundfile`/`numpy` build dependencies and PyInstaller collection for libsndfile. No external ffmpeg.exe requirement.
- 89 automated tests passed and Xvfb GUI audio import/persistence test passed.
- PiShock controller and DG-LAB BLE packet encoders remain unchanged; no new automatic stops or hardware error logic.
- Actual Windows build and DG-LAB hardware playback remain unverified.

## 0.2.2 — 2026-11-23

- Split GUI into Overview and Config tabs with independent scrollbars. Overview shows concise PiShock/Intiface/DG-LAB statuses, independent channel waveforms, BLE TX and logs. Credentials, output limits, physical device configuration and Bluetooth pairing moved to Config.
- Replaced DG-LAB Apply Pattern with live preview + 300ms coalesced autosave/driver option update. Existing per-device/per-channel profiles migrate automatically.
- Added drag-number grips (up/down, clamped) for amplitude, pattern cycle, Coyote carrier, and strength, while retaining normal direct text entry.
- Added an interactive Custom graph with drag handles, double-click point insertion and right-click deletion (2–32 points), hiding the raw text editor behind an Advanced toggle.
- Added four patterns: Breathing, Heartbeat, Stutter, Steps (10 including Custom), with per-channel profile persistence.
- Changed Opossum virtual model for both A/B to Ambi; Coyote V3 A/B both Domi. Addresses remain independent and deterministic.
- Added native JSON waveform import/export (`pishock-dglab-envelope-v1`); not third-party XToys audio/script support.
- Improved feedback when a BLE output writer starts or exits, without adding stimulation or stop commands.
- 86 automated tests passed; GUI interaction and 720×480/1024×820 Xvfb smoke checks passed. Windows build and live DG-LAB device behavior remain unverified.
- PiShock controller, PiShock cloud command encoder, and DG-LAB BLE packet encoder are unchanged.

## 0.2.1 — 2026-11-23

- Introduced a DG-LAB device dashboard with separate controller cards, Channel 1/2 exposure, live connected status and recent BLE TX levels/packet counters.
- Added six independent waveform envelope profiles (Steady, Pulse, Sine, Ramp, Triangle and Custom), plotted from the same 25ms sample generator used to construct BLE writes.
- Added per-physical-device and per-channel amplitude, cycle, custom steps, and Coyote 3.0 carrier frequency and native strength settings. Persisted using new `dglab_patterns` settings map; older global Coyote defaults are used as migration fallback.
- BLE streams now apply individual channel profiles to the Opossum B0 and Coyote 3.0 B0 packets, with no protocol-format changes to PiShock.
- Added live successful-write feedback every five output frames; stale output indicators are marked separately from connected-device state.
- Removed the confusing global-only DG-LAB waveform entries and selected-device-only exposure checkboxes. Bluetooth pairing and reconnection remain in their own section.
- Added profile/packet/persistence/multidevice regression tests; **82 automated tests passed** and a GUI smoke test rendered four channel cards. Hardware testing remains outstanding.


## 0.2.0 — 2026-11-23

- Added two independent Intiface channel identities for DG-LAB Opossum V1 (Hush and Lush compatibility models) and Coyote 3.0 (Domi and Ambi).
- Implemented official Opossum B3 channel strength writes and 20-byte B0 vibration frames on a 100 ms cadence.
- Implemented official Coyote 3.0 B0 20-byte two-channel steady waveform frames, configurable native strength target, frequency and waveform amplitude.
- Exposing channels is explicit per remembered device, persistent across restarts, and independent of PiShock broker connection.
- Extended Windows paired-device WinRT GATT fallback with output writes and notifications; hardware validation outstanding.
- Coyote 2.0 remains Bluetooth connection-only; it must not receive V3 command frames.
- Added protocol vector, simulated BLE, simulated Intiface, persistence, and GUI tests.
- Preserved PiShock v0.1.9 shock command and cooldown behavior without extra automatic stop commands.


## 0.1.9 — 2026-11-23

- New-installation shock cooldown default is 1,000 ms; permissible range is 0–60,000 ms. Older saved settings are retained.
- Output commands carry finite PiShock API durations. No automatic `m=e` on slider release, mode change, checkbox disable, timeout, disconnect, or publish failure.
- Removed legacy emergency-stop and ARM methods from controller/service. The GUI had already removed those controls.
- Shock cooldown is measured after the configured finite-duration window. The old shared 800 ms throttle does not override shock's zero cooldown setting.
- Output-command exceptions propagate instead of publishing a compensating STOP. Transport connection handling remains.
- DG-LAB discovery/read-only connections are unchanged; DG-LAB output is not implemented.
- 66 local tests pass. Windows build, hardware timing, BLE hardware remain unverified.


## 0.1.8 — 2026-11-23

- Fixed-duration `m=s,d=4000` shock commands are no longer cut short by Intiface zero/subthreshold jitter, normal deadline expiry, or competing beep/vibration virtual-device commands.
- Explicit disable/disconnect still requests `m=e`; all stop dispatches are now logged separately.
- Compact DG-LAB connection status appears at top of GUI; two-channel output remains future work.
- Added fixed-duration regression tests; 63 automated tests pass (hardware behavior not verified).

## 0.1.7 — 2026-11-23

- Remember multiple DG-LAB devices independently (including Opossum and Coyote simultaneously); migrate legacy single-device setting.
- Add read-only GATT connect, known-device reconnection, retry loop, and Windows paired-GATT cache fallback for Coyote 3.0.
- Initial Coyote 3.0 connection requests Windows bonding; Opossum and Coyote 2.0 do not require forced Windows pairing.
- New GUI controls: Remember & connect, Reconnect selected, Reconnect all, Forget selected and auto-reconnect all.
- No DG-LAB actuation or DG-LAB virtual Intiface devices; 60 local simulated tests, no Windows hardware test.


## 0.1.6 — 2026-11-23

- 4-second shock pulse default for new configurations; saved older durations respected.
- Beep/vibration GUI “gap” renamed to “cooldown,” with optional zero while retaining 800 ms hub throttle.
- Shock threshold-release grace for brief nonzero OSC jitter; zero still requests immediate stop.
- No shock retrigger while already active; cooldown begins when pulse ends.
- BLE scan extended to 15 seconds, searches both BLE device name and advertisement local name, provides nearby-device diagnostics without logging unrelated addresses.
- 48 automated tests; Linux GUI smoke test. DG-LAB is discovery-only, Windows hardware not tested.



## 0.1.5 — 2026-11-23

- Direct PiShock vibration diagnostic; longer configurable beep test.
- Duration and cooldown settings are displayed in seconds, with up to 4 seconds globally.
- Vibration input coalescing with transient-zero tolerance; added Intiface input audit and direct actuator logs.
- Beep and shock threshold/cooldown triggers do not require a fresh zero or additional ARM confirmation.
- Persistent exposure settings remain; finite pulses, intensity limits, rate limiting and best-effort disconnect stops remain.
- Read-only DG-LAB BLE scan for Opossum V1 and Coyote PowerBox V2 / V3. No BLE actuation or DG-LAB virtual devices yet.
- 43 automated simulation tests pass; Linux virtual-display GUI smoke test passes.

## 0.1.4 and earlier

See the v0.1.4 source archive for historical implementation notes.
