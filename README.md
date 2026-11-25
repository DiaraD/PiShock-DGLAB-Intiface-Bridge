# PiShock – Intiface Bridge v0.2.4

**Windows 10/11 GUI bridge** for PiShock via its cloud WebSocket API and **DG-LAB via Bluetooth Low Energy**, exposing independent virtual devices to Intiface Central.

This release improves the DG-LAB waveform editor with preset editing, point interpolation, and responsive two-column channel cards, while retaining MP3/WAV audio-envelope import and the redesigned GUI with **Overview / Config tabs, drag-to-adjust values, instant pattern previews, an interactive point editor, and auto-application of DG-LAB profiles**. The working PiShock command controller, 4-second shock duration field (`d=4000`), saved exposure preferences, and 0-second-allowed cooldown are **unchanged**. It does not add PiShock automatic stop responses or another arming workflow.

## DG-LAB channel dashboard (updated in v0.2.4)

| Physical controller | BLE output | Channel A in Intiface | Channel B in Intiface |
|---|---|---|---|
| Opossum Vibration Controller (V1) | **Implemented** B3 intensity + repeated B0 vibration packets | Lovense Ambi (virtual) | Lovense Ambi (virtual) |
| Coyote E-Stim PowerBox **3.0** | **Implemented** B0 waveform + channel strength | Lovense Domi (virtual) | Lovense Domi (virtual) |
| Coyote E-Stim PowerBox **2.0** | **Not yet implemented** (Bluetooth discovery and connection only) | Not exposed | Not exposed |

The virtual Lovense product names are **compatibility aliases only**. In Intiface each is a selectable device with a stable, per-channel address. The bridge never pretends these products physically exist.

**Important verification limitation:** DG-LAB Bluetooth output is implemented and tested against protocol examples and simulated connections. It has **not been tested against real DG-LAB hardware, Windows pairing, or a real Intiface Central installation** in this environment. The Windows `.exe` must be built on Windows; the ZIP contains source code, not a prebuilt binary.

## Requirements

- Windows 10/11 and a Bluetooth Low Energy adapter (for DG-LAB).
- Intiface Central with its **Device WebSocket Server** enabled, ordinarily on `54817`.
- In **Manage Websocket Devices** add protocol `lovense` with **Device Address `LVSDevice`**. Do **not** put `localhost` in that device-identifier field.
- For PiShock, your account username, API key, numeric User ID, and correct `clientId:shockerId`. These are **not** necessary for DG-LAB-only use.
- When building: Python 3.11–3.13 on the build PC. The compiled `.exe` requires no Python installation on the destination PC.

## Build on Windows

Extract the ZIP, then run `build_windows.bat`. The script creates a virtual environment, installs dependencies, runs tests, then produces:

`dist\PiShock-Intiface-Bridge.exe`

Run the `.exe`, enable the Intiface Central engine, and allow local `ws://127.0.0.1:54817` access. Windows Bluetooth permissions and an initial Bluetooth bond may be required for newer Coyote 3.0 firmware. Close other applications that hold the same DG-LAB BLE connection.

## Import audio patterns (new in v0.2.3)

You can now import a **mono or stereo MP3, WAV, FLAC, or OGG** audio file into an **individual Opossum or Coyote 3.0 channel**:

1. On Overview, choose the physical DG-LAB device and channel 1 or 2.
2. Click **Import MP3/WAV** in that channel's waveform card, then select your file.
3. The channel switches to **Audio Clip** and shows the *entire clip's amplitude envelope*, its name, and length. This profile auto-saves and can be exported as JSON. The original MP3 is not retained in settings; the 25ms envelope is saved so the source file need not remain available.
4. As with built-in patterns, a nonzero Intiface channel level drives the envelope at that level. The clip **loops from the beginning** while that level remains positive. Setting the level to zero outputs zero. Different physical devices and channels may use different audio clips.
5. **Amplitude %** scales the imported envelope; the **Cycle (s)** field affects built-in patterns, **not the length of an imported audio clip**. The carrier setting on Coyote 3.0 remains independent.

