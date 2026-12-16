# Speech, cue sounds and microphone

The bridge can speak short lines, play three cue sounds, and (optionally) hear
three words. The relay drives it over the API (`play.speak`, `play.sound`,
`play.mic`; see [API.md](API.md)). Everything is **off** until you turn it on.

Audio never holds up the devices. It runs on its own thread. Anything that
fails (no voice, no speaker, no microphone) is logged and becomes silence;
the session goes on. `stop.all` and *Release all external* don't touch audio.
Nothing leaves this PC.

## 1. The speech environment

The voices run in a separate Python environment, so the bridge itself stays
small. The default is the Kokoro venv you already have at `G:\AI\piper`:

```
G:\AI\piper\Scripts\python -m pip install kokoro soundfile sounddevice
```

For the microphone words, also install:

```
G:\AI\piper\Scripts\python -m pip install faster-whisper
```

The `whisper` package (openai-whisper) works too.

### Optional: a voice that sounds angry or happy

Kokoro reads every line in the same neutral mood: its tones only change speed
and volume. **Chatterbox** (MIT licence, runs locally) has an emotion dial, so a
scold sounds angry and praise sounds warm. Give it its own environment, because
it pins its own PyTorch version:

```
py -3.11 -m venv G:\AI\chatterbox
G:\AI\chatterbox\Scripts\python -m pip install chatterbox-tts sounddevice
```

On an NVIDIA card, install the CUDA build of PyTorch that matches the version
chatterbox-tts asks for, from pytorch.org. On a CPU it works, but each line
takes several seconds.

To keep the approved voice, record the Kokoro blend once and let Chatterbox
copy it:

```
G:\AI\piper\Scripts\python -m pishock_bridge.play make-reference --out G:\AI\voice\blend.wav
```

Without a reference, Chatterbox uses its own built-in voice.

## 2. Settings

Close the bridge, open `%APPDATA%\PiShockIntifaceBridge\settings.json`, and add
a `play` block. The bridge rewrites this file when it saves, so make the
change while it is closed. Kokoro only:

```json
"play": {
  "enabled": true,
  "voice": "bm_fable,bm_george"
}
```

Chatterbox, with the blend as its voice:

```json
"play": {
  "enabled": true,
  "engine": "chatterbox",
  "python": "G:\\AI\\chatterbox\\Scripts\\python.exe",
  "reference_wav": "G:\\AI\\voice\\blend.wav"
}
```

| Key | Default | |
|---|---|---|
| `enabled` | `false` | Audio on |
| `python` | `G:\AI\piper\Scripts\python.exe` | The speech environment's Python |
| `engine` | `kokoro` | `kokoro`, `chatterbox`, or `none` (cue sounds only) |
| `voice` | `bm_fable,bm_george` | Kokoro voice or blend (comma = average) |
| `reference_wav` | – | Chatterbox: the voice to copy (5–15 s of clean speech) |
| `torch_device` | `auto` | `auto`, `cuda` or `cpu` |
| `speaker` | system default | Output device name or number. Needs `sounddevice`, which the bridge's own build includes |
| `mic_enabled` | `false` | Listen for close / zero / hold from the start |
| `mic_device` | system default | Input device name or number |
| `whisper_model` | `small` | |
| `unmute_delay_s` | `0.5` | The microphone stays muted this long after anything plays |
| `tones` | see below | Change only what you need, e.g. `"tones": {"scold": {"exaggeration": 1.1}}` |

If a value is wrong, audio stays off and the log says why. Your other settings
are kept.

### Tones

| Tone | `speed` | `volume` | `exaggeration` | `cfg_weight` |
|---|---|---|---|---|
| scold | 1.15 | 1.2 | 0.9 | 0.3 |
| praise | 0.9 | 0.5 | 0.4 | 0.5 |
| command | 1.0 | 1.0 | 0.6 | 0.45 |
| tease | 1.0 | 1.0 | 0.75 | 0.35 |
| neutral | 1.0 | 1.0 | 0.5 | 0.5 |

* `speed` applies to Kokoro.
* `volume` applies to both engines. Every line is first levelled to the same
  loudness, so 0.5 is clearly quieter and 1.2 is clearly louder.
* `exaggeration` and `cfg_weight` apply to Chatterbox:
  * `exaggeration` is how much emotion: 0.5 is neutral; 0.8 and above is
    dramatic.
  * `cfg_weight` is pacing. Lower it when exaggeration is high, so the
    voice doesn't rush.

The relay also sends `cold` and `flat` (both mean neutral) and `playful`
(means tease).

## 3. Audition

Run this from the bridge folder, with any Python that has numpy and soundfile;
the speech environment's own Python works:

```
G:\AI\piper\Scripts\python -m pishock_bridge.play check
G:\AI\piper\Scripts\python -m pishock_bridge.play audition
G:\AI\piper\Scripts\python -m pishock_bridge.play audition --engine chatterbox --python G:\AI\chatterbox\Scripts\python.exe --reference G:\AI\voice\blend.wav
G:\AI\piper\Scripts\python -m pishock_bridge.play audition --mic
```

* `check` lists what the speech environment has.
* `audition` speaks the ten test lines (two per tone) and plays the three cues.
  With `--mic` it then listens for 20 s and prints each word it hears.
* Options override the settings for that run only.
* The first run downloads the voice model.

It passes when it sounds like a person speaking to you, not a narrator reading.
If the voice is wrong, change `voice` (or `reference_wav`) and run it again.

## Behaviour

* Lines are spoken in the order they arrive. The next line is prepared while
  the current one plays.
* A cue plays at once. If a line is playing, the cue cuts it off: that line
  gets `play.spoken` with `interrupted: true`, and the remaining lines follow.
* The microphone reports only a lone *close*, *zero* or *hold* (`hear.close`
  and so on). Anything else is dropped without a log line. While anything
  plays, and for `unmute_delay_s` after, nothing is heard. There is no
  barge-in.
* The cue WAVs are in `pishock_bridge/play/cues`. `python -m
  pishock_bridge.play make-cues` regenerates them.
