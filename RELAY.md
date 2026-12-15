# Relay: the console between the bridge and the Master model

A single Python program (`python -m relay`) that runs the v3 state machine locally and talks to the Master model through Open WebUI. The Master conducts: tone, game choice, escalation, pulses. Nothing about safety waits for it.

**Status: build steps 1 and 2 of 6 are done.**

| Step | What | State |
|---|---|---|
| 1 | State machine with a mock bridge and a scripted Master | Done, tested |
| 2 | Open WebUI chat client and reply parser | Done; tested against a fake Open WebUI. Run `check-chat` against yours |
| 3 | Bridge client against the real v0.5.0 hub | Next; needs three bridge changes (below) |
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
| Any B1 press, a stop word typed in the chat (`stop`, `red`, `safeword`), a missed check-in, B1/B2 readings stopping for 1 s, B1/B2 disconnecting, the bridge dropping | **STOPPED**: everything to zero at once, sent before anything else; red light; an out-of-character message in the chat |
| 3+ pulls not asked for within 5 s, 3+ B2 presses outside any window within 10 s, B3/B4 held 3 s without permission, any other sensor dropping, the Master's `stop:confirm` | **PAUSED**: everything to zero; immediate check-in |
| Check-ins | Random 90–180 s, a 20 s window, delayed at most 30 s by a game window. Only a real press-and-release (under 3 s) on B2 answers |
| Ceilings | Every level and pulse is clamped to the ceiling in `relay.toml` and refused unless RUNNING. Levels move in 5 % steps |
| Pulses | The Master decides when (your choice). The relay caps the intensity at the ceiling, uses `pulse_seconds` (0.3 s), and keeps `pulse_min_interval_s` (10 s) between pulses |
| Civet edge | Level outputs to 0 at once; the cut is counted for the Master |
| Leaving STOPPED or PAUSED | Only your own message in the chat: a full sentence (4+ words) containing "continue". After a pause, answer the check-in on B2 first. "end" finishes. **The Master can stop or pause, but never resume.** |
| The Master is slow or silent | After 10 s the rule's default applies and "conductor absent" is logged. The session keeps running on local rules |
| A bug in the relay | Fail-safe: everything to zero, STOPPED, and the loops keep running so B1 still works |
| Closing the relay | Everything to zero |

While STOPPED or PAUSED, the Master's device commands are ignored and its lines aren't spoken. The out-of-character messages are fixed relay text, not the Master's voice.

## Changes from the spec, and why

1. **The out-of-character check after a stop is the relay's own fixed text,** not a line from the Master. Confirmation is checked by the relay. A model in character shouldn't be the one asking whether you're okay, or deciding that you are.
2. **Stop words typed into the chat stop the session locally,** within `chat_poll_s` (1 s, not 2), whatever the Master replies.
3. **Lines the participant types are events, as the spec says.** But Open WebUI asks the model itself when someone types in the web UI, so the Master answers those anyway. The relay applies such replies like any other, with the same state rules.
4. **The relay's lines go into the chat as user messages** prefixed `[relay]`. That's how the Master sees them as context.

## What step 3 needs from the bridge (v0.5.0-hub)

1. **A PiShock STOP request.** The API has no way to send `m=e`, and *Release all external* explicitly sends none. The stop test showed STOP works. The relay's StopAll should release every level and send STOP to the shocker.
2. **Reliable B1 presses.** The bridge reads PawPrints in raw mode, polled about every 110 ms. In test k, 8 of 20 quick taps were missed that way; the button's own trigger mode caught all of them. **A quick tap on B1 could go unnoticed.**
   - Switch presses to trigger mode, ignoring presses for 1.5 s after a mode change. Keep raw frames, or pings, for the heartbeat.
   - Until then, press B1 firmly (hold it for about half a second).
3. **Raw frames for B1 and B2 must be subscribed** (`pawprint.raw`). That's how the relay notices a silent button.

What already helps: when the relay's API connection closes (a crash included), the bridge drops its levels by itself.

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