**Import is an approximation of an audio-to-intensity effect, not audio playback.** A decoded audio file is processed into a peak-normalized *RMS loudness envelope* in 25ms windows, then translated into the existing DG-LAB BLE amplitude slots. Audio pitch, stereo spatial effects, and frequencies (for the provided Tease01.mp3, ~440 Hz) are NOT encoded as Coyote/Opossum waveform frequency. Stereo RMS is combined into a single mono envelope; independent stereo tracks are not yet supported. There is no playback audio output from the PC.

The supplied reference `Tease01.mp3` is 20s mono. A converted example profile is included under `examples/Tease01-envelope.json`; it is derived data, not a copy of the audio. **Import JSON** can load this example without needing an MP3 decoder. Audio clips are limited to 10 minutes to keep configuration sizes manageable.

For MP3/WAV support, the Windows build includes the `soundfile`/`numpy` dependencies and bundles the libsndfile decoder with PyInstaller. No separate FFmpeg installation should be needed. This new path has local tests but no real DG-LAB hardware verification.

## DG-LAB device dashboard and channel output

The application now has two tabs:

- **Overview**: concise connection status, Connect/Disconnect buttons, DG-LAB device cards with two channel waveform editors per unit, a recent-BLE-TX indicator and log.
- **Config**: PiShock credentials and IDs, Intiface socket settings, physical device selection, output limits, diagnostics, and DG-LAB scan/pair/reconnect controls. Both tabs scroll independently.

A compact connection and TX-level summary remains at the top of the Overview.

For each supported controller, the dashboard includes:

- **Device label and live Bluetooth connection status**.
- **Channel 1 (A) and Channel 2 (B)** independently, with separate **Expose to Intiface** checkboxes; these settings persist after restart. On wide windows, both channel editors are displayed **side by side**; on narrow windows they stack automatically.
- A **waveform graph** for each channel. It plots the *25 ms amplitude-envelope values*, not physical electrical measurements.
- **Pattern**, **Amplitude % (0–100)**, **Cycle length (0.2–10 s)**, and **Custom steps** editable independently per channel and per physical controller. The waveform **redraws immediately** while editing; after 300 ms without further edits, the valid profile **auto-saves and is passed to the active BLE writer** (no Apply button).
- For Coyote 3.0 only: individual **Carrier (10–240)** and **100% strength (0–200)** settings per channel. The carrier code is independent of the amplitude-envelope graph.
- **BLE TX status** (example: `BLE TX: 80% input • samples 20–80% • packet #6`) updates every five successful 100 ms BLE writes and reports when data becomes stale. This confirms only that the OS-level write returned successfully, not that physical output was delivered.
- The stable **Intiface virtual addresses** for channel 1 and 2. Both channels share the requested model identity per controller, but remain distinct because their virtual addresses differ.

### Interactive editing and numeric dragging

- Drag the **↕ grip** immediately left of Amplitude, Cycle, Carrier or Strength **up** to increase the value and **down** to decrease it, bounded by that field's valid range. The value remains editable by typing; the drag grip is separate so normal text selection still works.
- You can **drag the orange points directly on Sine and other built-in presets**, not just Custom. As soon as you edit a preset, the editor copies the shape into 16 editable points and changes that channel to **Custom**; this preserves your modifications rather than silently changing the factory preset.
- Set **Between points** to **Step** (held levels), **Linear** (straight slopes), or **Sine** (rounded, sinusoidal ease between points). The selection is stored per device and per channel and affects the *actual DG-LAB 25 ms BLE envelope samples*, not just the preview. Legacy Custom profiles remain Step until you choose another interpolation.
- Drag orange points vertically to change amplitudes, double-click to insert a new point, or right-click to remove one (2–32 points). The graph is a repeating intensity envelope, not a live voltage trace. Custom points are evenly spaced in time. A full imported **Audio Clip** is not converted to 16 control points, because doing so would discard most of its timing details.
- Choose **Edit steps as text…** only if you prefer the advanced comma-separated representation. Click it again to hide the field.
- **Import MP3/WAV** converts an audio recording into a 25ms intensity-envelope clip, and **Import JSON / Export JSON** loads or saves the bridge's own `pishock-dglab-envelope-v1` profile format for one channel. Only native JSON files are accepted by the JSON importer, and invalid/imported values are validated before they reach the driver. See `examples/`.
- The pattern preview updates immediately; valid profiles apply on a ~300 ms edit debounce to avoid disk writes on every mouse-motion event. The BLE writer itself retains its documented 100 ms frame cadence.

