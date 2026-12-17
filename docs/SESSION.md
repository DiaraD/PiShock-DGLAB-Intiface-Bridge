# Sessions

A session runs inside the bridge. The bridge is the body (every output,
the PawPrints, the civet, the voice and the microphone). It is also the
nervous system: the state machine, the timers, the ceilings, and the stop and
pause rules. And it holds the link to the Master, the model in Open WebUI.

There is no separate relay program, no second config file and no typed
address.

## Setup (once)

1. **Settings → Session: the Master (Open WebUI).** Enter three things:
   - the address (default `http://127.0.0.1:3000`);
   - the API key (Open WebUI: Settings → Account → API keys);
   - the model ID.

   *Test and list models* checks all three. The key is encrypted for your
   Windows account (DPAPI), like the PiShock key. It is never in
   settings.json and never logged.

   **Limits, so the Master never hogs the graphics card.** Every request
   carries a token limit (*Rules → The Master answers at most*, default
   1500 tokens; thinking counts), and the model stops there. If no reply is
   finished within 60 s, or the session ends, the bridge stops the
   generation on the server (`/api/v1/chats/{id}/runs/cancel`, or
   `/api/tasks/stop/…` on older Open WebUI) and the Activity log says so.
   This stops every reply still running in the session chat; a late one
   would be no use anyway, and the rule's default has already happened.
2. **Session page.** The checklist fills itself in:
   - **Buttons:** four PawPrints: B1 stop, B2 response, B3 and B4 pull
     (the ones with the D-rings; a pull is a press, so they still work as
     ordinary buttons). They come from the paired PawPrints. The first
     guess uses the PawPrint test assignment if you ran the tests;
     otherwise it uses each PawPrint's colour number on the Dashboard.
     Change any of them with the drop-downs.
   - **Civet:** the paired civet.
   - **Bluetooth:** how many Bluetooth devices the session uses (the
     buttons, the civet, every DG-LAB device with an output in use) against
     what the adapter holds (*Rules → Bluetooth adapter holds*, default 7;
     set it to what test cap held). Above the limit the row turns red and
     says how many to leave out: set a button or the civet to —, or untick
     every output of a device. It only warns; you choose. PiShock uses
     Wi-Fi and doesn't count.
   - **Outputs:** every output the bridge knows (the Powerbox/Coyote A and
     B, the Opossum A and B, PiShock shock and vibration). Each has:
     - the name the Master uses (`estim-a`, `vibe-a`, `shock`, …);
     - a role: *Level* (held at a level) or *Pulse* (short pulses only);
     - a ceiling. The session never goes above it.

     PiShock vibration starts unused.

   The defaults are cautious (e-stim 30 %, vibration 60 %, shock 15 %).
   Set them to what you've tested.
3. **Voice page** (optional): install the voice and switch on the
   microphone for dictation and the spoken safeword.

## Running one

1. Pick a template (the 30-minute session is the first) and press
   **Start**.
2. The bridge opens a new chat. It goes in a **sessions** folder in Open
   WebUI and is named with the start date, e.g. `2026-12-17 19:30`. This
   chat is the participant's screen; *Open the chat* opens it in the
   browser.
3. The Master gets the brief:
   - the outputs and their ceilings;
   - the schedule and the games;
   - the rules and the command grammar.

   It answers with lines to prepare for the voice.
4. The session opens when the participant presses **B2** or types
   something into the chat (or you press *Open now*).
5. **STOP** on the page stops everything at once. **End** finishes.
   *Release all external* on the Control page stops the session too.

