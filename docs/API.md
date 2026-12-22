# External control: WebSocket API and OSC

Since 0.5.0 the bridge is a small hub. Intiface is one way in; other programs can use the **WebSocket API**, plain **HTTP** or **OSC**, and the built-in **scene player** can run a script of steps. All of them share the same outputs and rules.

## Rules that always apply

- **Nothing is reachable until you allow it.** Each output has an *Allow external control* switch on the **Control** page (off by default). *Expose* on the Dashboard is only for Intiface.
- **Highest level wins.** When several sources drive one output (Intiface, each API client, OSC, a scene), the output follows the highest level any of them currently holds.
- **Released when the source goes away.** An API client's levels and waveform choices are dropped when it disconnects, a scene's when it ends or is stopped. OSC and HTTP levels hold until changed, until *Hold* seconds pass without a new message (if set), or until that interface is turned off.
- **PiShock rules are unchanged:** max shock, durations, cooldowns, about 0.8 s between commands to one shocker, one shock command per trigger, and **never an automatic STOP**. A STOP is sent only when asked for: `pishock.stop`, `stop.all`, OSC `/bridge/stop`, or *Release all external*. A held vibration level keeps repeating only while its source is alive (an open API connection, OSC, or a playing scene).
- **Local only by default.** The API, HTTP and OSC listen on `127.0.0.1`. *Allow other computers on my network* opens them to your LAN. The API and HTTP need the token; OSC has no password.
- **Release all external** on the Control page stops the scene, drops every API/OSC/scene level at once, and sends a PiShock STOP to every shocker, which cuts a pulse that is already running.

## IDs

| Thing | ID | Example |
|---|---|---|
| PiShock output | `pishock:<hub>:<shocker>:<vibration\|beep\|shock>` | `pishock:12345:67890:vibration` |
| DG-LAB channel | `dglab:<bluetooth address>:<A\|B>` | `dglab:AA:BB:CC:DD:EE:FF:A` |
| Pawprint sensor | `pawprint:<bluetooth address>` | `pawprint:11:22:33:44:55:66` |
| Civet sensor | `civet:<bluetooth address>` | `civet:11:22:33:44:55:77` |

DG-LAB outputs are the two channels of an Opossum, Coyote 3.0 or Coyote 2.0.

*Copy IDs* on the Control page copies all of them.

Levels are **percent, 0–100**. Like Intiface they move in 5 % steps (0–20 internally).

## WebSocket API

Turn it on under **Control → WebSocket API**. Default address `ws://127.0.0.1:54830`. Every message is a JSON object. Requests can carry an `id`; the reply repeats it with `"ok": true` or `"ok": false, "error": "…"`.

### 1. Say hello (within 5 s)

```json
{"id": 1, "type": "hello", "token": "<token from the Control page>", "name": "My scene tool",
 "subscribe": ["pawprint.*", "scene.*"]}
```

The reply contains `version`, your `source` name (`api:<n>`), `outputs`, `sensors`, `pishock` and `scene`. Each output lists `id`, `name`, `kind`, `allowed`, `ready` and, for DG-LAB, `level` and `pattern`. A wrong token closes the connection (code 4003).

`subscribe` is optional; the default `["*"]` sends every event except the 10-per-second streams `dglab.output-frame`, `pawprint.raw` and `civet.pressure` (ask for those by name).

### 2. Requests

