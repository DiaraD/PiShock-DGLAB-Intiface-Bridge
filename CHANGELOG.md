# Changelog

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
