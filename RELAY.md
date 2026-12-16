# Relay: the console between the bridge and the Master model

A single Python program (`python -m relay`) that runs the v3 state machine locally and talks to the Master model through Open WebUI. The Master conducts: tone, game choice, escalation, pulses. Nothing about safety waits for it.

**Status: build steps 1 and 2 of 6 are done.**

| Step | What | State |
|---|---|---|
| 1 | State machine with a mock bridge and a scripted Master | Done, tested |
| 2 | Open WebUI chat client and reply parser | Done; tested against a fake Open WebUI. Run `check-chat` against yours |
| 3 | Bridge client against the real v0.5.0 hub | Next; the bridge changes it needed are done (below) |
| 4 | Kokoro speech and cue sounds; voice acceptance test | Open |
| 5 | Full dry run with devices, no participant | Open |
| 6 | First real session | Open |

## Try it

```
copy relay.example.toml relay.toml      (then fill in the Open WebUI key, model id and device ids)
python -m relay check-chat              (creates a chat, gets one reply, parses it)
python -m relay demo                    (the whole relay with a MOCK bridge: type b1, b2, b3, b4, civet, quit)
```

`check-chat` reports which write mode your Open WebUI needs. Newer servers insert the relay's message themselves ("server"). Older ones need the relay to write the message tree itself ("tree"). The relay picks the mode by itself. Server mode is preferred: in tree mode, a message typed at the very moment the relay writes could be overwritten.

## What runs locally, always

| Rule | Behaviour |
|---|---|
| Any B1 press, a stop word typed in the chat (`stop`, `red`, `safeword`), the spoken safeword (`red`, when the bridge's microphone is on), a missed check-in, the B1/B2 heartbeat stopping for 3 s (10 s while held), B1/B2 disconnecting, the bridge dropping | **STOPPED**: everything to zero at once, sent before anything else; red light; an out-of-character message in the chat |
| 3+ pulls not asked for within 5 s, 3+ B2 presses outside any window within 10 s, B3/B4 held 3 s without permission, any other sensor dropping, the Master's `stop:confirm` | **PAUSED**: everything to zero; immediate check-in |
| Check-ins | Random 90–180 s, a 20 s window, delayed at most 30 s by a game window. Only a real press-and-release (under 3 s) on B2 answers |
| Ceilings | Every level and pulse is clamped to the ceiling in `relay.toml` and refused unless RUNNING. Levels move in 5 % steps |
| Pulses | The Master decides when (your choice). The relay caps the intensity at the ceiling, uses `pulse_seconds` (0.3 s), and keeps `pulse_min_interval_s` (10 s) between pulses |
| Civet edge | Level outputs to 0 at once; the cut is counted for the Master |
| Leaving STOPPED or PAUSED | Only your own typed message in the chat (never speech): a full sentence (4+ words) containing "continue". After a pause, answer the check-in on B2 first. "end" finishes. **The Master can stop or pause, but never resume.** |
| The Master is slow or silent | After 10 s the rule's default applies and "conductor absent" is logged. The session keeps running on local rules |
| A bug in the relay | Fail-safe: everything to zero, STOPPED, and the loops keep running so B1 still works |
| Closing the relay | Everything to zero |

While STOPPED or PAUSED, the Master's device commands are ignored and its lines aren't spoken. The out-of-character messages are fixed relay text, not the Master's voice.

## Changes from the spec, and why

1. **The out-of-character check after a stop is the relay's own fixed text,** not a line from the Master. Confirmation is checked by the relay. A model in character shouldn't be the one asking whether you're okay, or deciding that you are.
2. **Stop words typed into the chat stop the session locally,** within `chat_poll_s` (1 s, not 2), whatever the Master replies.
3. **Lines the participant types are events, as the spec says.** But Open WebUI asks the model itself when someone types in the web UI, so the Master answers those anyway. The relay applies such replies like any other, with the same state rules.
4. **The relay's lines go into the chat as user messages** prefixed `[relay]`. That's how the Master sees them as context.

## What the bridge now provides for step 3 (v0.5.0-hub, 2026-12-16)

1. **PiShock STOP.** API requests `pishock.stop` and `stop.all` (OSC `/bridge/stop`). The relay's StopAll will use `stop.all`: every external level released, the scene stopped, and a STOP sent to every shocker.
2. **Exact presses.** The Pawprints now default to *Presses: Exact* (trigger mode), which caught every quick tap in the hardware tests. Keep B1 to B4 on Exact.
3. **Heartbeat.** The relay subscribes to `pawprint.heartbeat` (about once a second per button, paused while the button is held) and `pawprint.link`. Silence longer than `stale_frame_s` (3 s), or `held_grace_s` (10 s) while held, on B1 or B2 means STOPPED.

During a session, also turn off *Expose* for Intiface on every output the relay drives, so only the relay drives them.

## Speech in (bridge microphone, `hear.text`)

- The spoken safeword (`spoken_stop_words`, default `red`) stops at once, in every state, without the Master. Only dedicated words: dictation hears "stop" inside "don't stop", so `stop` is not a spoken safeword by default. A false stop is the safe direction.
- Everything else said is only information: it goes into the Master's next context line as `heard: "…"` (`heard_to_master`, at most `heard_max_chars`). The Master decides whether to use it.
- Speech never opens, resumes, ends or escalates anything.
- The microphone is optional and can fail, be muffled or mishear; B1 stays the main stop.

## Files

| File | What |
|---|---|
| `relay/core.py` | The state machine (no I/O) |
| `relay/commands.py` | The Master's reply grammar |
| `relay/wire.py` | The one-line context sent to the Master |
| `relay/runtime.py` | The event loop; executes actions, StopAll first |
| `relay/chat.py` | Open WebUI conductor |
| `relay/bridge.py` | Bridge interface and mock (real client: step 3) |
| `relay/config.py` | `relay.toml` |
| `relay_sessions/*.jsonl` | Session logs: every event, action and decision |
