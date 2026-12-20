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

**Games the hardware can't play are left out** of the schedule and the
brief: pulls without B3/B4, Edge without the civet, spoken words and
silence without the microphone. The Activity log and the brief say which.

## The Session Display

A large, read-only view of the session, for the participant: readable at a
distance and in dim light. It opens when a session starts and closes a few
seconds after it ends; *Show display* opens it any time. *Session display*
on the Session page picks where: *Auto* (full screen on a second screen if
there is one, otherwise a window), *A window*, a particular screen, or
*Off*. Esc closes it.

It shows:
- the state and **what to do now**: open the session, the game and its
  instruction with the time left, "CHECK-IN: press B2 now" (flashing), a
  question to answer, or how to go on after a stop;
- the **tone as a word** on its colour (praise green, scold red, command
  amber, tease/playful yellow, cold/flat grey, neutral white, the bridge's
  own lines blue); the colour only reinforces the word;
- the game's **live counter** ("presses 7/12", "on the beat 9/14 · off 2",
  "6 s since the last press") from the same events the grade uses;
- the Master's **current line**, verbatim, also when it was too long to be
  spoken, with the two lines before it dimmed above it. While STOPPED or
  PAUSED the Master's lines are shown but never spoken (marked "shown only");
  only the bridge's own voice speaks then;
- **each button and the civet**: name, connected or not, held down, and
  what it does right now (B1 "STOP. Always.", B2 "PRESS NOW: check-in",
  B3/B4 "PULL" during Pulls…);
- the clock, every output's level, the cuts, the next check-in and the
  microphone level.

It mirrors the session and drives nothing: closing it, or never opening it,
changes nothing. A template can add panels with a `display` list:
`"display": ["phase", "grade"]` shows the phase and the last grade.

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
- **A game in the same reply as a spoken line starts after the line**
  (0.8 s plus 0.42 s per word), so the game's clock doesn't run while its
  instruction is still being spoken.
- **The session drives its own outputs.** While a session runs, its DG-LAB
  channels and its PiShock mode take the session's levels and pulses even
  without *Allow external control*; nothing else gets through on them. The
  permission ends with the session.
- **What failed is reported.** A pulse or level that can't happen reaches the
  Master's log with the reason: `pulse failed: Shocker - not connected`
  (other reasons: `refused: …`, `no answer (timeout)`, `device error: …`).
  Outputs not connected when the session starts are named in the brief and
  shown as NOT CONNECTED on the display.
- **If the Master is silent** (more than 10 s at a decision point), the
  rule's default applies and the schedule carries on. After a rest, the
  next game of the phase starts by itself.

## The stop path

The stop path doesn't depend on the session's game code or on the Master.

**A stop before the session opens is a real stop.** B1 (or the safeword, or a
stop word typed) while the bridge waits for B2 switches everything off, plays
the stop sound and the bridge's stop line, and the session goes to STOPPED.
B2 can't open it from there: the participant types at least 3 words with
"continue" ("I'm good, continue"), and the session goes back to waiting for B2 (or "end" finishes).

**The bridge's own chat lines are never taken for the participant's.** A line
starting with `[bridge]` is never treated as typed, even if Open WebUI shows it
under a new id.

- **B1** is handled by the bridge itself, the moment the press arrives and
  before the session's own code sees it:
  - every session level goes to zero;
  - PiShock gets a STOP (a running pulse is cut);
  - audio is silenced.

  B1 is never ignored, even right after a reconnect.
- **B1 twice** (within 1 s, `b1_double_s`): the first press stops as always;
  the second turns the stop into a pause, so B2 and a "continue" sentence
  resume it. Everything is off either way.
- **These also stop at once, without the Master:**
  - the spoken safeword (`red`, microphone on);
  - a stop word typed in the chat (`stop`, `red`, `safeword`).
- **B1 or B2 going silent or disconnecting pauses** (Diara's decision,
  2026-12-20: a stop for a quick B1 blip broke every game). Everything is off
  either way, and nothing resumes until B1 is connected again: without B1
  there is no stop button ("B1 isn't connected, so everything stays off").
  A button that
  is held down sends nothing; that counts as silence only after 120 s
  (`held_grace_s`), so a long B2 hold doesn't pause the session.
