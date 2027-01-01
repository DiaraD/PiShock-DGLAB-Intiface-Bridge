# Changelog

## Unreleased — a button that thinks it is still connected (Diara, after *Pull 5*)

- **A lost button could be impossible to find.** B2 broke off, still blinked and reacted as if it were connected, and so never advertised: 25 searches found nothing, and only restarting it by hand would have helped. Right after a drop, and after every second search in vain, the bridge now asks Windows for the device by its address, without a search.
- A Coyote with nothing to play gets its ten messages a second again: three of its four last drops came while it got only one.
- The log names the right version also when the bridge is started without a build.

## Unreleased — what the Coyote really gives (Diara, 2027-01-01)

- **The Coyote has a strength limit of its own,** set in the DG-LAB app and kept when it is switched off. It never goes above it, and the bridge didn't know: *Try* at 78 and 100 could feel like 20. Worse, above it there was nothing at all: Diara's gave 99 for 99 and 0 for 107, so the strongest parts of a story were silent. The bridge now finds that limit when it is reached and stays at it. *Strengths → Try* shows what was asked and what the Coyote says it gives (of 200). The bridge never changes that limit.

## Unreleased — room on the radio (log of 2027-01-01, *Pull 5*)

- **Buttons and the Opossum ask Windows for a calmer link.** Every link met every 15 ms, whatever was sent; with six devices that left the radio hardly a gap. In *Pull 5* the Coyote broke off six times and then couldn't connect any more: found, but timed out. The Coyote keeps the fast rhythm, the others make room for it (Windows 11; older Windows stays as it was).
- Connecting may take 14 seconds instead of 8.
- The log shows how strong a device's signal is when it is found, how each link is set up afterwards, and the battery of toys; a dropped link shows the battery too.

## Unreleased — connecting (Diara's log, 2027-01-01)

- **Fix: Reconnect closed links that worked.** Pressed while the search was still running, it took effect after the button had connected, closed it, and a PawPrint that was let go can't be found again until it is held. Reconnect, and *Reconnect all*, now leave a working link alone; a button that stopped answering is still replaced.
- **One search for every missing device.** They were searched for one after the other, eight seconds each, so a button you had just woken could wait a minute for its turn. Now whatever wakes up first is connected first, whichever it is. For three minutes after the start, a drop or Reconnect there are only 3 seconds between two searches (8 while other links are up).
- The log says which version is running.

## Unreleased — lasting longer, and strengths by hand (Diara, 2027-01-01)

- **"I am close": press B2 once.** Everything goes off for 15 to 25 seconds and climbs back to where the story has it. In the breath round it is a quick tap. Three presses still mean "I came". Works in every story, also those already added; a `close:` line gives the Master something to say. A story can also check by itself (`ask: Are you close?`, see `docs/STORIES.md`).
- **After a story the voice asks how strong it was:** two presses turn the next one down by 10 points (20 if it ended too early), three turn it up.
- **Strengths card on the Stories page:** weakest, good and strongest per output, typed instead of measured, with *Try* to feel each number without buttons or voice. Measuring is still there and fills in the same numbers. *Strength today* moved here as *Today*.
- **A recorded story plays without the voice model** (and never needed the AI model), so a full graphics card is no reason not to play. What the bridge says around a story is recorded with it.

## Unreleased — fewer Bluetooth messages (Diara, 2027-01-01)

All toys and buttons share one Bluetooth adapter. This sends and reads as little as possible over it, and logs what was going on when a link drops.

- **Stories use movement mode only where a scene reads it.** A button in that mode sends ten messages a second; it used to stay on for the whole story. Now it is on for a button only while its angle or movement counts; the others just report presses. B1 never leaves movement mode in the middle of a story, because a button ignores presses for a moment after that switch and B1 has to stop at any time.
- **Movement reports nobody listened to are off** during stories and tests.
- **A toy with nothing to play gets one message a second** instead of ten. A new level still goes out within a tenth of a second, and switching off is still repeated at the full rate first.
- **Searching for a lost device takes less radio time.** A search for B1 or B2 lasted up to 8 seconds with 2 seconds in between, over and over, while the other links needed the adapter. Now three quick tries, then 5 seconds in between. Toys and B3/B4: 15, then 30 seconds. The pause counts from the end of a search.
- **Devices a story doesn't use aren't searched for** until it is over (Reconnect still works).
- **Every dropped link is explained in the log and in *Copy the report*:** how long it was up, messages a second on every link in the last ten seconds, and whether the bridge was searching for something. The report also has the messages a second at the start of every scene.
- A lost button is noticed as soon as Windows reports it. A link that breaks while a button is held no longer counts as a press. A button let go during a mode switch no longer stays "held".

## Unreleased — after the first real story (log 2026-12-25)

- **Fix: every zap was sent at 20 %.** *Max shock* on the PiShock page (20 % unless changed) cut every zap of stories, measurements and sessions, while they showed 40 to 60 %. That limit is now part of what they count with, and *Zaps that sting* says which one to raise. Older measurements of it are ignored: measure it again. A story's zap now also lasts as long as the one that was measured.
- **Finishing early is part of the story:** B2 three times, or saying "I came", at any moment. Everything goes off and it goes to a gentle ending (`came:` or `[down]`), no debt.
- **A toy that loses its connection** is shown on the big screen and noted in the report, and climbs back over ten seconds instead of staying silent or jumping to full.
- **A lost button:** the voice says to hold it to wake it. If it doesn't come back in three minutes the story goes to its ending instead of just stopping.
- **Reconnecting while something runs:** B1 and B2 are tried first and every two seconds, the toys in use every 15 seconds (it had grown to two minutes). The log shows how each Bluetooth link is set up.
- **Strength today** on the Toys card turns vibes and e-stim down for every story, zaps not.
- "Louder" is less sensitive: a headset that sends silence between breaths no longer counts as loud all the time.

## Unreleased — stories (Diara, 2026-12-22, after the device test passed)

