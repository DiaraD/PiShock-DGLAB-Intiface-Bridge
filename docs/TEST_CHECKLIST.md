# Full test checklist (v0.5.0)

Everything below has passed the automated tests with stand-in devices. None of it has run on real hardware yet. Work through the sections that match what you own, and note anything marked **Report** — those are the points only real hardware can settle.

**Safety first:** do every output test **off-body** (electrodes not attached, vibrator in hand) until the behaviour matches what you expect. Keep *Release all external* (Control page) and the hardware's own power button within reach.

## 0. Build

- [ ] Run `build_windows.bat`. All tests should pass with the real libraries (the count keeps growing; any failure is worth reporting); the EXE appears in `dist\`.
- [ ] Start the EXE. All pages open (Dashboard, PiShock, DG-LAB devices, Waveforms, Intiface, Control, Scenes, Activity log, Settings) in both themes without errors.

## 1. Nothing old broke

- [ ] Intiface: *Test connection* on the Intiface page succeeds.
- [ ] PiShock: connect, *Test beep*, expose an output, drive it from your usual Intiface app. Vibration stops shortly after the app stops sending; a shock sends exactly one command.
- [ ] Opossum / Coyote 3.0: reconnect by themselves, channels expose to Intiface, waveforms play as in 0.4.0.
- [ ] *Connect to PiShock when the app starts* (Settings): restart the app; PiShock connects by itself.

## 2. Coyote 2.0 (off-body first)

- [ ] Scan finds it as *Coyote 2.0 (e-stim)*; *Remember & connect* works; it shows two channel tiles on the Dashboard.
- [ ] Set *Strength at 100 %* low (e.g. 10). Expose channel A and drive it gently from Intiface. **Report:** does anything come out at all? If yes, from which socket?
- [ ] If A plays on the B socket: turn on *Swap A/B* on its card and confirm it is now right. **Report** which setting was correct.
- [ ] Compare the strength with the DG-LAB app: at level 100 % and *Strength at 100 %* = N, the felt strength should match N in the DG-LAB app. **Report** if it is far off (that would point to a byte-order problem).
- [ ] Try *Steady*, *Pulse* and one official waveform (e.g. 潮汐 Tide). **Report** if they feel wrong compared to the DG-LAB app.
- [ ] Set the level to 0: output stops within about 0.1 s.

## 3. Pawprint

- [ ] Scan finds it (`47L120300`); pair it. Its Dashboard tile shows *Released* and the battery.
- [ ] Press and hold: *● Pressed*; release: *○ Released*.
- [ ] Single, double and long press show briefly as "single/double/long press" on the tile. Try changing the long-press time and motion sensitivity; they apply at once.
- [ ] Shake it: *Moving*. In *Motion & angles* mode the bar and angle numbers move too.
- [ ] Tilt (*Motion & angles* mode): hold it upright, press *Set upright position*, then tilt it: the tile shows *Tilted (…)* and back *Upright*. **Report** the numbers you see for a small and a large tilt, so the default *Tilt at* (30) can be tuned.
- [ ] *Light* drop-down changes the shoulder light.
- [ ] Switch it off: the tile goes offline; switch on: it reconnects by itself.

## 4. Civet

- [ ] Scan finds it (`47L124000`; press power five times if not); pair it.
- [ ] With nothing applied, click *Zero*: reading goes to about 0 kPa.
- [ ] Squeeze: kPa rises and the graph moves.
- [ ] **Idle leak test** (not worn): inflate it as usual, lay it down untouched, *Idle leak test…* → 60 minutes (or longer; *Stop early* keeps the results after 2 minutes). **Report** the numbers it shows; they tell us how fast it loses pressure by itself.
- [ ] **Calibrate…**: follow the prompts (relax, then clench and release three times). It should say *Calibrated* with your clench size. If it refuses, **report** the message.
- [ ] After calibrating: the tile shows *Level %*; a clench shows *Squeeze*, relaxing *Relaxed*. The dashed lines on the graph are the baseline and the trigger level; the baseline should drift down slowly with the pressure.
- [ ] **Prolonged test…** → 30 minutes: clench only when asked. Afterwards look at the table; **report** it (or send the recording from `civet_logs`), and try *Use recommended*.
- [ ] Over a longer session: does the tile ever say *Calibrate again*? Does detection stay reliable as the pressure falls? **Report** roughly when it started to miss clenches, if it did.
- [ ] **Report** whether the battery shows (it depends on whether Windows lets the bridge read it).

## 5. External control (Control page)

- [ ] Every output has *Allow external control* off. Turn it on for one DG-LAB channel only.
- [ ] WebSocket API on → the chip says *Listening*. Run `python examples/api_client.py --token <token> --output <id>`: the channel ramps up and down, and Pawprint/Civet events print.
- [ ] Close the client: the level drops to 0.
- [ ] Try an output that is **not** allowed: the request is refused with a clear message.
- [ ] HTTP on → *Copy curl example* → run both commands in a terminal: status JSON, then a pulse.
- [ ] OSC on: send `/bridge/dglab/<address>/A 0.5` from any OSC tool (or VRChat via the avatar map): the level follows. Turn on an OSC monitor at port 9421: Pawprint/Civet events arrive.
- [ ] *Release all external* drops everything that came from the API, HTTP, OSC or a scene.
- [ ] Turn *Allow external control* off while a level is held: it drops at once.

## 6. Scenes

- [ ] Scenes page → *Add examples* → *Edit* one: the editor shows it and says which outputs still need permission.
- [ ] Replace the example IDs using *Insert ID*, save: it says *ready to play*. *Save & play*: the Now playing card follows the steps.
- [ ] *Stop* ends it and its levels drop.
- [ ] With the Pawprint: the *Press the paw* example waits for presses and blinks the light.
- [ ] With the Civet (calibrated): build a scene from *follow sensor* with `"value": "level"` (insert the Civet ID) and check the output follows your clench, then try *wait for squeeze*.
- [ ] A broken scene (delete a bracket) shows the JSON error and its line number, and cannot be saved.
- [ ] *Write with AI*: describe a scene in plain words and press *Write it* (needs Open WebUI from Settings → Session). Check the step list *in plain words*, then save. Try asking for several at once ("three warm-ups, each different"): *Save all*. **Report** which model you used and whether it needed fixes.
- [ ] *Copy instructions for any AI*: paste into Claude or ChatGPT, paste its answer into the editor: it should check as *ready to play*.
- [ ] Ask an AI chat for a scene, copy its whole answer (fences and all) and press *Paste AI answer*: it opens as clean JSON. Break it (delete a comma): the check shows the line with a ^; *Copy for the AI*, paste into the chat, paste its fix back. Ask for three scenes at once and paste: a list with *Save all*.
- [ ] *Write it* with your Qwen, and watch the graphics card (Task Manager → Performance → GPU): press *Stop* while it is writing; within a few seconds the card goes idle and Qwen still answers in Open WebUI. Then set *Stop after* to 15 s and write again: it stops by itself and the card goes idle. The Activity log shows what was sent and how it ended.

## 7. Headless

- [ ] From a terminal in the source folder: `python main.py --headless --play example-warm-up` (after fixing its IDs). Devices connect, the scene plays, Ctrl+C stops cleanly.

## 8. Voice and session setup

- [ ] Session page: before opening, press **B1**: the stop sound and "Stopped. Everything is off." play and the session shows STOPPED. Press B2: nothing opens. Type a sentence with "continue": "Ready again". Press B2: it opens.
- [ ] *Session display* → *A window*, then *Show display*: the big view opens. Start a dry run: it shows "Press B2 when you are ready", then the game and its instruction, the tone as a word, the line, your buttons by name with what each does, the levels. At a check-in it flashes "CHECK-IN, press B2 now"; you hear the prelude, then "Check-in. Press two." Hold B2: its box turns white ("HELD DOWN"). End: it closes a few seconds later.
- [ ] With a second screen: *Session display* → *Auto*: the display fills the second screen.
- [ ] Devices page: select the Opossum, untick *Connects by itself*: it shows "on Reconnect only" and stops retrying; *Reconnect* still connects it.
- [ ] Voice page: *Accuracy* → *Medium*, microphone on: the Activity log says it downloads the model once, then "microphone on".

- [ ] Voice page, speech switched on: the line under the switch says *loading the … voice model*; press *Speak* right away. Under *Speak* it says it is waiting, then plays the line once the model is ready.
- [ ] *Listen with* (Microphone card): pick your headset's microphone, switch the microphone on and speak. The *Level* bar moves, *Heard* shows your words, and the Activity log says "listening with" your headset. Switch back to *Windows default microphone*: it changes without reloading the voice.
- [ ] *Sound to*: pick your headset; *Speak* plays there (no model reload). Back to *Windows default device*. The Activity log names the device each time.
- [ ] Session page: four buttons (B1 stop, B2 response, B3/B4 pull), no light. The checklist's *Bluetooth* row counts 7 devices with everything in use. Set *Bluetooth adapter holds* to 6: the row turns red and says to leave 1 out; set B4 to — and it turns green. Put both back.

### Fixes from the second test session

- [ ] Session page, *Allow external control* **off** for the Powerbox: start a session; when the Master sets a level, the Powerbox runs it. After End, a level from elsewhere doesn't get through.
- [ ] Start a session with the PiShock off: the display shows it NOT CONNECTED; when the Master pulses, its next message says `pulse failed: … - not connected`.
- [ ] Hold B2 for 20 s during a session: nothing stops (before, ~9 s stopped it).
- [ ] In a Zero game, say "zero zero hold": three words counted (the Session page shows "said zero" etc.).
- [ ] Right after a game, press B2 a few times quickly: no pause.
- [ ] When the Master says a line and starts a game in the same reply, the game's clock starts after the line ends.
- [ ] Metronome: press on the beat as you hear it; the hits count (the log's `delay_ms` shows the lag that was allowed for).
- [ ] Session page, Rules, *Default check-in prelude*: a scheduled check-in says it before "Check-in. Press two.", until the Master sets its own.
- [ ] Switch your headset on after the bridge has started; Voice page, *Refresh devices*: it appears under *Sound to* and *Listen with*.
- [ ] The Session page shows *Graphics memory … GB*; with Chatterbox and the AI model loaded, check it stays below "nearly full".

### Cards and yes/no answers (step 2)

- [ ] Before opening, with the microphone on, say "ready": the display says "Microphone OK." With it off, the display says "Microphone not confirmed: answer on B2".
- [ ] Dry run: when the Master asks "Are you doing okay?", press B2 once: the display shows the question with "B2 once = YES, twice = NO", and the Session page's Master message has `answer (B2): yes to "Are you doing okay?"`. Again with two presses: no. Three quick presses: "Unclear…" and it asks once more. No pause in any of these.
- [ ] Dry run: the card "Hands flat on your thighs. Stay still." is spoken, then "Don't press B2 for 20 seconds.", then "Press two when ready." The display flashes PRESS B2 WHEN READY. Press B2, then keep off it: the display counts down and shows CARD: PASS. Next time, press during the count: CARD: MISS at once.
- [ ] B1 during a card: everything stops, and the card is withdrawn.
- [ ] Say something while a card or question is not open: *Heard:* on the display shows your words and "to the Master".

## What to send back

For anything that failed: what you did, what happened, and the matching lines from the Activity log (*Copy* button, or `bridge.log` via *Settings → Open folder*). The log never contains your API key or token.

### After the first hosted session (Round 1, about 10 minutes)

- [ ] Start, then press B2 at once: the session opens, and the Master's first line comes a few seconds later, once.
- [ ] After a game, the Master says something about the result. **Report** if a line shows on the screen but isn't heard, with what the Session page says after *Voice:*.
- [ ] Zero: the voice counts to "Zero", the screen shows the same number, and a press on "Zero" passes.
- [ ] Press B2 while the rules are still being read: they stop, and the game starts.
- [ ] Session page during a session: outputs and limits are above the checklist, and every Rules label is readable.
- [ ] No game is cut off by another one: each ends with a result. The log then says "game … waits: … finishes first".

### Stories (about 20 minutes, in one go)

- [ ] *Stories → Toys*: set where each output sits; outputs you don't use to *not used*.
- [ ] *Get ready → Measure all*: follow the voice. Parts you can't do now: hold B2 for two seconds.
- [ ] PiShock page → *Max shock*: set it, then *Get ready → Zaps that sting → Only this*. The number shown is now what is sent.
- [ ] In bed, everything connected, no play: roll around for two minutes and look at the DG-LAB page. Nothing should drop.
- [ ] *Stories → Strengths*: change a number, press *Try*, feel it. Each output, and one zap.
- [ ] During *Test round*, press B2 once while something runs: everything goes off and climbs back lower.
- [ ] During *Test round*, press B2 three times: everything goes off and it ends gently.
- [ ] *Story → Test round → Start*: do what it says, but once let your hands come down when they should stay up.
- [ ] *Copy the report* and paste it into the chat, with anything that felt off.

### Bluetooth load (about 15 minutes)

- [ ] Civet off and the DG-LAB app closed. Connect B1 to B4, the Coyote and the Opossum.
- [ ] In bed, in the real positions: *Story → Test round → Start*, or a story of your own. B1 held stops it, lying down too.
- [ ] If something drops: let the story go on, don't restart the bridge.
- [ ] *Copy the report* right afterwards and paste it into the chat, also when nothing dropped.
