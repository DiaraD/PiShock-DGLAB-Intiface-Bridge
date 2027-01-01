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
   carries a token limit (*Rules → Longest Master answer*, default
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

1. Set the **Length** (minutes; 0 = no limit) and press **Start**. The
   Master hosts every game: there is no schedule and nothing starts by
   itself.
2. The bridge opens a new chat. It goes in a **sessions** folder in Open
   WebUI and is named with the start date, e.g. `2026-12-17 19:30`. This
   chat is the participant's screen; *Open the chat* opens it in the
   browser.
3. The Master gets the brief:
   - every output with its role, its limits and whether it is connected;
   - the zap limits, the pattern library (with your own audio files), the
     debt and points with their reasons, and the games (the library and the
     ones kept from earlier sessions);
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
  least every *Update the Master every* seconds (10 s by default).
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
  or types it within *Your time to answer a question* (15 s by
  default). With no answer in time the Master is told (`no answer to "…" in
  15 s`); nothing stops.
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

  Other entries: `missed check-in`, `no answer to "…" in 15 s: check-in instead`,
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

## The Master hosts (2026-12-20)

The 30-minute template is gone (Diara: no fun, and it didn't respect his
time). The session template is `hosted`: one phase, no default games. The
Master starts every game. If it is silent, nothing happens; after 5 minutes
its log says so ("no reply from you for 5 min: the session is waiting for
you"). The old games stay available by name (Count, Metronome, Zero, Pulls,
Report, Edge, Quiet, OddBeats, Race, KeepAlive, TightCount, Final).

**A stop leads into a pause, and a pause restarts the game.** After a stop,
the participant's typed sentence (3+ words with "continue") puts the
session into PAUSED, so he can get back into position. From the pause:
hold B2 2 s, or "continue" and B2. The game the stop or pause broke off
comes back with its title card and a fresh clock; the broken attempt isn't
graded. The Master's log: "Count restarted after the pause".

**Zaps inside Diara's range.** Each pulse output (the PiShock shock, or a
DG-LAB channel set to *Pulse*) has a max strength (its ceiling), a max
length (up to 15 s) and a gap between zaps (0 = none), set on the Session
page. `device:pulse:50:3` is 50 % for 3 s; `device:pulse:NAME:50:3` names
the output. More than a limit is capped ("strength capped to 60 % (asked
90 %)"); too soon is refused ("pulse refused (too soon): shock gap 4 s
remaining"); the context line carries `pulse_wait=shock:4s`. A DG-LAB zap
holds the channel at that strength, on its current pattern, for that long.
*Zap when the Master names no strength/length* (Rules) is the plain
`device:pulse`.

**Patterns.** `pattern:estim=Tide`, `pattern:estim-a="Air Waves"`,
`pattern:vibe=Sine`, `pattern:estim=wav:rain` (an audio file), and
`pattern:estim=off` (back to the saved one). The library is the standard
patterns plus the official DG-LAB waveforms for that device, plus every
WAV/MP3/FLAC/OGG file in *Your pattern files* (Session page; default
`%APPDATA%\PiShockIntifaceBridge\patterns`). Names ignore case, spaces and
dashes. The log confirms each change or says the name isn't in the library.
A session pattern is built from the saved profile every time, so a change on
the Waveforms page (strength, frequency) applies at once; it ends with the
session.

**Games the Master invents.** `game:new name="..." rules="..." measure=...
target=N seconds=N save=ask` starts at once. Measures: count, hold, rhythm
(target = beats per minute), still, quiet, words (`word="..."`), motion
(B3/B4 not pulled), pulls, judge (scored with `judge:pass|miss`). Rules over
200 characters are refused; over 30 words they are shown, not read.
`save=ask` (default) asks Diara with a yes/no after the game; `save=yes`
keeps it now; `save=no` plays it once. Kept games are in
`session_games.json` and in every later brief; `game:NAME` starts one.