- **New page: Stories.** Pre-written, branching stories that the bridge plays by itself. Writers' guide: `docs/STORIES.md`. A copied story is added with one button and checked at once: every way through it, with line numbers for mistakes. It must always end, and must say what to do before it waits for it.
- **Get ready** measures Diara instead of using fixed numbers: lying with hands up, kneeling, lying flat, arms on a hook (small movements are free, leaving the position counts), how strong a zap must be to sting, and per e-stim channel where it starts, is good and has its top. Stories use strengths from 1 to 100 inside that. All four buttons run in movement mode at once during it.
- **Toys:** where each output sits today. A story asks for "tip" or "balls" and finds the right output, so the Opossum's plugs never need swapping.
- **While playing:** hands lowered, one hand as a choice, fidgeting, a press, a tug or a moan lead to other scenes. Zaps can come inside a sentence. A punishment always arrives (three tries, then e-stim, then debt). B2 held for two seconds refuses and costs debt; B1 held stops. A lost button pauses, and the scene starts again. At the end: keep, change or remove.
- **Less predictable:** `zaps 3 at 40 in 60` sends zaps at random moments, `wait 8 to 20` waits a random time, and a line can have several versions (`||`). The big screen shows a clock only when there is something to do in time.
- **The better voice in stories:** *Record the voice* makes every line of a story beforehand with the engine chosen on the Voice page, so Chatterbox can have the graphics card while no AI model runs. A line that comes out rushed or dragged is made again (up to three times). A new tone, *soft*, is close and slow. Climbs and random zaps can last "to the end" of a scene, measured from the recordings, so the timing fits any voice.
- **A story remembers the evening:** pulling B3 keeps the mix that is running, and `recall` brings it back; `if kept` and `if clean` choose lines that are true tonight; `listen` waits for a word he says. Reaching for B3 no longer counts as lowering a hand.
- **Fix: a story that names a pattern one toy doesn't have still starts.** Tide, Wave, Soothe, Rub and Storm now work on every toy.
- **Paying with held breath** (`breath`): B2 is held as long as the breath is. Everything climbs and zaps come while holding, nothing drops in between, and the debt sets how much is owed. Letting go never sets anything off.
- **B4 on the thigh** notices squirming legs, **B3 on the cuffs** is "I like this" when nothing else waits for a pull. The report also notes when Diara gets louder (how loud, never a recording). Kneeling and lying flat use B4 now, the hook uses B3.
- **Experiments:** a story can hold untested ideas (`try:`) and shuffle some into its middle (`mix 2`), before an ending that stays the same. Untried ideas come first. After the story he says for each one whether he wants it again; a no is never played again (*Bring back removed* undoes it).
- *Test round*, a story of about four minutes with plain lines, tries all of it. *Copy the report* puts every measurement on the clipboard, never a line of a story.
- **Fix: the panic button didn't stop a running device test.** It now stops the test, the measuring and a story too.

## Unreleased — device test (Diara and the Master, 2026-12-22)

- **A device test on the Session page, about 6 minutes, no play and nothing worn.** The voice says what to do; outputs are live but weak. It checks what the planned scenes rely on: every line heard, a zap during a sentence, hands (still, shaking, lowering left or right), brief and accidental presses, tugging, tip and base, the voice as vibration, e-stim sent, microphone. Each part shows PASS or NOT YET and what that means, and can be repeated alone (*Only this*).
- **Fix: brief presses could be thrown away** (and the build failed on Windows for the same reason). Presses under 80 ms were ignored, but readings can arrive bunched and Windows' clock moves in 16 ms steps.
- The Opossum has two outputs with two bullets each, placed by hand in the sleeve: the test says which output sits at the tip and which at the base, and what to swap if the Master's notes have it the other way round.
- B1 and B2 run in movement mode during the test only; the saved mode comes back. A touch doesn't stop it: hold B1 for half a second, or press Stop.

## Unreleased — after the first hosted session (log 2026-12-21, Diara's feedback)