### Built-in patterns

| Name | Amplitude envelope | Purpose |
|---|---|---|
| Steady | Constant configured amplitude | Constant requested intensity |
| Pulse | High for half the cycle, zero for half | On/off intervals |
| Sine | Smooth intensity rise and fall | Rounded rhythm |
| Ramp | Grows from zero to the configured amplitude, then restarts | Rising sweep |
| Triangle | Linear up/down envelope | Symmetric rise/fall |
| Breathing | Smoothed rise and fall with longer rests | Slower swell |
| Heartbeat | Two separated peaks then a long gap | Double accent |
| Stutter | Short fast on/off impulses early in a cycle | Choppy rhythm |
| Steps | Four ascending levels per cycle | Staircase |
| Custom | Repeats **2–32 editable points** from 0–100, with Step / Linear / Sine interpolation | User-drawn envelope |

Every pattern is evaluated at the exact four 25 ms slots used in each BLE packet. The graph shows **one full repeat cycle**. A vertical playhead shows progress when recent BLE-frame reports arrive. Pattern amplitude is the *maximum requested pulse-sample intensity*, not a measured hardware output reading.

**Intiface mapping:** Lovense-compatible levels 0–20 correspond to 0–100% input. Both hardware channels are mapped independently:

- **Opossum:** B3 sets the channel's 0–200 intensity when Intiface input changes. B0 transmits the four 25 ms vibration envelope samples per channel at the required 100 ms cadence; those samples are scaled by the Intiface level. Each channel has its own pattern and amplitude settings.
- **Coyote 3.0:** B0 sets a per-channel full-scale strength target from 0–200 native units when the Intiface input changes; the B0 waveform slots contain independent carrier-frequency bytes and envelope amplitude samples for A and B. A level of zero selects zero envelope samples. The dashboard graph does *not* depict the instantaneous electrical waveform.

### First-use steps

1. Enable the Intiface **Device WebSocket Server** and add `lovense` with **Device Address `LVSDevice`** in *Manage Websocket Devices*.
2. Pair each Opossum / Coyote 3.0 in the **DG-LAB | Bluetooth Pairing & Connections** section using **Scan DG-LAB** then **Remember & connect**. Existing remembered devices carry forward from v0.2.0; no new pairing is required solely to upgrade.
3. In the dashboard, enable **Channel 1 / Channel 2** separately for each controller. Both channels can have different patterns and separate strengths, and you can expose one without the other.
4. In Intiface, start the engine, scan devices, and match the virtual address shown below each device card. Each channel should appear as a separate Lovense-compatible device and can be renamed there.
5. Change a pattern or drag a waveform point. The graph redraws immediately and the valid profile automatically saves and updates the BLE writer shortly afterward, with no Apply button.
6. Watch the **BLE TX** status with Intiface output adjusted. If it says `No recent BLE writes`, check the DG-LAB connection logs. If it says `Not exposed`, enable the channel first.

**Hardware status:** Protocol encoding, packet scheduling, status updates, and GUI behavior are tested with simulations. No physical Opossum or Coyote has been tested from this development environment; different firmware may behave differently. Use off-body validation before any electrical-output testing. Intiface level changes are not proof of peripheral execution.

**Coyote 2.0 is not implemented for output.** It uses a different GATT characteristic set (0x1504 / 0x1505 / 0x1506); connection and discovery only.


## Community patterns, audio, and XToys compatibility

