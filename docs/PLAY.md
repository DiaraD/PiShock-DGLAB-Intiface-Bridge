# Voice: speech, cue sounds, metronome and microphone

The bridge can:

- speak short lines, in a voice that sounds angry, warm or teasing as the tone asks;
- play four cue sounds (check-in, tick, count, stop), a metronome and countdowns;
- write out what you say (dictation) and report how loud it is around you.

The relay drives all of it over the API (`play.*` requests, `play.*` and `hear.*` events; see [API.md](API.md)).
Everything is **off** until you turn it on.

Audio never holds up the devices. It runs on its own thread. Anything that fails (no voice, no speaker, no
microphone) is logged and becomes silence, and the session goes on. `stop.all` and *Release all external* don't
touch audio. Nothing leaves this PC.

## 1. Install (one click)

Open the **Voice** page and press **Install voice**. Allow about 15 GB of free space while it runs; about 9 GB stays
afterwards. The steps:

1. Download uv, a small standalone Python installer, from GitHub (the checksum is checked).
2. Install a private Python 3.11.
3. Make two environments in `%LOCALAPPDATA%\PiShockIntifaceBridge\voice`:
   - **env**: Chatterbox, Whisper (faster-whisper) and PyTorch. With an NVIDIA card it gets the CUDA build;
     without one, the CPU build.
   - **kokoro-env**: Kokoro on a small CPU-only PyTorch. It only records voices.
4. Download the models.
5. Record the approved Kokoro blend (`bm_fable,bm_george`) as the voice **blend**.
6. Turn speech on.

After the install the bridge tells the libraries to stay offline. If a step fails, *Install voice* continues where
it stopped. *Repair* runs every step again. *Remove* deletes the folder and turns speech off, and keeps your tone
and voice settings.

Without the window: `python -m pishock_bridge.play install` (add `--repair` to run every step again).

Your own environment (e.g. `G:\AI\piper`) still works: set `python` in the play settings yourself.

**After switching speech on,** the voice model loads first; the Voice page says "loading the … voice model"
meanwhile. With Chatterbox this can take a few minutes the first time. A line asked for while it loads (Speak,
or the Master) is spoken once the model is ready. Under *Speak* the page says what happened to the line: waiting
for the model, playing on which device, played, or why it wasn't spoken; failures are also in the Activity log.

**Sound to** (Voice page) picks the device the voice plays on, e.g. a headset instead of the PC speakers. It
switches at once without reloading the model. The Activity log says which device is used. If the chosen device
can't be opened (unplugged), the Windows default device plays instead and the log says so; if no output opens
at all, the log warns that nothing will be heard.

Windows' list of sound devices is read once when the sound library starts, so a headset switched on later was
missing. **Refresh devices** (next to *Sound to*) reads both lists again, in a short-lived process of the voice
environment; and when the chosen device isn't found at playback, the bridge reads its own list again once
before falling back to the default.

## 2. The graphics card

On your 4090, with the language model using most of its memory:

- **Chatterbox** uses the graphics card only if at least `min_free_vram_gb` (4 GB) is free when it starts.
  Otherwise it runs on the processor. If the card fills up later (the language model grows), Chatterbox moves to
  the processor by itself and the log says so.
- **Whisper** runs on the processor by default (`whisper_device`).
- The Voice page shows where the voice runs and how much graphics memory it took.

On the processor, a new line takes a few seconds; on the card, about a second. Lines the bridge has made before
play at once (next section). The safety rules never wait on the voice.

## 3. The line bank

- Every line said once is kept, for that voice and tone. Next time it plays at once, even in a later session.
  Changing a tone's volume doesn't need new recordings; changing its emotion does.
- The relay can have lines made ahead of time with `play.prepare`, e.g. during a break: the lines it expects
  for the next game, in each tone it might use.
- Each line gets `takes` recordings (default 2). Chatterbox says a line a little differently each time, and now
  and then a take is off (rushed, drawn out, a long pause, noise at the end). Each take is scored when it is made
  and the **best take** is played (`take_choice: "vary"` alternates instead).
- **Bad take** on the Voice page (or `play.bank` with `action: "reject"`) deletes the take you just heard and
  records a new one.
- Live lines always go first. Background work waits, at most for the one line being made.
- At start the bridge prepares the numbers Zero to Ten (for countdowns) and a few common lines
  (`bank_on_start`).

`play.bank` lists what is ready; *Clear* on the Voice page empties it.

## 4. Voices

- Each voice is a short, clean recording (5–15 s) that Chatterbox copies.
- On the Voice page, add one *From a WAV file…*, or *From a Kokoro voice…* (any Kokoro voice or blend is recorded
  for you).
- *Use* picks the voice the relay starts with; the relay can switch with `play.voice`, or per line.
- With Kokoro as the engine, a voice is just a Kokoro voice name or blend.

## 5. Microphone

When it's on, everything you say is written out (`hear.text`) and passed to the relay. The relay hands it to the
Master, which decides whether to use it.

- **The spoken safeword** (default `red`) makes the relay stop everything locally, like B1, without the Master.
  `stop` isn't a spoken safeword, because dictation hears it in "don't stop". B1 stays the main stop: a microphone
  can be muffled, mishear or fail.
- **Speech never resumes, opens or escalates anything.** Resuming still needs your typed sentence (and B2 after a
  pause).