Every session writes a log to `%APPDATA%\PiShockIntifaceBridge\sessions\`.

## How it runs

- **The bridge never waits for the Master.** Timers, check-ins, games,
  the metronome, cuts and stops all run on the bridge's own clock.
- **At a decision point** the bridge sends the Master one message with
  everything since its last turn. A decision point is:
  - the session opening;
  - a new phase;
  - a game ending, with its grade;
  - a check-in answered;
  - an answer to one of the Master's questions (`ask:`);
  - a stop or a resume.

  If nothing like that happens, the bridge still sends what happened at
  least every *Tell the Master at least every* seconds (30 s by default).
  It doesn't wake the Master for every single press: a reply takes a few
  seconds, and per-event messages would pile up behind each other.
- **The Master's reply** (commands plus a short line) is carried out at
  once. Its results (levels set, a pulse given or refused, a game started)
  show up in the log of its next message. The bridge never sends a result
  back and waits.
- **If the Master is silent** (more than 10 s at a decision point), the
  rule's default applies and the schedule carries on. After a rest, the
  next game of the phase starts by itself.

## The stop path

The stop path doesn't depend on the session's game code or on the Master.

- **B1** is handled by the bridge itself, the moment the press arrives and
  before the session's own code sees it:
  - every session level goes to zero;
  - PiShock gets a STOP (a running pulse is cut);
  - audio is silenced.

  B1 is never ignored, even right after a reconnect.
- **These also stop at once, without the Master:**
  - the spoken safeword (`red`, microphone on);
  - a stop word typed in the chat (`stop`, `red`, `safeword`);
  - a missed check-in;
  - B1 or B2 going silent or disconnecting.

  After a stop:
  - the stop cue plays;
  - the bridge speaks its own fixed line ("Stopped. Everything is off. Are
    you with me?");
  - the chat gets an out-of-character message.

  The Master's lines are only shown on screen while stopped or paused.
- **Pauses:** pull bursts, B2 bursts, B3/B4 held over 3 s without
  permission, another sensor dropping, or the Master's `stop:confirm`.
- **Only the participant resumes:** a typed sentence of 4 or more words
  with "continue" (after a pause, B2 first). The Master can stop or pause,
  never resume. Speech never opens, resumes or escalates anything.
- **If the session's own code fails,** it stops everything and keeps
  running, so B1 still works.
- **If its loop stalls,** the bridge's watchdog releases every session
  level within a second.

## Speech in

- **Paused or stopped:** everything heard is dropped. The safeword still
  stops.
- **During a game:** only that game's words count (close, zero, hold).
- **Otherwise:** everything said goes to the Master as `heard: "…"`.
- **While a question (`ask:`) is open:** the next thing said or typed is the
  answer. It goes to the Master's `truth:` line, not to `heard:`, and no game
  grades it (game words and loudness are not counted meanwhile). The
  safeword still stops.

## Check-ins and the truth channel

- **Check-ins are the bridge's own.** It schedules them (*Check-in,
  earliest/latest*), plays the cue, and gives 20 s for a B2 press. A missed
  check-in stops everything. Nothing the Master says or doesn't say changes
  that.
- **The Master's questions:** `ask:"question"`. The command is what marks a
  truth-channel question, not its wording. The bridge speaks the prelude,
  then the question, and shows it on screen. The participant answers aloud
  or types it within *Answer window for the Master's questions* (30 s by
  default). With no answer in time, an ordinary check-in follows: B2 within
  20 s, or the session stops.
  - Only while RUNNING, and not while a check-in or another question is open
    (the Master's log then says "ask refused (…)").
  - A scheduled check-in waits until an open question is answered or has run
    out; the next game also waits.
  - A stop, a pause or the end withdraws an open question.
  - An answer can stop the session (the safeword spoken, a stop word typed),
    never resume it.
- **The prelude:** `prelude:"phrase"` (or `prelude:off`). The Master's phrase
  starts every check-in the bridge opens (after the cue) and every question,
  so they all sound the same. It is a voice line and never a trigger. It is
  made ahead of time when set, so it plays at once. The bridge's own
  out-of-character lines (stop and pause) don't use it: those must never
  sound like the scene.
- **The `truth:` line.** Check-ins, questions and their answers reach the
  Master on a line of their own, under the context line:

  ```
  truth: 04:01 check-in | 04:03 check-in answered in 2.1s | 06:10 asked: "Are you okay?" | 06:14 answer (spoken, 4s): "Yes."
  ```

  Other entries: `missed check-in`, `no answer in 30 s: check-in instead`,
  `question withdrawn (stopped)`. In the session log (JSONL) they are
  entries of kind `truth`, apart from `heard` and `note`.

## The 30-minute template

| Minutes | Phase | Games |
|---|---|---|
| 0–1 | Opening | none |
| 1–13 | Phase 1: bound, seated, voice open | Count, Metronome, Zero, Pulls, Report, Edge |
| 13–15 | Break | none; the Master prepares lines for phase 2 |
| 15–28 | Phase 2: muted and still (only B2 and stop are live) | Quiet, OddBeats, Race, KeepAlive, TightCount |
| 28–30 | Close | Final |

Each game ends with a grade from machine events only: presses, pulls,
metronome timing, the count-in, the longest gap, loudness, civet cuts, and
the three words. The Master decides what a miss costs, within the ceilings.

The template is `pishock_bridge/session/templates/thirty-minutes.json`. It
is plain JSON: copy it under a new `id` to make your own.

## The Master's grammar

TONE, N and Name are placeholders for a real value.

```
tone:praise|scold|tease|command|neutral|cold|flat|playful
speak "line"  (or say "line")         spoken if 12 words or fewer; longer lines are only shown
tts "line"                            always spoken, whatever its length (up to 400 characters)
level:30 | level:up | level:down | level:+5 | level:-5   every level output (5 % steps, clamped)
level:estim=30,vibe=+10               per output or group (estim = estim-a and estim-b)
level:hold                            explicitly no change (same as leaving level out)
device:pulse | device:pulse:N         the pulse output: intensity capped at its ceiling
device:cut                            every level output to zero
game:Name | next:Name | phase:Name | hint:text | escalate:text
metronome:90 | metronome:off | countdown:5
prepare:TONE "line"                   made now, silently, played at once later
                                      e.g. prepare:scold "There's the pull."