- **No check-ins** (Diara's decision, 2026-12-19): the bridge schedules none,
  and nothing stops or pauses for silence. The Master checks in with
  `ask:yesno` questions. (`scheduled_checkins` brings the old check-ins back.)

  After a stop:
  - the stop cue plays;
  - the bridge speaks its own fixed line ("Stopped. Everything is off. Are
    you with me?");
  - the chat gets an out-of-character message.

  The Master's lines are only shown on screen while stopped or paused.
- **Pauses:** B1 twice, B2 or another sensor dropping, pull bursts, B3/B4
  held over 3 s without permission, or the Master's `stop:confirm`. B2 is
  play: however fast it is pressed, it never pauses (`b2_burst` is off).
  A pause has no deadline: B2 ("I'm okay"), then a "continue" sentence.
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
  Every word of what was heard counts ("zero zero hold" is three).
- **Heard with low confidence** (under 0.4, `min_confidence`): logged as
  unsure and otherwise dropped. The safeword is checked first and stops at
  any confidence.
- **Otherwise:** everything said goes to the Master as `heard: "…"`.
- **While a question (`ask:`) is open:** the next thing said or typed is the
  answer. It goes to the Master's `truth:` line, not to `heard:`, and no game
  grades it (game words and loudness are not counted meanwhile). The
  safeword still stops.

## Check-ins and the truth channel

- **No scheduled check-ins by default.** The Master's `ask:yesno` questions
  ("Are you having fun?") are the check-ins. With `scheduled_checkins` on,
  the old ones return: cue, prelude, "Check-in. Press two.", 20 s for B2, and
  a missed one stops.
- **After any answer, the next game waits for the Master's reply** (or its
  10 s timeout), so a "no" is never followed by business as usual.
- **The Master's questions:** `ask:"question"`. The command is what marks a
  truth-channel question, not its wording. The bridge speaks the prelude,
  then the question, and shows it on screen. The participant answers aloud
  or types it within *Answer window for the Master's questions* (30 s by
  default). With no answer in time the Master is told (`no answer to "…" in
  30 s`); nothing stops.
  - Only while RUNNING, and not while a check-in or another question is open
    (the Master's log then says "ask refused (…)").
  - A scheduled check-in waits until an open question is answered or has run
    out; the next game also waits.
  - A stop, a pause or the end withdraws an open question.
  - An answer can stop the session (the safeword spoken, a stop word typed),
    never resume it.
- **The prelude:** `prelude:"phrase"` (or `prelude:off`). The Master's phrase
  starts every check-in the bridge opens (after the cue) and every question,
  so they all sound the same. Until the Master sets one, scheduled check-ins
  use *Default check-in prelude* (Session page, Rules; "Diara. Press Button
  2." by default). Questions don't: a default that names Button 2 would
  contradict "answer aloud". A prelude the Master sets is used for both. It is a voice line and never a trigger. It is
  made ahead of time when set, so it plays at once. The bridge's own
  out-of-character lines (stop and pause) don't use it: those must never
  sound like the scene.
- **The `truth:` line.** Check-ins, questions and their answers reach the
  Master on a line of their own, under the context line:

  ```
  truth: 04:01 check-in | 04:03 check-in answered in 2.1s | 06:10 asked: "Are you okay?" | 06:14 answer (spoken, 4s): "Yes."
  ```

  Other entries: `missed check-in`, `no answer to "…" in 30 s: check-in instead`,
  `question withdrawn (stopped)`. In the session log (JSONL) they are
  entries of kind `truth`, apart from `heard` and `note`.

- **Yes/no questions:** `ask:yesno "Did you keep your hands flat?"`. After the
  question the bridge says "One press yes, two presses no." B2 once is yes,
  twice is no; the bridge waits 1.5 s after a press for another. Three or more
  presses: "Unclear. One press yes, two presses no." and the question is asked
  once more; unclear again goes to the Master as unclear. A spoken or typed
  yes/no answers too. While the question is open, B2 belongs to the answer and
  never counts toward a pause (B1 still stops). Any answer counts as a check-in.
  Truth entries: `asked (yes/no): "…"`, `answer (B2): yes to "Did you keep your
  hands…"`, `answer (spoken): no to "…"`, `answer unclear to "…": asked again`,
  `answer unclear to "…"`. Open answers: `answer (spoken, 4s) to "…": "…"`.

## The microphone

The microphone counts as **confirmed** once the bridge has heard clear speech
(confidence 0.4 or more) and only while its readings keep arriving (none for
5 s: not confirmed any more). Before the session opens, the display asks the
participant to say "ready". The Master sees `mic=confirmed` or
`mic=unconfirmed` in every context line, and a note when it changes.

While it is not confirmed the bridge refuses `check:quiet`, `check:words` and
open `ask:"…"` questions ("refused: microphone not confirmed"); `ask:yesno`
works on B2. The spoken safeword still stops whenever it is heard, but B1 is
the stop to count on.

The display shows what was heard last and what it was used for (`Heard: "zero
zero hold" → game: 3 word(s) counted`, `→ your answer`, `→ too unsure: not
used`), so a mishearing shows at once.

## Cards

A card is the Master's own task: `card:"Hands flat on your thighs."`, measured
by a check or scored by the Master.

- **Shown and spoken:** the bridge speaks the card (up to 30 words; longer is
  shown only), then the check's rule in its own fixed words ("Don't press B2 for
  30 seconds."), then "Press two when ready." It waits up to 30 s for B2; the
  Master gets `card ready (B2)` or `card ready (timeout)` at once. The check's
  clock starts then, after the speech. A check without a card starts once the
  reply's line has played.
- **Checks** (at most 120 s): `check:still=B2,30` no press; `check:hold=B2,20`
  held 20 s, the press starting within 10 s; `check:count=B2,6,30` six presses;
  `check:quiet=30` nothing heard and no loud sound; `check:words=hold,3,60`;
  `check:motion=B3,30` no pull. A check ends as soon as its result is certain.
  The result: `card "Hands flat on your thighs.": pass - check still=b2,30: 30 s
  kept`, followed by a DECIDE next.
- **While a card waits for "ready" or its check runs,** its button belongs to it
  (no pause, no game press), check-ins wait (up to 160 s), and questions are
  refused. B1 always stops; a stop or pause withdraws the card.
- **With a game:** `game:Count | card:"Count them for me."` shows the card with
  the game's rules, and the game's grade is the card's result. A card sent
  during a game waits for the game to end; a game the Master starts replaces a
  standing card.
- **Not measured** (a card without a check): it stands, and the bridge's
  default games wait, until the Master scores it with `judge:`, the phase ends,
  or 300 s pass.
- **judge:pass "reason" | judge:miss "reason"** scores the running card, or the
  last card of the current phase, or else the latest answer in this phase. It
  never reaches into an earlier phase, and **a measured result stands**: a
  judge: on a measured card is refused. The note says what it rests on:
  `judged miss: card "…" "reason" (from Diara's answer)` when an answer came
  after the card. A "no" is never turned into a miss by the bridge.

## Title cards

Every game first shows its rules: the display says `NEXT: Count (01:00)`, the
rules and PRESS B2 WHEN READY, and the bridge reads them out ("Next: Count.
Press B2 exactly 12 times…", "Press two when ready."). The game's clock, count-in
and metronome start only on that B2 press, and the ready press never counts in
the game. While a game waits, questions are refused and a card waits for the
game. The Master's log: `game Count shown (Master): waiting for B2 ready`,
then `game Count started (Master, ready on B2)`; its context line has
`waiting_for_ready=Count`. During the game the rules stay on the display with
the live count. (`title_cards` off: games start at once, as before.)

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
speak "line"  (or say "line")         spoken if 20 words or fewer; longer lines are only shown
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
ask:yesno "question"                  answered on B2: once yes, twice no
card:"text"                           the Master's own task (see Cards)
check:still=B2,30 | check:hold=B2,20 | check:count=B2,6,30
check:quiet=30 | check:words=hold,3,60 | check:motion=B3,30
judge:pass "reason" | judge:miss "reason"
prelude:"phrase" | prelude:off        the phrase that starts every check-in and question
stop:confirm | stop:now
```

- **Unknown parts** are ignored and logged. A reply without commands is only shown on screen.
- **Tones.** The voice has five deliveries: praise, scold, tease, command and neutral. `cold` and `flat` are spoken like neutral, `playful` like tease.
- **Pulses.** One pulse of `pulse_seconds` (0.3 s), at most one every `pulse_min_interval_s` (10 s by default). A pulse sooner is refused and logged as "pulse refused (too soon)". The brief states the real values and the pulse output's name, so the Master knows them before its first pulse.
- **Late answers.** Answers count within `decision_timeout_s` (10 s). After that the default has already applied, the late answer is not carried out, and the Master's next log says "your reply to … came too late".
- **Future.** If a second pulse output is ever added, the grammar would grow `device:pulse:NAME:N`. With one pulse output it isn't needed.

## Dry run

*Dry run* on the Session page runs everything for real except the Master. Buttons, outputs, voice, timers, games, check-ins and stops all behave as in a session. The Master's answers come from a script (`session/conductor.py`, `DRY_RUN_SCRIPT`) after 3 s of pretend thinking, and Open WebUI isn't needed. The script exercises named levels, a pulse, a countdown, the metronome, every tone, `speak`, `tts`, `prepare` and `prelude`; the newest parts come first: a yes/no question at the opening, a "still" card after the first game, a "hold" card after the third, another yes/no question after the fifth.

With *some answers late* ticked, every 4th scripted answer comes after the 10 s deadline, so the default and the "too late" note can be seen.

The box below the session state shows what the bridge sends, what the Master answers and what the participant types. *Send as the participant* types into the session as the chat would, e.g. a sentence with "continue" to resume after a stop. It works in live sessions too.

Plan:
1. A dry run with the scripted Master, checked against the acceptance list.
2. One dry run with the live model.
3. The audition.