**Debt and good-boy points.** `debt:+2 "missed the count"`,
`points:+3 "perfect hold"` (or `-N`). The Master decides the amounts; the
bridge keeps the count with the reasons, across sessions
(`session_ledger.json`), never below 0 (clamped, and said). At the debt
threshold (Session page) the bridge announces that punishment is
available; `round:punishment` opens it (only at or over the threshold) and
it ends when the debt is 0 or on `round:end`. At the points threshold a
praise round opens by itself and spends those points; `round:praise` opens
one at the Master's discretion and spends nothing. In a praise round Diara
picks a wish from a list built from his outputs and limits (more/less of
each, a rest, or "no wish") by pressing B2 that many times, saying the
number, or typing it; the pick reaches the Master as `wish (...)` with a
DECIDE wish. *Reset debt and points* on the Session page clears both.

**Changes during a session.** Ceilings, zap limits, thresholds and the other
rules on the Session page apply to a running session at once; a level above
a lowered ceiling comes down, and the Master's log says what changed. The
Master's next message also carries a "Limits now" block: the full current
outputs and zap table and the thresholds, which replace the brief's values.
Outputs and buttons stay as the session started.

**What the brief carries** (the Master's checklist): every output with its
role, limits and connection, the names rule (a group is the part before the
dash), the zap limits and defaults, the pattern library and your files, the
debt and points with thresholds and reasons, every built-in game with the
numbers its result reports, every custom-game measure with what it reports
and needs (pulls/motion need B3/B4, quiet/words need the microphone
confirmed; a listening game is refused otherwise), kept games, the button
and resume rules, and the length.

## The Master's grammar

TONE, N and Name are placeholders for a real value.

```
tone:praise|scold|tease|command|neutral|cold|flat|playful
speak "line"  (or say "line")         spoken if 20 words or fewer; longer lines are only shown
tts "line"                            always spoken, whatever its length (up to 400 characters)
level:30 | level:up | level:down | level:+5 | level:-5   every level output (5 % steps, clamped)
level:estim=30,vibe=+10               per output or group (estim = estim-a and estim-b)
level:hold                            explicitly no change (same as leaving level out)
device:pulse:50:3 | device:pulse:NAME:50:3 | device:pulse   a zap inside Diara's limits
pattern:estim=Tide | pattern:estim=wav:NAME | pattern:estim=off
game:new name="..." rules="..." measure=... target=N seconds=N save=ask|yes|no
debt:+N "reason" | points:+N "reason"
round:punishment | round:praise | round:end
device:cut                            every level output to zero
game:Name | next:Name | phase:Name | hint:text | escalate:text
metronome:90 | metronome:off | countdown:5
prepare:TONE "line"                   only before the start: made now, says nothing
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
- **Pulses.** See *The Master hosts*: strength, length and gap are each output's limits; the brief states them.
- **What Diara hears.** Only `speak`/`tts` lines, cards and questions are said. If a reply during play holds only `prepare:` lines, the bridge says the one that fits its tone and tells the Master to use `speak`. After three replies in a row with nothing said, the Master's log says so. Every line is logged with what became of it (`voice`: played, cut off, failed and why, skipped, stopped); the Master hears about its own lost lines.
- **Opening early.** B2 may come before the Master has answered the brief. The session opens at once; the first decision is asked when that answer is in, and only its silent parts (prelude, voice, prepared lines) are used.
- **A game always finishes.** Another game sent while one runs or waits on its title card starts after the result and the Master's answer to it. The latest one sent counts; a game in that answer replaces it. Only a stop or pause breaks a game off, and that game comes back.
- **Count-in and metronome.** The count ends with a spoken "Zero", and the grade runs from the count that was heard. A rhythm game's beats are the ticks that were heard. `metronome:N` during it replaces the sound (never a second metronome) and never changes the grade; the game's own tempo again is ignored.
- **Late answers.** Answers count within `decision_timeout_s` (10 s). After that the default has already applied, the late answer is not carried out, and the Master's next log says "your reply to … came too late".

## Dry run

*Dry run* on the Session page runs everything for real except the Master. Buttons, outputs, voice, timers, games, check-ins and stops all behave as in a session. The Master's answers come from a script (`session/conductor.py`, `DRY_RUN_SCRIPT`) after 3 s of pretend thinking, and Open WebUI isn't needed. The script exercises named levels, a pulse, a countdown, the metronome, every tone, `speak`, `tts`, `prepare` and `prelude`; the newest parts come first: a yes/no question at the opening, a "still" card after the first game, a "hold" card after the third, another yes/no question after the fifth, then a game of its own with a pattern change. It hosts every game itself, adds points for a pass and debt (and a zap) for a miss.

With *some answers late* ticked, every 4th scripted answer comes after the 10 s deadline, so the default and the "too late" note can be seen.

The box below the session state shows what the bridge sends, what the Master answers and what the participant types. *Send as the participant* types into the session as the chat would, e.g. a sentence with "continue" to resume after a stop. It works in live sessions too.

Plan:
1. A dry run with the scripted Master, checked against the acceptance list.
2. One dry run with the live model.
3. The audition.

## Stories

*Stories* plays pre-written, branching stories without asking the Master ([how to write one](STORIES.md)). Four cards:

- **Story:** pick one, *Start*, *Stop*, *Skip this part* (no debt), *Go on where it stopped*. *Add a copied story* takes
  it from the clipboard and checks it. *Keep / Change / Remove* and a note are your word on it; removed stories are only
  hidden.
- **Strengths:** type how strong everything may get, before a story: weakest, good and strongest per output, and the zap's
  length. *Try* lets you feel a number, without buttons or voice. *Today* turns vibes and e-stim down for one evening.
- **Get ready:** only needed once per position, the results stay saved. It measures your positions, the zap that stings and the e-stim range, about 10 minutes for everything. Hold
  B2 for two seconds to skip a part, *Only this* repeats one.
- **Toys:** where each output sits today, and what else is within reach.

**Your graphics card is full?** A story never asks the AI model. Once all its lines are recorded, it doesn't need the voice
model either.
**Close?** Press B2 once (in the breath round: a quick tap). Everything goes off for a moment and climbs back to a little
less than before. The story learns where your edge is, and only lets go of it where you may come.
**How strong was it?** The voice asks after every story. Two presses (too strong) turn *Today* down for the next one, three
(too weak) turn it up.
**You came early?** Press B2 three times, or say "I came". Everything goes off and the story ends gently, with no debt.
**A toy drops out:** the big screen says *no connection*, the story goes on, and it climbs back over ten seconds when it
returns. **A button drops out:** hold it for a few seconds to wake it. If it stays away for three minutes, the story goes
to its ending. **Zaps** can never be stronger than *Max shock* on the PiShock page; measure *Zaps that sting* again after
changing it.

It shares the device test's rules: B1 held for half a second stops, the spoken safeword stops, no output goes above its
Max, and it doesn't run next to a session. Files are in `%APPDATA%\PiShockIntifaceBridge`: `ready.json`, `toys.json`,
and the folder `stories` (your stories, `notes.json`, `last_run.json`).

## Device test

*Session → Device test* checks, in about six minutes, what scenes rely on. No play, no Master, nothing worn.
Hold B1 in the left hand and B2 in the right; the voice explains the rest. It needs B1 and B2 set up and the
voice on; a part whose device is missing is skipped.

- Outputs stay weak: vibration at most 30 %, e-stim 5 %, zaps 10 % for 0.3 s, never above your own limits.
- B1 and B2 run in movement mode (ten readings a second) until it ends. Hold B1 for half a second to stop.
- It can show that zaps and e-stim are *sent*, not how they feel.
- Results stay in `%APPDATA%\PiShockIntifaceBridge\device_test.json`, with the measured numbers.