- **Fix: most of the Master's lines were never said.** It put nearly all its praise and scolding into `prepare:`, which makes a line but says nothing. A reply during play that only has prepared lines now has the fitting one said, and the brief tells the Master to use `speak`. After three silent replies in a row its log says so.
- **Every spoken line is logged with what became of it** (played, cut off, failed and why, skipped, stopped). The Session page shows the last one; the Master hears when a line of its own was lost.
- **Fix: a count-in cut off lines.** Lines asked for during a countdown are now said right after it. Pressing B2 before the rules are read out skips the rest of them instead of letting them run into the game.
- **Fix: Zero's voice, screen and grade disagreed.** The voice stopped at "One", and the screen showed another number (the game's time left). The voice now says "Zero", the screen shows the same count, and the grade runs from the count that was heard.
- **Fix: the first answer came twice.** B2 pressed before the Master had answered the brief queued a second answer behind the first: one was applied as if unasked, the other came too late. The first decision now waits for the brief's answer.
- **Fix: `metronome:60` during Metronome or OddBeats restarted the ticks out of step with the grade.** The game's own tempo again is ignored; another tempo replaces the sound only.
- **A game always finishes** (Diara's decision). A game the Master sends while another is running or waiting for "ready" used to cut it off without a result. It now waits and starts after the result, unless the Master then picks another. `next:` works in hosted sessions too.
- **Rules in plain words** for all twelve games: what to do, with which button, how you pass. All short enough to be read out.
- **Session page:** Outputs and Rules come before the checklist, and the Rules labels are no longer cut off. New defaults: 15 s to answer a question, the Master updated every 10 s (Diara's tested values; saved settings are kept).

## Unreleased — the Master hosts (Diara's decisions and the Master's answers, 2026-12-20)

- **The 30-minute template is gone.** The Master hosts every game; nothing starts by itself, and a silent Master is noted after 5 minutes. Diara sets the length on the Session page (0 = no limit). The old games stay available by name.
- **A stop leads into a pause, and a pause restarts the game.** The typed sentence after a stop puts the session into a pause (time to get back into position); from there hold B2 or "continue" + B2. The game that was broken off comes back with its title card and a fresh clock.
- **Zaps inside Diara's range:** per pulse output a max strength, max length (up to 15 s) and gap (0 or more), on the Session page. `device:pulse:50:3`; caps and "gap N s remaining" are reported. The Powerbox can be a pulse output too.
- **E-stim patterns:** `pattern:estim=Tide`, from the standard library, the official waveforms and Diara's own audio files (a folder on the Session page). Confirmed or refused by name. Follows Waveforms page changes live.
- **Games the Master invents:** `game:new ... measure=count|hold|rhythm|still|quiet|words|motion|pulls|judge save=ask|yes|no`. Kept games come back in later sessions; save=ask asks Diara after the game.
- **Debt and good-boy points** with reasons, carried over between sessions, never below 0. A debt threshold makes punishment available (the Master opens it; it ends at 0); a points threshold opens a praise round where Diara picks a wish from a list built from his limits. Reset button on the Session page.
- **Session page changes apply during a session** (ceilings, zap limits, thresholds, rules); a level above a lowered ceiling comes down at once.
- **The brief carries everything on the Master's checklist:** the numbers each built-in game reports, what each custom measure needs (B3/B4, microphone), the names rule (a group is the part before the dash, no floor, level or pulse). After a mid-session change the Master's next message carries a "Limits now" table. Listening games (Quiet, Report, custom quiet/words) are refused while the microphone isn't confirmed.
- **Build fixes (Diara's Windows build):** a voice line asked for while the audio was still starting on a busy PC failed with "audio not running"; it now waits for the start. A hub test that counted refreshes in a fixed 1.2 s now waits up to 6 s.

## Unreleased — after Diara's run on 2e0245c (2026-12-20)

- **A quick B1 drop pauses instead of stopping** (Diara's decision: a stop for a blip broke every game). B1 or B2 going silent or disconnecting pauses; everything is off either way. Nothing resumes until B1 is back. A B1 *press* still stops at once.
- **Fix: a fast B1 double tap became a stop.** The PawPrint code held every release that came within 1 s of a heartbeat ping (pings go out every second, so nearly every release) for 60 ms, waiting for a re-press, and merged a second tap that quick into the first: the bridge saw one 0.25 s press. Only a release within 0.25 s of a ping can be a ping's split now. The stop itself still fires on the first press; the second press turns it into a pause.
- **Fix: a Coyote that dropped could only come back after restarting the app.** Its Bluetooth worker ended silently on a connect that Windows cancelled ("Reconnecting 47L121000 without pairing mode…" and then nothing, 16:58 and 17:07). Reconnect and Reset Bluetooth then went to a dead worker. A cancelled connect is now a failed attempt (retried as usual), a worker that ends anyway logs why and starts again, and Reconnect/Release restart a worker that is gone.
- **Pair on a device that is already connected does nothing** ("already connected; Pair is not needed"). It used to drop the good link, and the Coyote then wasn't advertising.
- **Fix: the Windows paired-device fallback never worked** ("expected a WinRT object, not 'str'").
- **The stop message names the 3-word rule** (it still said "a full sentence"), and **B2 presses during a pause no longer reach the Master as "check-in answered"** on the truth line: they are notes now.
- **The build's tests use a new temp folder every run**, so a folder Windows still holds can't fail the build ("Access is denied").

## Unreleased — typed resume: 3 words

- **A typed resume needs 3 words, not 4** (Diara's decision): "everything good continue" now resumes. Fewer words are refused with a line that names the rule ("write at least 3 words, including "continue"").

## Unreleased — after Diara's Bluetooth test (2026-12-19, 16:41)

- **Fix: a long B2 hold paused the session when it was let go.** A held button sends no readings; the bridge allowed that while it was held, but at the release it judged the silence by the normal 3-second rule (12.8 s hold, paused 60 ms after). Every press and release now counts as a sign of life.
- **Resume after a pause** (Diara's choice, both): hold B2 for 2 seconds, or say "continue" and press B2 (either order, within 30 s). Pressing B2 and typing a sentence with "continue" still works. After a stop, typing stays the only way back. The pause line says "Pause. Everything is off. Hold two to go on."
- **Reset Bluetooth leaves connected devices alone** and only reconnects the ones that aren't connected, in the session's order. Her test showed that a PawPrint or Coyote that was let go can't be found again until woken by hand, so a working one must never be dropped. The button moved to the DG-LAB page (next to *Reconnect all*); the Bluetooth card on the Session page is gone.

## Unreleased — Bluetooth (from Diara's bridge.log, 2026-12-19)

- **A failed connection attempt is cleaned up.** On Windows a half-open attempt can keep a device taken: it stops advertising and is "not found" until pairing mode (B1 and B2: about 180 failed tries each). Every failed attempt now disconnects.
- **No connect can hang.** One BLE connect, service discovery included, gets 12 s at most (a Coyote reconnect once hung 3.5 minutes, and Reconnect presses queued up behind it). Every disconnect gets 3 s.
- **Retries space out, one at a time.** After two failures a device waits 24, 48, 96, then 120 s between tries (the Opossum, switched off, was tried 366 times, every 20 s, all session), and only one device connects at a time across the bridge: parallel attempts are what a Windows adapter handles worst.
- **Closing lets go properly:** up to 6 s to close every link, each one reported in bridge.log ("link closed" or "NOT closed cleanly"), and a device still busy at the end is named.
- **Bluetooth now** (Session page): what the bridge holds, each device's role and status, "Holding N of M places".
- **Reset Bluetooth:** lets go of every device, then connects the session's devices one by one (B1, B2, the outputs, the rest) and says which didn't come back. Devices the session doesn't use stay off. Not during a session.

## Unreleased — the display froze after the first answer

- **Fix: a busy voice engine could hold the whole session.** Sound and voice calls (and the voice list at the start) ran on the session's own loop; while the voice engine was busy, Stop and End from the Session page waited behind it. They now run on their own thread. B1 was never affected: the bridge handles it directly.
- **Fix: the Session page and the display stopped updating a few seconds into a session.** The page's "last results" line expected every result to be a game; the first judged answer (or card) made it fail on every update, and the display, which was updated after it, froze. Results of every kind are now listed, and the display is updated even if the page fails. A window test now runs the dry run through the opening question.

## Unreleased — flow after the third test (Diara's decisions)

- **Title card before every game:** the rules on the display and read out, "Press two when ready.", and the game's clock starts only on that press. Nobody is thrown into a game whose rules they haven't seen.
- **No check-ins:** the bridge schedules none and nothing stops or pauses for silence. The Master checks in with yes/no questions. An unanswered question is reported, never a stop.
- **B2 is play:** the 3-press pause is gone. **B1 twice** turns the stop into a pause (B2 + a "continue" sentence resumes). **B2 dropping pauses**; B1 dropping still stops.
- **After an answer, the next game waits for the Master's reply** (a "no" to "Are you doing okay?" was followed by the next game 2.5 s later).
- **The microphone is said out loud:** "Microphone OK. Press two to begin." when it hears you before the start, "Microphone not confirmed. Answers on button two." when the session opens without it.
- **The dry-run Master reacts:** praise and a vibe raise for a pass, a zap for a miss, a pause and "Tell me what you need." for a "no".
- **The brief:** the new button rules, no check-ins, "a 'no' is never followed by business as usual", title cards, and the safeword wording corrected (it is never switched off; while the microphone is unconfirmed it may not be heard).
- Session page: the check-in settings and the check-in prelude are gone; *Refresh devices* also sits next to *Listen with*.

## Unreleased — reliability after the third test

- **A dead DG-LAB link is dropped and rebuilt.** "BLE writer ended: OSError: The object has been closed" left the Coyote shown as connected while every level went nowhere. A writer that fails now drops the link, shows the device as disconnected and reconnects about a second later.
- **The Master hears about it:** a level to an output that isn't connected is reported ("level failed: estim-a - not connected (set when it reconnects)"), and an output that drops or comes back mid-session is noted ("estim-a not connected any more …", "estim-a connected again").
- **The shocker on the display:** connected or not, and each pulse with its intensity, time and result (delivered or failed and why).
- **The display shows presses at once:** the session's state reaches it when something happens (within about 0.1 s), not every half second, and a quick tap lights its button box ("PRESSED").
- **The display froze:** an error inside one page's update escaped the event loop and stopped every later update. Each listener's error is now caught and logged once. *Show display* on an open display brings it to the front instead of building a second window.
- **Start "did nothing":** every way a session can't start now says why in the banner, on the Session page and in the Activity log (which checklist item is missing, or the error); a missing chat with the Master is logged too.

## Unreleased — step 2: cards, checks and yes/no answers

- **Cards:** `card:"text"`, the Master's own task. The bridge speaks it, then the rule in its own fixed words, then "Press two when ready.", and waits for B2. Measured by `check:` (still, hold, count, quiet, words, motion) or, without a check, scored by the Master with `judge:pass|miss "reason"`. A measured result stands; judge: never reaches into an earlier phase.
- **Yes/no on B2:** `ask:yesno "question"`: once yes, twice no; three or more presses are unclear and asked once more. While it's open, B2 never counts toward a pause. An answer counts as a check-in. Typing is no longer needed for answers.
- **Microphone confirmation:** confirmed once clear speech is heard (the display asks for "ready" before opening), lost when readings stop. While it isn't, the bridge refuses quiet/words checks and open questions. Every context line says `mic=confirmed` or `mic=unconfirmed`.
- **The display shows what was heard** and what it was used for, the card with its countdown and result, and yes/no questions.
- **The brief:** B1 stays within reach whatever the position or prop; the microphone rule; the new commands.
- **Answers name their question** on the truth: line (`answer (B2): yes to "Did you hold it…"`).
- Fix: a card sent with a game no longer disappears when that game replaces a running game of the same name.

## Unreleased — second test session: step 1 fixes

- **The Powerbox never fired in a session** unless *Allow external control* was on: the session's levels were dropped. A running session now drives its own DG-LAB channels and PiShock mode; nothing else gets through on them, and the permission ends with the session.
- **Failures reach the Master:** a pulse or level that can't happen is in its next log with the reason (`pulse failed: Shocker - not connected`; also `refused`, `no answer (timeout)`, `device error`). Outputs not connected at the start are named in the brief and shown as NOT CONNECTED on the display.
- **Holding B2 for about 9 s stopped the session** (a held button sends nothing, and that counted as lost). It now counts as lost after 120 s.
- **Words:** every word heard counts in a game ("zero zero hold" is three); speech heard with low confidence is logged as unsure and dropped. The safeword stops at any confidence.
- **No pause from a game's last presses:** B2 in the 4 s after a game ends doesn't count towards a burst.
- **A game starts after the line that introduces it,** not while it's still being spoken (Zero ran 4.7 s short).
- **Metronome lateness is allowed for:** the median lag of your presses (up to 0.3 s) shifts the beat window; the window is ±0.2 s.
- **Default check-in prelude** (Session page, Rules): "Diara. Press Button 2." before scheduled check-ins until the Master sets its own. Questions don't use the default.
- **Refresh devices** (Voice page): a headset switched on after the bridge started now shows up; playback also re-reads the list once if the chosen device isn't found.
- **Steady readouts:** the microphone level text no longer jumps around; the Session page shows the graphics memory in use and warns when it's nearly full.

## Unreleased — first real test session: fixes and the Session Display

- **Safety: the bridge's own chat lines could come back as "typed".** While the bridge sent a line to Open WebUI, its check for new messages could read that line before marking it as its own ("participant typed: [bridge] t=00:00:30 …"). A stop message holds the word "continue", so this could have resumed a stop. Lines are now marked as the bridge's before they are sent, and a line starting with `[bridge]` is never taken as typed.
- **Safety: B1 before the session opened did nothing visible, and the next B2 opened the session.** It is now a real stop (sound, the bridge's line, STOPPED). B2 can't skip it; a sentence with "continue" brings it back to "press B2 to open".
- **Session Display, round 2** (the design session's requests): a live counter on the game panel ("presses 7/12"), the last three lines (the two older ones dimmed), and the Master's lines while stopped or paused shown as "shown only" (they were already never spoken). The brief now tells the Master: prepared lines play only when a later `speak` is word for word the same; speak each game's instruction at its start; after a stop, commands and one short line, no prose, no coaching towards "continue".
- **Session Display:** a large, read-only view for the participant, on a second screen or in a window. It shows what to do now, the tone as a word on its colour, the Master's line (also when too long to speak), each button by name with what it does right now, the levels, the next check-in and the microphone. See docs/SESSION.md.
- **Check-ins say what to do:** after the cue and the Master's prelude, the bridge always says "Check-in. Press two." and shows "Check-in: press B2 within 20 s". A prelude like "check in with one word" can no longer mislead.
- **The Master is asked not to think** (`chat_template_kwargs.enable_thinking=false`, Ollama `think=false`; `session.master_thinking` to allow it), and thinking Open WebUI keeps in a reply is never taken as the answer. A thinking model answered late or not at all and loaded the graphics card.
- **Less voice work at the start:** at most 8 `prepare:` lines per reply (the brief asks for 8), one take each during a session.
- **Speech:** `speak` lines up to 20 words are spoken (was 12); several `speak` parts in one reply are all said. Every line, spoken or not, is on the display.
- **Games the hardware can't play are left out** (Pulls without B3/B4, Edge without the civet, Report and Quiet without the microphone).
- **The session clock stops at End**; the Session page shows the Master's whole replies.
- **Bluetooth: Connects by itself** per device (Devices page). An unused, remembered device (e.g. the Opossum) kept retrying and pushed B1/B2 off a 3-device adapter; untick it and it connects only when you press *Reconnect*.
- **Session page lists buttons by name**, colour and connection; the address only when two share a name.
- **Microphone:** a speech-recognition model that was never downloaded (any *Accuracy* but Small) is fetched once, then the microphone starts. It failed with "LocalEntryNotFoundError … outgoing traffic has been disabled".

## Unreleased — choose the microphone

- **Listen with** (Voice page, Microphone): pick the microphone, e.g. your headset's, instead of always the Windows default. Switching restarts only the microphone; the voice model stays loaded. The Activity log says which microphone is listening ("microphone on (…, listening with …)"). With a headset, also pick it under *Sound to* and set *Listening on* to *Headphones*.

## Unreleased — the truth channel

- **The Master's questions:** `ask:"question"`. The command marks a truth-channel question, not its wording. The bridge speaks the Master's prelude and the question; the participant answers aloud or types within 30 s (*Answer window for the Master's questions* on the Session page). The answer goes to the Master on its own `truth:` line and is never graded by a game. With no answer in time, an ordinary check-in follows: B2 within 20 s, or everything stops.
- **The prelude:** `prelude:"phrase"`. It starts every check-in the bridge opens and every question, so they sound the same. It's a voice line, never a trigger: check-ins stay the bridge's own, and a missed one still stops.
- **Check-in results** (opened, answered in N s, missed) now reach the Master on the `truth:` line too, and are `truth` entries in the session log, apart from what was only heard.

## Unreleased — scenes written by AI, Pawprint tilt

- **Write with AI** (Scenes page): describe what you want in your own words. The bridge sends it to a model on your Open WebUI server (the one from Settings → Session; the model can be a different one from the session Master), with a brief of the scene format, this bridge's output and sensor IDs, and which outputs allow external control. It checks the answer like the editor does and sends any problems back for a fix, up to three tries. One scene opens in the editor; several (e.g. "five warm-ups, each a bit different") appear as a list with *Open* and *Save all*.
- **Copy instructions for any AI:** the same brief as text, for Claude, ChatGPT or any other chat; paste the JSON it answers into the editor.
- **In plain words:** under the editor, every step as a readable line ("Opossum / channel A → 30 % over 10 s"), with output names instead of IDs.
- **Pawprint tilt**, computed by the bridge from the angles (*Motion & angles* mode): *Set upright position* stores how it is held; it reports `tilt` when it moves further than *Tilt at* (default 30 angle units) for 0.3 s, and `upright` when it comes back below 70 % of that. Angles wrap around correctly. Scenes: `wait_for` `tilt` / `upright`, and `follow` with `"value": "tilt"` (0–100). OSC: `/bridge/pawprint/<address>/tilted`.
- The Activity log colours and filters session and voice entries.
- **Fix: the voice install stopped at "Record the voice blend"** with `JSONDecodeError: Expecting value: line 1 column 1 (char 0)`. Kokoro prints a plain "Defaulting repo_id" warning on the line the bridge reads its answers from. The speech worker now keeps that channel for its answers only and sends everything else (also from programs it starts) to the error stream; the bridge skips any line that isn't an answer, and an install error now shows the worker's last error lines. The same fix covers starting speech and the microphone in a session. Run the install again: it continues at that step.
- **Fix: the microphone could stay muted after the voice spoke** (speaker mode). Windows may run a timer a clock tick (~15.6 ms) early; the un-mute check then found the quiet time not quite over and never looked again. It now checks again when the time is really up. Found by `test_dictation_mute_resume_words_and_levels` failing in a Windows build.
- **Speak while the voice model loads:** the line is spoken once the model is ready. It used to be dropped after 5 s without a word, with the Voice page saying "not started". The page now says "loading the … voice model" meanwhile, and under *Speak* what happened to the line (waiting, playing on which device, played, or why not). Lines that can't be spoken are also in the Activity log.
- **Sound to** (Voice page): the device the voice plays on, switched without reloading the model. The Activity log says which device plays; an unplugged device falls back to the Windows default with a warning, and "nothing will be heard" is logged if no output opens.
- **Fix: "Write with AI" could leave the model running and hog the graphics card.** It asked for the whole answer at once, with no token limit, and after its time-out the generation kept going on the server (Open WebUI doesn't stop an unstreamed request when the client gives up). Now every model call is limited (`pishock_bridge/model_call.py`): a token limit the model itself obeys (*Answer at most*, default 4096), a time limit for the whole job (*Stop after*, default 120 s) and a *Stop* button. The answer is streamed, so at a limit the bridge hangs up and Open WebUI stops the model. No retry after a stop; a second click while it runs does nothing; the Activity log says what was sent and how it ended; a thinking model that runs out of tokens is reported as such.
- **Scenes from an AI chat** (report of 2026-12-18: four AI-written scenes in a row were refused).
  - **The brief is exact now.** It says that every step is one flat object with `"do"`, shows a right and a wrong example, and gives one example of every step type plus a complete scene. It also settles the open questions: `pattern` null/omitted, the `intensity` key, `"value": "tilt"`, the checked light colours, label-only steps. A test checks that every example in it passes the real checker.
  - **The checker reads what AIs write.** Steps written as `{"set": {...}}`, `{"do": {"type": ...}}`, `{"type": ...}`, `{"log": "text"}` or `{"stop": true}` are rewritten as `{"do": ...}`. Pasted text may have ``` fences, words around the JSON, curly quotes, `{"scenes": [...]}`, a list, or several JSON blocks.
  - **Every problem is listed at once.** A JSON error shows its line, the lines around it, and a ^ under the spot. "No do" says what shape it wanted.
  - **Light colours and speeds are checked.**
  - **Scenes page:**
    - *Paste AI answer* takes the whole answer from the clipboard;
    - *Split* is for several scenes;
    - *Copy for the AI* copies the problems as a fix request;
    - *Save* writes cleaned-up text as standard JSON.

  Write it and the player use the same reader.
- **The session's Master is limited the same way:** every request carries a token limit (Rules → *The Master answers at most*, default 1500), and a reply not finished within 60 s, a cancelled decision or the end of the session stops the generation on the server (`/api/v1/chats/{id}/runs/cancel`; older Open WebUI: `/api/tasks/stop/…`). The Activity log says when.
- **Sessions use four buttons:** B1 stop, B2 response, B3 and B4 pull (the ones with the D-rings). The B6 light is gone from the Session page and the checklist; an older saved light is dropped.
- **Bluetooth check** in the session checklist: the devices a session uses (buttons, civet, each DG-LAB device with an output in use) against *Bluetooth adapter holds* (Rules, default 7; set it to what test cap held). Above it, the row warns and says how many to leave out; it doesn't block.

## Unreleased — the Master's wiring

- **Pulse block in the brief.** The brief now states the pulse output's name and ceiling, the default intensity, the pulse length and the minimum interval, all taken from the real settings. Before, "0.3 s, at most every 10 s" was fixed text.
- **Grammar in the brief.** It lists all eight tones and how each is spoken, `tts` against `speak`, `level:hold` (explicitly no change), and the answer deadline.
- **Late replies.** A reply that arrives after its decision's default is not applied, and the Master's next log says so.
- **Dry run** on the Session page: a scripted Master, no Open WebUI needed.
- **On-screen transcript** of bridge, Master and participant, and a *Send as the participant* box.

## Unreleased — sessions inside the bridge

- **Session page.** Pick a template, check the list the bridge fills in by itself (no typed addresses), press Start. A session drives every output the bridge knows (Powerbox/Coyote, Opossum, PiShock), each with a name, a role (level or pulse) and a ceiling, plus the PawPrints, the civet, the voice and the microphone. See docs/SESSION.md.
- **The Master (Open WebUI).** It is set up on the Settings page: address, API key (encrypted with DPAPI) and model ID. Each session gets its own chat, in a "sessions" folder, named with the start date.
- **The Master is never waited on.** The bridge runs on its own clock and asks at decision points (and at least every 30 s while things happen). Each message holds everything since the last turn, including the results of the Master's previous commands.
- **Games.** The 30-minute template has 12 games, each graded from machine events only. Without the Master, the schedule and the next default game run on.
- **More reply grammar:**
  - levels per output or group (`level:estim=30,vibe=+10`);
  - `game:`, `metronome:`, `countdown:`, `prepare:`, `voice:`.
- **Stop path:**
  - B1 is handled by the bridge itself the moment it arrives, before any session code: levels released, PiShock STOP, audio silenced.
  - The bridge then plays the stop cue and speaks its own out-of-character line.
  - A bug in the session's code stops everything and the loop keeps running.
  - A stalled loop is released by the watchdog within a second.
- **Audio:**
  - a fourth cue, `stop`;
  - `play.stop` (also part of `stop.all`);
  - the best-scored take of a line is played, and *Bad take* re-records it.
- **Voice install fix:** Chatterbox's watermark library needs `pkg_resources`, which setuptools 81 removed (the cause of "'NoneType' object is not callable"). The install now pins `setuptools<81` and falls back to a no-op watermark. The worker runs from a stable copy, not the .exe's temporary folder.
- The separate relay program is gone; its state machine, grammar and Open WebUI client live in `pishock_bridge/session/`.

## Unreleased — voice, metronome and microphone

- **Voice page with one-click install.** Chatterbox (a voice that sounds angry, warm or teasing as the tone asks), Whisper (dictation) and Kokoro (to record the approved voice blend) go into a private folder. It uses the CUDA build on an NVIDIA card. After the install it runs offline. *Repair* and *Remove* are on the same page. See docs/PLAY.md.
- **Speech** (`play.speak`):
  - Lines play in order.
  - Every line is kept once made, so it plays at once next time.
  - `play.prepare` makes lines ahead of time, with several takes each so repeats don't sound copied. Live lines go first.
- **Voices.** Several voices, each from a short recording; switch them per session or per line (`play.voice`).
- **Graphics memory.** Chatterbox uses the graphics card only when enough memory is free, and moves to the processor by itself if the card fills up.
- **Cues, metronome and countdown:**
  - three cue sounds (`checkin`, `tick`, `count`); a cue cuts off a line that is playing;
  - an even metronome that plays under speech (`play.metronome`);
  - countdowns in the voice (`play.countdown`).
- **Microphone:**
  - dictation of everything said (`hear.text`);
  - the three game words (`hear.close`, `hear.zero`, `hear.hold`);
  - loudness (`hear.level`).
  - With the PC speaker the microphone is muted while the bridge plays. With headphones it is never muted (`play.output`).
- **Safety.** Audio never holds up the devices. It runs on its own thread, every failure is logged and becomes silence, and `stop.all` doesn't touch it. Everything is off until turned on.
- `python -m pishock_bridge.play audition | check | install | make-reference | make-cues`.

## Unreleased — fixes from the hardware tests

- **Pawprint presses are exact now.**
  - The new default *Presses: Exact* lets the button report each press and release itself (trigger mode). In the hardware tests that caught 20 of 20 quick taps; the old raw readout caught 12 of 20.
  - *Motion & angles* keeps the old raw mode, for the angle readout and scenes that follow acceleration.
  - Motion events work in both modes.
  - Handled automatically: the phantom press a button reports after a mode change, and the split a command causes while a button is held.
- **Pawprint heartbeat.**
  - `pawprint.heartbeat` (only if asked) about once a second while a button answers. In Exact mode it comes from a ping that re-sends the same mode, skipped while the button is held.
  - `pawprint.link` reports a button that has gone silent.
  - `pawprint.status` is now sent only when the battery changes.
- **PiShock STOP on request.**
  - New API requests `pishock.stop` (one shocker or all; needs no *Allow external control*) and `stop.all`, and OSC `/bridge/stop`.
  - **Release all external** now also sends a STOP to every shocker. The hardware test showed a STOP cuts a running pulse.
  - Nothing sends a STOP on its own.

## 0.5.0 — 2026-12-15

### A hub, not only an Intiface bridge
- The bridge core now owns the devices, settings and live state (`pishock_bridge/hub/`). The window is one client of it; Intiface, the WebSocket API, OSC and the scene player are control sources.
- **Several sources per output:** each output follows the highest level any source holds (Intiface, each API client, OSC, a scene). For PiShock this goes through a mixer in front of the existing controller, so all PiShock rules are unchanged (max shock, durations, cooldowns, 0.8 s spacing, one shock command per trigger, no automatic STOP).
- **Allow external control** per output (new Control page), separate from *Expose* for Intiface; off by default. Turning it off drops external levels at once.
- **WebSocket API** (`ws://127.0.0.1:54830`, token): list devices, `output.set`, `output.pulse`, `output.pattern` (temporary DG-LAB waveform), `output.release`, `sensor.light`, `scene.*`, `patterns.list`, `emit`, and event subscriptions. A client's levels and waveform choices are released when it disconnects. Held PiShock vibration keeps repeating only while the client stays connected. See docs/API.md.
- **HTTP** (`http://127.0.0.1:54831`, same token as `Authorization: Bearer …`): `GET /v1/status`, `POST /v1/<type>` with the same request types as the WebSocket API, for Streamer.bot, Home Assistant, curl and similar. Levels follow the OSC/HTTP hold time; a PiShock vibration set over HTTP repeats only during it.
- **OSC** (UDP 9420 in, 9421 out): `/bridge/pishock/…`, `/bridge/dglab/…`, pulses, waveforms, scenes, signals, Pawprint light, and VRChat `/avatar/parameters/<Name>` mapped to outputs. Pawprint and scene events are sent back. Optional hold time.
- API and OSC listen on this PC only unless *Allow other computers on my network* is on.
- **Scene player:** JSON scenes with set, ramp, pulse, pattern, release, wait (fixed or random), wait_for (Pawprint press/release/single/double/long/motion/still, Civet squeeze/relax/pressure above or below, or a named signal, with timeout and else-branch), follow (a sensor steering an output), zero, goto (with repeat count), random, light, emit, log and stop.
- **Scene editor** on the Scenes page: new, edit, duplicate, delete; checks the scene as you type, including whether its outputs allow external control; *Insert step* templates and *Insert ID* lists; *Save & play*. Output permissions are checked before a scene starts; its levels and waveform changes are undone when it ends. See docs/SCENES.md.
- **Headless mode:** `python main.py --headless [--pishock] [--play <scene>] [--quiet]`.
- New **Connect to PiShock when the app starts** option (Settings).

### DG-LAB Pawprint button sensor (PPS)
- Recognised when scanning (`47L120300`, V1.1; `47L120100` is V1.0 firmware and should be updated in the DG-LAB app first), paired and remembered like the controllers.
- Runs in raw sensor mode (the required 50 command is sent first), decodes the 100 ms reports (button, acceleration, X/Y/Z angle, external voltage) and battery, and turns them into press/release/motion events.
- Dashboard tile: button, motion, battery, live acceleration and angle, and the shoulder-light colour.
- **Gestures:** single, double (second press within 0.4 s) and long press (time adjustable, default 0.8 s). Motion sensitivity (Low/Medium/High) and long-press time are set on the tile and apply without reconnecting.

### DG-LAB Civet edging sensor
- Recognised when scanning (`47L124000`), paired and remembered like the others. Starts the 100 ms pressure reports after subscribing, decodes kPa (checked against the protocol's examples) and reads the battery every minute where the connection allows.
- **Clench detection that survives pressure loss and position changes** (`civet_detect.py`; the protocol itself has no trigger modes):
  - **Guided calibration:** relax, then clench and release three times. Learns resting level, clench strength and noise. Refuses a clench it can't tell from noise, and tolerates the pressure falling during calibration.
  - **Level** relative to a moving **baseline**, in % of the calibrated clench. The baseline follows falling pressure quickly and small rises slowly, is frozen while clenching and briefly after, and takes a steady plateau as the new resting point.
  - **Adapts** to clenches getting weaker as the pressure drops, but never below 35 % of the calibrated strength, and the trigger never comes closer to the noise than 4×.
  - Spikes under 0.2 s are ignored; a "clench" held steady over 45 s is treated as a shifted zone. A *Calibrate again* warning comes when the signal has faded too far.
  - Sensitivity Low/Medium/High (clench starts at 65/50/35 %); without calibration the fixed *Squeeze at* kPa level applies.
- **Prolonged test:** clench prompts at random moments over 5–180 minutes; the recording is replayed with every sensitivity × adapt setting, the results are shown side by side, and the best is offered (*Use recommended*).
- **Idle leak test:** records an inflated, untouched Civet for 2 minutes to 24 hours and reports the drop, the rate at the start and end (does it slow down?) and any sudden jumps (touched). The rate is shown next to the live drift.
- Recordings (CSV) go to `civet_logs`; `python -m pishock_bridge.civet_tune <file>` replays one.
- Events: `civet.pressure` (kPa, level, baseline), `civet.squeeze`, `civet.relax`, `civet.status` (battery, recalibrate, baseline shift), `civet.calibrate` / `civet.test` / `civet.leak` (prompts and results). API `sensor.calibrate`, `sensor.test`, `sensor.settings`, `sensor.zero`; OSC `/bridge/civet/<addr>/level` and `/prompt`, `/bridge/sensor/calibrate/<addr>`; scene steps `calibrate`, `zero`, `wait_for` `level`, `follow` with `"value": "level"`.
- Dashboard tile: kPa, level, squeeze state, battery, a 15-second graph with baseline and trigger lines, calibration/strength/drift/leak line, sensitivity, adapt switch, and the three guided dialogs.

### DG-LAB Coyote 2.0 output
- The Coyote 2.0 is now a two-channel output like the 3.0: Intiface devices, waveforms (official Coyote waveforms included), *Strength at 100 %* (app units; the device value is ×7, capped at 2047), external control and scenes.
- Per DG-LAB's protocol: strength on PWM_AB2 when it changes, one [X, Y, Z] pulse set per channel every 100 ms (pulse width from the waveform's four 25 ms slots, 100 % = 100 µs; X/Y from the frequency with DG-LAB's recommended split), 3-byte values little-endian.
- DG-LAB's English and Chinese tables disagree about A/B; the bridge follows the Chinese original, and a *Swap A/B* switch on the device's Dashboard card reverses it.
- The Windows paired-device fallback now also finds the Coyote 2.0's own GATT service.

### Fixes
- A DG-LAB output writer that starts (first connection, or after a reconnect) now picks up the levels its sources still hold, instead of starting at 0.
- After a lost Bluetooth link only Intiface input is cleared (its session re-sends); levels held by a connected API client, OSC or a playing scene resume. *Reconnect*, *Forget*, pairing and closing the app still clear everything.
- A scene reports "stopped" only after its levels have been released (before, a status check right at the end could still see its output on).
- Pawprint gestures: a second press that comes after the double-press window still reports the first press as a single.
- **Found on real hardware:** a Pawprint V1.1 on Windows refuses acknowledged writes ("Write Not Permitted"). Pawprint, Civet and the controller output driver now pick the write mode from the device's GATT properties, and switch to write-without-response if a write is refused.

### Interface
- New **Control** page (permissions, API, HTTP, OSC, network) and **Scenes** page with editor; the Activity log has an *API · OSC · Scenes* filter.

### Tests
- 199 automated tests (was 152): the WebSocket and HTTP APIs end to end, OSC in and out over UDP, scenes with Pawprint/Civet waits, gestures, follow, timeouts and signals, simulated two-hour Civet sessions (pressure loss, position shifts, spikes) and its calibration, prolonged and leak tests, the Pawprint, Civet and Coyote 2.0 protocols (Coyote 2.0 and Pawprint also through the Bluetooth manager), external-only channels, the mixer, and GUI tests for the new pages, the scene editor and the sensor tiles.

## 0.4.0 — 2026-11-25

### Waveforms, in the style of the DG-LAB app
- Gold-on-black theme like the DG-LAB app.
- New Waveforms page: channel dials (Coyote shows the current strength in device units and the maximum, adjusted with −/+), gold Channel A/B tabs, a tile library and an editor for the selected channel.
- All official DG-LAB waveforms from DG-LAB's own `dglab-kit-python` (GPL-3.0; data kept in `dglab_official.py` with attribution): 24 Coyote (挤压, 气泡, …, 呼吸, 潮汐, 连击, …, 挑逗1, 挑逗2) and 20 Opossum. They play at their native 100 ms timing, and on the Coyote with their own per-25 ms frequencies. Tests check that every Coyote waveform is reproduced byte-for-byte.
- Coyote packets now carry per-slot frequency codes (same 4-byte field as before), used by official waveforms and by Custom steps with their own frequencies.
- New step editor replaces the point editor: paint bars by clicking or dragging (right-drag paints zero), with a frequency lane on the Coyote; 2–100 steps (was 32); Hold/Ramp/Smooth between steps; Clear; text editing.
- "Customize" turns any waveform into editable steps; official ones keep their exact timing and frequencies.
- Preview shows the real 25 ms slots, plus the frequency lane when relevant. Dashboard quick selector lists the official waveforms by name.

### Settings and Intiface
- New **Settings** page in the sidebar: PiShock timing & limits (moved from the PiShock page) with −/+ steppers and *Reset to defaults*, the theme switch (moved from the sidebar footer), and the settings/log folder.
- Defaults: vibration 2 s (was 1.6), beep 2 s (was 1.2), beep cooldown 2 s (was 4). Saved settings are not changed automatically.
- Every timing value may be 0. Duration 0 or max shock 0 % means "not sent" (logged); max duration 0 means no extra cap; trigger 0 % fires on any non-zero input but never on release. Durations up to 15 s (PiShock's maximum), cooldowns up to 10 min, input grace up to 5 s.
- **Shows as**: each virtual device (PiShock mode or DG-LAB channel) can present itself as any single-vibrator Lovense model Intiface knows (Hush, Lush, Domi, Ambi, Ferri, Diamo, Calor, Tenera, Mission, Gush). Changing it re-registers just that device; its address stays the same.

### Tests
- 152 automated tests (was 114): official-waveform byte checks, per-step frequencies, zero rules, model re-registration, and new GUI tests for the library, Customize, step painting, dials, Shows as and Settings.


## 0.3.0 — 2026-11-25

### Interface overhaul
- New window: dark and light themes, a sidebar with six pages (Dashboard, PiShock, DG-LAB devices, Waveforms, Intiface, Activity log), status pills in the header (PiShock, Intiface registrations, DG-LAB connections), and a dismissible error banner instead of the "Last error" line.
- Dashboard: per-shocker output tiles (expose switch, Intiface registration state, last command) and per-channel DG-LAB tiles (expose switch, mini waveform with live playhead, quick pattern selector, live level, stream state); recent activity; first-run checklist.
- PiShock page: inline "add by ID" form (replaces pop-up dialogs), show/hide API key, saved-key badge, timing settings grouped with hover help, red highlighting for invalid values, and an "Unsaved changes" marker.
- DG-LAB devices page: tables for remembered and discovered controllers, rename, scan progress, and scan comparison folded into a troubleshooting section.
- Waveforms page: larger editor with axes, a filled curve, hover/drag value readout and a smooth playhead; A and B side by side per controller with a device selector.
- Intiface page: connection test, setup checklist and a live table of every virtual device (copyable).
- Activity log: colour-coded and filterable.
- Crisp text on high-DPI Windows displays; theme and window size are remembered; the mouse wheel scrolls whichever area is under the pointer.
- Code split into `pishock_bridge/ui/` (theme, widgets, waveform canvas, one module per page). `gui.py` remains the entry point.

### Fixes
- **Toggles were silently not applied** when any timing field held a half-typed or invalid value: every toggle re-validated the whole form. Toggles now save and apply on their own.
- **A slow or failed PiShock acknowledgement disconnected the Intiface device** (the exception ended the virtual device session, so it vanished and re-registered). It is now reported ("PiShock command failed (…)") and the session continues. Still no retry and no STOP.
- Vibration publish failures were lost inside a background task; they are now logged and shown on the Dashboard.
- While PiShock was unreachable, connection-loss cleanup ran and logged every 4 s; it now runs only after a real disconnect, and retries back off from 4 s to 30 s. HTTP 401/403 now say to check username and API key.
- DG-LAB writer: notification subscription can no longer block output (4 s timeout, non-fatal); a hung GATT write is reported after 3 s instead of waiting forever. These are likely contributors to the intermittent Coyote "waiting for first BLE write" state (not verified on hardware).
- **Opossum intensity was applied twice** (B3 level and the pattern slots were both scaled by the Intiface level, giving a squared response). The level is now applied once, as on the Coyote.
- When a DG-LAB channel's Intiface connection ended, the last level kept streaming indefinitely. Buffered input is now cleared to 0 (as on the PiShock side). Un-exposing a channel lets one zero-level frame go out before its writer stops.
- Bluetooth links are now closed cleanly when the app exits (they were abandoned with the process). This may help controllers that needed a reset before they would reconnect (not verified on hardware).
- A failed first pairing no longer leaves a phantom "remembered" device retrying in the background.
- A corrupt `settings.json` is kept as `settings.invalid-<date>.json` instead of being overwritten by defaults on the next save.
- WAV import works even if the `soundfile` library cannot load (standard-library fallback).
- The DPAPI error code is now reported correctly; the HTTP User-Agent reports the real version.
- Errors from "Test beep" / "Test vibration" are now logged.

### Tests
- 114 automated tests: the original 93 (two Opossum expectations updated for the scaling fix), 15 regression tests for the fixes above, and 6 GUI smoke tests (`tests/test_gui_smoke.py`, which replaces the old manual `gui_v024_smoke.py` script).
- Developed and tested on Linux with headless stand-ins for Tk and `websockets`, because neither was installable there. `build_windows.bat` re-runs everything with the real libraries. Not verified on a real screen or real hardware.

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