voice:name
ask:"question"                        a truth-channel question (see Check-ins and the truth channel)
prelude:"phrase" | prelude:off        the phrase that starts every check-in and question
stop:confirm | stop:now
```

- **Unknown parts** are ignored and logged. A reply without commands is only shown on screen.
- **Tones.** The voice has five deliveries: praise, scold, tease, command and neutral. `cold` and `flat` are spoken like neutral, `playful` like tease.
- **Pulses.** One pulse of `pulse_seconds` (0.3 s), at most one every `pulse_min_interval_s` (10 s by default). A pulse sooner is refused and logged as "pulse refused (too soon)". The brief states the real values and the pulse output's name, so the Master knows them before its first pulse.
- **Late answers.** Answers count within `decision_timeout_s` (10 s). After that the default has already applied, the late answer is not carried out, and the Master's next log says "your reply to … came too late".
- **Future.** If a second pulse output is ever added, the grammar would grow `device:pulse:NAME:N`. With one pulse output it isn't needed.

## Dry run

*Dry run* on the Session page runs everything for real except the Master. Buttons, outputs, voice, timers, games, check-ins and stops all behave as in a session. The Master's answers come from a script (`session/conductor.py`, `DRY_RUN_SCRIPT`) after 3 s of pretend thinking, and Open WebUI isn't needed. The script exercises named levels, a pulse, a countdown, the metronome, every tone, `speak`, `tts`, `prepare`, `prelude` and one `ask:` question.

With *some answers late* ticked, every 4th scripted answer comes after the 10 s deadline, so the default and the "too late" note can be seen.

The box below the session state shows what the bridge sends, what the Master answers and what the participant types. *Send as the participant* types into the session as the chat would, e.g. a sentence with "continue" to resume after a stop. It works in live sessions too.

Plan:
1. A dry run with the scripted Master, checked against the acceptance list.
2. One dry run with the live model.
3. The audition.