The linked [Reddit thread](https://www.reddit.com/r/estim/comments/18iv4zw/estim_patterns_for_coyote_using_xtoys/) mentions community pattern/audio files. **v0.2.3 can import ordinary MP3/WAV/FLAC/OGG recordings as normalized intensity envelopes**, including the supplied `Tease01.mp3`. It does not import XToys timelines, proprietary control-script formats, or recreate the full analog audio signal on DG-LAB hardware. The user-provided Google Drive folder is not needed to use the uploaded sample. Native JSON import/export remains available for converted profiles.

## Windows Bluetooth reconnect

The bridge first attempts a Bleak connection using the remembered address. For a bonded device no longer advertising, it can then attempt a **WinRT paired-device connection** to the documented 0x180C GATT service; the fallback now implements characteristic writes and notifications as well as connection. This Windows-specific path is **not hardware-tested** and may still fail depending on bonding, firmware, Windows' Bluetooth cache, or another app already connected to the device. An initial Windows pairing is not the same as pairing on the phone.

## Behavior on disconnect and errors

- PiShock behavior remains as in v0.1.9: **no newly introduced automatic `m=e`** on mode changes, slider release, disconnect, or command exceptions. Accepted shock requests retain their original `d` duration in milliseconds.
- DG-LAB output is a real-time 100-ms BLE stream, because that is how the documented protocols operate. A Bluetooth connection failure necessarily interrupts that stream. A newly created BLE output driver starts with channel levels at zero; it does not replay the old OSC values without new input.
- Explicit Intiface zero input maps to channel level zero in subsequent DG-LAB frames. Exposing/unexposing channels changes whether virtual devices are present.
- Errors are logged and do not cause additional PiShock commands or unrequested DG-LAB stimulation patterns. A DG-LAB writer error is reported rather than blindly retrying failed output writes on the same connection; reconnect explicitly if necessary.
- A cloud broker acknowledgement or successful BLE write does **not** prove that physical stimulation occurred or finished. Do not treat loss of computer connectivity as confirmation that hardware output has stopped. Verify behavior off-body before use.

## Logging and troubleshooting

Log file: `%APPDATA%\PiShockIntifaceBridge\bridge.log` (use **Open log folder**).

- **BLE connects but no Intiface device:** check channel exposure, `LVSDevice`, local WS port, and engine running.
- **Virtual device moves, no output:** check that DG-LAB GATT is connected and writable; for Coyote 3.0 verify it has the intended configured strength and waveform parameters, and that the device's own intensity soft limits are not zero.
- **GATT enumeration or write error on paired-cache fallback:** try **Reconnect selected**; record the error text without any secret information. This branch needs Windows-hardware testing.
- **Coyote 2.0:** channel exposure is intentionally unavailable until a separate V2 driver is implemented.
- **Other BLE app already connected:** close that app before using the bridge.
- **PiShock logging and setup:** the v0.1.9 features are retained. Manual hub/shocker IDs must be numeric and correct. Logged `broker ACK only` is not hardware delivery confirmation.

## Validation and protocol sources

- Automated Python suite: **93 tests passed**, covering waveform patterns, independent A/B packet profiles, multiple controllers, GUI persistence, mock BLE writes, Intiface simulation and the original PiShock regression suite.
- Linux GUI smoke tests passed at a small desktop size and with two simulated remembered DG-LAB devices.
- No real DG-LAB output, real Intiface hardware registration, Windows WinRT fallback, or Windows PyInstaller build was possible here.

Authoritative protocol sources:

- [DG-LAB Opossum Bluetooth protocol](https://github.com/dungeonlab-open/dglab-bluetooth-protocol/blob/main/opossum-vibrate-controller/README.md)
- [DG-LAB Coyote 3.0 Bluetooth protocol](https://github.com/dungeonlab-open/dglab-bluetooth-protocol/blob/main/coyote/v3/README.md)
- [DG-LAB Coyote 2.0 Bluetooth protocol](https://github.com/dungeonlab-open/dglab-bluetooth-protocol/blob/main/coyote/v2/README.md)
- [Buttplug Lovense protocol](https://buttplug.io/stpihkal/protocols/lovense/)

### Source map

- `pishock_bridge/dglab_output.py`: exact packet builders, per-channel amplitude streams and 100ms writer.
- `pishock_bridge/dglab_patterns.py`: reusable per-channel pattern definitions, 25ms sampling and graph previews.
- `pishock_bridge/dglab_virtual.py`: two Intiface WebSocket virtual devices per DG-LAB unit.
- `pishock_bridge/dglab_connection.py`: Bluetooth pairing, reconnection, writer/session lifecycle and WinRT fallback.
- `pishock_bridge/dglab_ble.py`: BLE scanning and device identification.
- `pishock_bridge/gui.py`: device selection, channel toggles, waveform settings and logs.
- `pishock_bridge/controller.py`, `pishock.py`: unchanged PiShock output controller from v0.1.9.
- `tests/test_dglab_output.py` and `tests/test_dglab_patterns.py`: packet, preview, persistence and integration tests.