| `type` | Fields | Does |
|---|---|---|
| `devices.list` | – | Fresh snapshot (same as in the hello reply) |
| `output.set` | `output`, `level` (0–100) | Hold a level until changed, released, or you disconnect |
| `output.pulse` | `output`, `intensity` (0–100), `seconds` | PiShock: one command of that length (max 15 s), subject to all cooldowns; the reply says whether it was sent. DG-LAB: that level for that long (max 60 s), then back |
| `output.pattern` | `output`, `pattern` (name or `null`), `amplitude`? | DG-LAB: use another waveform while you are connected (not saved). `null` goes back to the saved one. Names as in the app, e.g. `"Pulse"`, `"Sine"` or official ones like `"dg:TIDE"` |
| `output.release` | `output`? | Drop your level on one output, or on all |
| `pishock.stop` | `output`? | PiShock STOP (`m=e`) to that output's shocker, or to every shocker. Needs no *Allow external control*; cuts a running pulse. The reply has `stopped` {shocker: sent} |
| `stop.all` | – | Same as *Release all external*: every API/OSC/scene level, the scene, and a PiShock STOP to every shocker |
| `session.status` | – | The running session: `state` (`NONE`, `SETUP`, `RUNNING`, `PAUSED`, `STOPPED`, `ENDED`), `phase`, `game`, `levels` by name, `next_checkin_s`, `results`, `chat_url`, … |
| `session.stop` | – | Stop the session at once (always allowed). Sessions are started on the Session page |
| `play.speak` | `text`, `tone`?, `voice`? | Speak a short line (at most 400 characters). `tone`: `scold`, `praise`, `command`, `tease`, `neutral` (also `cold`/`flat` → neutral, `playful` → tease). Lines play in order; a line made before plays at once, a new one takes a moment to make. The reply has `queued` and the line's `speech` id; progress comes as `play.speaking` / `play.spoken`. With audio off: `queued: false` |
| `play.prepare` | `lines` [{`text`, `tone`}], `voice`?, `takes`? (1–5) | Make lines ahead of time, in the background (e.g. during a break). Live lines go first. The reply has `queued` and `ready`; each finished line comes as `play.prepared` |
| `play.bank` | `action`? (`list`, `clear` or `reject`), `voice`?, `speech`? | `list`: lines ready to play at once: `lines` [{`text`, `tone`, `voice`, `takes`, `seconds`, `best_score`}], `pending`, `bytes`. `reject`: delete the take a line was played with (`speech` id, default the last line) and record a new one |
| `play.stop` | – | Silence now: cut the line playing, drop queued lines, stop the metronome and countdown. `stop.all` does this too. Speech still works afterwards |
| `play.voice` | `name`? | Without a name: `voices` and `current`. With one: switch to that voice |
| `play.sound` | `name` | Cue sound: `checkin` (two-tone beep), `tick` (click), `count` (low pip), `stop` (falling two-tone cut). Plays at once and cuts off a line being spoken; the next line waits until it is over |
| `play.metronome` | `action`? (`start`, `stop`, `state`), `bpm` (20–300), `beats`? or `seconds`?, `accent_every`? | Even ticks kept by the bridge; they play under speech. Without `beats`/`seconds`: up to an hour or until stopped |
| `play.countdown` | `action`? (`start`, `stop`), `start` (1–10), `interval_s`? (0.5–5), `voice`? (default true), `zero`? (also say "Zero", default false), `wait_s`? (0–5) | Count down to one in the voice (prepared numbers) or with the count cue; events `play.countdown` |
| `play.mic` | `action`: `enable`, `disable` or `state` | Microphone on or off for this run; the reply has `enabled`, `running`, `muted`, `output` |
| `play.output` | `mode`: `speaker` or `headphones` | For this run. Speaker: the microphone is muted while the bridge plays. Headphones: never |
| `play.status` | – | `tts`, `detail`, `engine`, `device` (`cuda`/`cpu`), `vram_gb`, `voice`, `voices`, `output`, `mic`, `muted`, `metronome`, `bank_lines`, `pending` |
| `patterns.list` | – | Waveform names for `output.pattern`: `basic`, and the official `coyote` / `opossum` ones |
| `sensor.light` | `sensor`, `color`, `blink`?, `speed`? | Pawprint shoulder light: `off yellow red purple blue cyan green white`; with `blink`, flashes between `color` and `blink` (`speed`: `slow`, `fast`) |
| `sensor.zero` | `sensor` | Civet: take the current pressure as zero |
| `sensor.calibrate` | `sensor`, `action`? | Civet: start the guided calibration (`"action": "cancel"` stops it). Prompts arrive as `civet.calibrate` events |
| `sensor.test` | `sensor`, `test` (`prompted` or `leak`), `minutes`, `action`? | Civet: start a prolonged test (5–180 min, needs a calibration) or an idle leak test (2 min – 24 h). `"action": "stop"` finishes early with the results so far; `"cancel"` discards |
| `sensor.settings` | `sensor`, `sensitivity` (`low`/`medium`/`high`), `adaptive` | Civet: detection settings (e.g. a prolonged test's recommendation) |
| `scene.play` | `scene` (object) **or** `name` | Play a scene (see [SCENES.md](SCENES.md)); `"stop_on_disconnect": false` keeps it running after you leave |
| `scene.stop` / `scene.status` / `scene.list` | – | |
| `scene.signal` | `name` | Wakes a `wait_for` step waiting for that signal |
| `subscribe` | `topics` | Replace your event filter (`"*"`, `"pawprint.*"`, exact topics) |
| `emit` | `name`, `data`? | Broadcast `client.event` to all clients (e.g. one tool telling another) |
| `ping` | – | |

### 3. Events

```json
{"type": "event", "topic": "pawprint.button", "data": {"sensor": "pawprint:11:22:33:44:55:66", "pressed": true}}
```

| Topic | Data |
|---|---|
| `pawprint.button` | `sensor`, `pressed` (`reason: "disconnected"` when released by a lost link) |
| `pawprint.gesture` | `sensor`, `gesture`: `single`, `double` or `long` (a single is reported once the 0.4 s double-press window has passed; the long-press time is set on the Dashboard) |
| `pawprint.tilt` | `sensor`, `tilted` (true/false), `amount` (angle units from the upright position), `percent` (0–100). Needs *Motion & angles* mode |
| `pawprint.motion` | `sensor`, `moving`, `acceleration` (0–255) |
| `pawprint.status` | `sensor`, `battery` (%), sent when it changes |
| `pawprint.heartbeat` *(only if asked)* | `sensor`, `source` (`ping` or `raw`): about once a second while the button answers; paused while it is held |
| `pawprint.link` | `sensor`, `silent`: `true` after 3.5 s without any answer while not held, `false` when it answers again |
| `pawprint.raw` *(only if asked)* | `sensor`, `pressed`, `acceleration`, `angle` [x, y, z], `voltage`, `sequence` — every 100 ms, only when the Pawprint is set to *Motion & angles* |
| `civet.squeeze` / `civet.relax` | `sensor`, `kpa`, `level` (% of the calibrated clench); relax also `seconds`, `peak_level`, `reason` (`released`, `baseline shift`, `disconnected`). Uncalibrated: the fixed *Squeeze at* level |
| `civet.pressure` *(only if asked)* | `sensor`, `kpa`, `level`, `baseline`, `squeezing`, every 100 ms |
| `civet.status` | `sensor`, and `battery` (%), or `recalibrate` + `reason`, or `baseline_shift` (kPa) |
| `civet.calibrate` / `civet.test` / `civet.leak` | `sensor`, `phase`, `prompt`, `seconds_left`, `progress`, …; finally `phase: done` with the result (`calibration`; `rows` + `recommended` + `recording`; `leak` + `recording`) or `phase: failed` with `error` |
| `session.state` *(only if asked)* | the `session.status` snapshot, twice a second while a session exists |
| `play.stopped` | `dropped` — lines dropped by `play.stop` |
| `play.speaking` | `id`, `text`, `tone`, `voice`, `cached` (it was ready) — a line starts playing |
| `play.spoken` | `id`, `interrupted` (cut off by a cue), and `error` if it could not be spoken |
| `play.prepared` | `text`, `tone`, `voice`, `takes`, `pending` (lines still to make) |
| `play.state` | `tts`, `mic`, `detail` — speech or the microphone became ready or unavailable |
| `play.voice` / `play.output` | `voice` / `output` — after a switch |
| `play.metronome` | `running`, `bpm`, and `beats` (start) or `played` (end) |
| `play.countdown` | `n`, `spoken` for each number; finally `done: true` (or `done: false, stopped: true`) |
| `hear.text` | `text`, `seconds`, `confidence` (0–1) — a sentence the participant said (microphone on). Nothing while the bridge plays through the PC speaker, or for 0.5 s after |
| `hear.close` / `hear.zero` / `hear.hold` | `word` — the participant said exactly that word |
| `hear.level` *(only if asked)* | `db` (about −90 silent to 0 loudest), `muted` — about 10 per second while the microphone is on |
| `scene.state` | `playing`, `name`, `reason` |
| `scene.step` | `name`, `step`, `do`, `label` |
| `scene.event` | `name`, `scene`, `data` — from an `emit` step |
| `scene.error` | `name`, `step`, `error` |
| `dglab.device-status` | `device`, `state` |
| `dglab.output-frame` *(only if asked)* | `device`, `channels` {A/B: {level}} |
| `pishock.state`, `pishock.command`, `pishock.log`, … | as shown in the app |
| `client.event` | `from`, `name`, `data` |
| `hub.log` | `text`, `source`, `level` |

### Python example

[`examples/api_client.py`](../examples/api_client.py) connects, lists outputs, ramps a DG-LAB channel and prints Pawprint presses:

```
python examples/api_client.py --token <token> --output dglab:AA:BB:CC:DD:EE:FF:A
```

## HTTP

For tools that can only make web requests (Streamer.bot, Home Assistant, Node-RED, curl). Turn it on under **Control → HTTP** (default `http://127.0.0.1:54831`). It uses the same token, sent as `Authorization: Bearer <token>`, and answers JSON with the same fields as the WebSocket replies.

| Request | Does |
|---|---|
| `GET /v1/status` | Snapshot: outputs, sensors, PiShock, scene |
| `POST /v1/<type>` with the fields as JSON | Any request type from the table above, e.g. `POST /v1/output.pulse` `{"output": "…", "intensity": 30, "seconds": 1}` |
| `POST /v1/request` with `{"type": …, …}` | The same, with the type in the body |

Errors come back as HTTP 400 with `{"ok": false, "error": "…"}` (401 for a wrong token). There are no events over HTTP; use the WebSocket API for those. HTTP has no connection that ends, so its levels follow the OSC/HTTP *Hold* time: they hold until changed or released, or until *Hold* seconds pass without a new request. A PiShock vibration set over HTTP repeats only during that hold time (one command if it is 0). *Copy curl example* on the Control page gives ready-to-run commands.

## OSC

Turn it on under **Control → OSC**. The bridge listens on UDP **9420** and sends events to `127.0.0.1:9421` (set *Send port* to 0 to send nothing).

### In

Values: a **float is 0–1**, an **int is 0–100**, `True`/`False` is 100/0 %. Bluetooth addresses may be written without colons (`AABBCCDDEEFF`) or with dashes.

| Address | Arguments |
|---|---|
| `/bridge/pishock/<hub>/<shocker>/<mode>` | level |
| `/bridge/dglab/<address>/<A\|B>` | level |
| `/bridge/pulse/pishock/<hub>/<shocker>/<mode>` | intensity, seconds |
| `/bridge/pulse/dglab/<address>/<A\|B>` | intensity, seconds |
| `/bridge/pattern/dglab/<address>/<A\|B>` | waveform name (empty = saved one) |
| `/bridge/release` | – (drops all OSC levels) |
| `/bridge/stop` | – (or `True`): same as *Release all external*, including the PiShock STOP |
| `/bridge/scene/play` | scene file name |
| `/bridge/scene/stop` | – (or `True`; `False`/0 is ignored, for buttons) |
| `/bridge/scene/signal` | signal name |
| `/bridge/sensor/light/<address>` | colour, blink colour? (Pawprint) |
| `/bridge/sensor/zero/<address>` | – (Civet: current pressure becomes zero) |
| `/bridge/sensor/calibrate/<address>` | – (Civet: start the guided calibration) |
| `/avatar/parameters/<Name>` | level — only for names mapped on the Control page (`Name = output id`) |

The VRChat mapping lets avatar parameters drive outputs directly: map e.g. `TailTouch = dglab:AA:BB:CC:DD:EE:FF:A`, and point VRChat's OSC output at the bridge's listen port (VRChat sends to 9000 by default, so either set the bridge's *Listen port* to 9000 or use an OSC router).

### Out

| Address | Value |
|---|---|
| `/bridge/pawprint/<address>/button` | `True`/`False` |
| `/bridge/pawprint/<address>/moving` | `True`/`False` |
| `/bridge/pawprint/<address>/battery` | int % |
| `/bridge/pawprint/<address>/acceleration` | float 0–255, every 100 ms |
| `/bridge/pawprint/<address>/gesture` | `single`, `double` or `long` |
| `/bridge/pawprint/<address>/tilted` | `True`/`False` |
| `/bridge/civet/<address>/pressure` | float kPa, every 100 ms |
| `/bridge/civet/<address>/level` | float 0–1: share of your calibrated clench, every 100 ms |
| `/bridge/civet/<address>/prompt` | string: the current calibration/test prompt (e.g. for a VR overlay) |
| `/bridge/civet/<address>/squeeze` | `True`/`False` |
| `/bridge/civet/<address>/battery` | int % |
| `/bridge/scene/playing` | `True`/`False` |
| `/bridge/scene/step` | int |
| `/bridge/scene/event` | name from an `emit` step |

## Headless mode

`python main.py --headless` runs the hub without a window, using the settings from the app (pair devices and set permissions in the app first). Options: `--pishock` connects PiShock with the saved key (also done when *Connect at launch* is on in settings), `--play <scene>` plays a scene, `--quiet` shows only warnings and errors. Stop with Ctrl+C.