- **Mishearings.** Whisper sometimes writes text into silence or breathing ("Thank you for watching"). The worker
  drops such lines and anything it isn't confident about. A gag or a muffled voice will mostly not be understood.
- **Game words.** A lone *close*, *zero* or *hold* also comes as `hear.close` / `hear.zero` / `hear.hold`.
- **Loudness.** `hear.level` (dB, about 10 per second, only if asked for) is for games such as "stay quiet". It
  says `muted: true` while the bridge's own sound is in it.
- **PC speaker or headphones.** With the PC speaker, the microphone is muted while the bridge plays and for
  `unmute_delay_s` (0.5 s) after, so it doesn't hear itself. Metronome ticks mute it only for 0.1 s. With
  headphones it is never muted. Switch on the Voice page, or with `play.output` for one session.
- **Accuracy.** *Small* is fast on the processor; *Medium* and *Large* understand more and take longer per
  sentence.
- **Privacy.** Nothing is recorded. The relay's session log keeps the transcripts. Whatever model runs behind
  Open WebUI sees them; if that is a cloud model, your words leave this PC.

## 6. Metronome and countdown

- `play.metronome` ticks at 20–300 beats per minute, for a number of beats or seconds, optionally with an accent
  every *n* beats. It keeps its own time, so beats stay even, and ticks play under speech.
- `play.countdown` counts from up to 10 down to one, every 0.5–5 s. It uses the voice's prepared numbers when
  they're ready, and the *count* cue otherwise. It cuts off a line that is playing, like a cue.
- `zero: true` also says "Zero" at zero; `wait_s` (0–5) lets a line that is playing finish first. Lines asked for
  during a countdown are spoken after it: a counted number used to cut them off.

## Settings

The Voice page sets these. By hand: close the bridge and edit the `play` block in
`%APPDATA%\PiShockIntifaceBridge\settings.json`. If a value is wrong, audio stays off and the log says why; your
other settings are kept.

| Key | Default | |
|---|---|---|
| `enabled` | `false` | Audio on |
| `engine` | `kokoro` (the installer sets `chatterbox`) | `chatterbox`, `kokoro`, or `none` (cues, metronome and microphone only) |
| `python` / `kokoro_python` | `G:\AI\piper\Scripts\python.exe` / same | The speech environments |
| `hf_home`, `offline` | – / `false` | Where the models are; `true` = never download |
| `voices`, `default_voice` | – | `{"name": {"reference_wav": "...", "voice": "bm_george"}}` |
| `voice`, `reference_wav` | `bm_fable,bm_george`, – | The one voice used when `voices` is empty |
| `torch_device`, `min_free_vram_gb` | `auto`, `4` | Chatterbox on `cuda`, `cpu`, or `auto` (the card when enough is free) |
| `speaker` | system default | Output device: *Sound to* on the Voice page (`"name, host API"`, e.g. `"Headset Earphone (Index), MME"`), or a number; changes without a model reload |
| `output` | `speaker` | `speaker` or `headphones` |
| `mic_enabled`, `mic_device` | `false`, system default | Microphone: *Listen with* on the Voice page (`"name, host API"`, e.g. `"Headset Microphone (Index), MME"`), or a number; changing it restarts only the microphone |
| `whisper_model`, `whisper_device`, `language` | `small`, `cpu`, `en` | `language: ""` detects it |
| `unmute_delay_s` | `0.5` | |
| `takes`, `bank_on_start`, `cache_dir` | `2`, `true`, next to the install | |
| `tones` | below | Change only what you need, e.g. `"tones": {"scold": {"exaggeration": 1.1}}` |

### Tones

| Tone | `speed` | `volume` | `exaggeration` | `cfg_weight` |
|---|---|---|---|---|
| scold | 1.15 | 1.2 | 0.9 | 0.3 |
| praise | 0.9 | 0.5 | 0.4 | 0.5 |
| command | 1.0 | 1.0 | 0.6 | 0.45 |
| tease | 1.0 | 1.0 | 0.75 | 0.35 |
| neutral | 1.0 | 1.0 | 0.5 | 0.5 |

- **`exaggeration`** (Chatterbox) is how much emotion goes into a line: 0.5 is neutral, 0.8 and above is
  dramatic.
- **`cfg_weight`** (Chatterbox) is pacing. Lower it when exaggeration is high, so the voice doesn't rush.
- **`speed`** applies to Kokoro only.
- **`volume`** applies to both engines. Every line is levelled first, so 0.5 is clearly quieter and 1.2 clearly
  louder.
- The relay may also send `cold` or `flat` (both mean neutral) and `playful` (means tease).

## Audition

From the bridge folder, with the voice environment's Python:

```
%LOCALAPPDATA%\PiShockIntifaceBridge\voice\env\Scripts\python -m pishock_bridge.play check
%LOCALAPPDATA%\PiShockIntifaceBridge\voice\env\Scripts\python -m pishock_bridge.play audition
%LOCALAPPDATA%\PiShockIntifaceBridge\voice\env\Scripts\python -m pishock_bridge.play audition --mic
```

- `check` shows the graphics card and how much of its memory is free.
- `audition` speaks the ten test lines, two per tone, and plays the three cues. With `--mic` it then prints
  what it hears for 20 s.

It passes when it sounds like a person speaking to you, not a narrator reading. Then try the *Test* button for
each voice on the Voice page.
