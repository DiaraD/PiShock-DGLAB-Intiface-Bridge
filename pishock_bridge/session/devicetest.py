"""The six-minute device test: is what the scenes will rely on really there?

No play, no Master, nothing worn. The bridge says what to do, listens to the devices and shows a result per
part. Diara decided (2026-12-22) that nothing is written for a scene before it is proven here. Order agreed
with the Master: the voice first, then a zap during a sentence, because everything else relies on the voice.

* Outputs are live but weak: at most LEVEL percent, never above the ceiling set on the Session page.
* B1 and B2 run in movement mode (angle and movement, ten readings a second) for the test only; the saved mode
  comes back after it. In that mode a touch can count as a press, so B1 held for STOP_HOLD_S stops the test.
* Each part stands alone and can be repeated. A part whose device is missing is skipped and says so.
"""
from __future__ import annotations

import statistics
import time

from ..models import config_directory
from .live import SOURCE, PartsRun, angle_gap

LEVEL = 30                  # percent, for vibration
ESTIM_LEVEL = 5             # percent: only to see that it is sent
ZAP_LEVEL, ZAP_S = 10, 0.3
LOWERED = 30                # angle units a hand must move to count as lowered

PARTS = (("voice", "Voice"), ("zap", "Zap during a sentence"), ("hands", "Hands"), ("press", "Brief presses"),
         ("tug", "Tugging"), ("vibe", "Tip, base and voice as vibration"), ("estim", "E-stim is sent"),
         ("mic", "Microphone"))
MEANS = {   # what a result decides for the scenes: (passed, failed)
    "voice": ("Scenes can rely on every line being heard.", "Lines get lost: fix this before anything else."),
    "zap": ("A zap can hide inside a sentence.", "Zaps must wait for the gap between two lines."),
    "hands": ("Hands up, and choosing by lowering a hand, both work.",
              "Hands can't carry a scene yet. The detail says which movement was missed."),
    "press": ("Brief presses can be used as answers.", "Answers need a longer hold, or the button more resistance."),
    "tug": ("Tugging on the cuffs can be part of a scene.", "Tugging isn't noticed reliably yet."),
    "vibe": ("Tip and base are known, and a voice can be felt.", "Not ready yet. The detail says which half."),
    "estim": ("E-stim commands reach the device.", "E-stim commands don't reach the device."),
    "mic": ("Speech and loudness are both noticed.", "Don't build on the microphone yet."),
}


def results_path():
    return config_directory() / "device_test.json"


class DeviceTest(PartsRun):
    topic = "session.test"
    name = "device test"
    PARTS, MEANS = PARTS, MEANS
    FINISHED = "The test is finished. The results are on the screen."

    @staticmethod
    def path():
        return results_path()

    # ------------------------------------------------------------ the parts
    def _part_voice(self) -> None:
        self.say("This is the device test. Nothing is worn. Hold button one in your left hand and button two in "
                 "your right hand. To stop, hold button one.")
        lines = ("Press button two when you have heard this sentence to the word apple.",
                 "Press button two again when you have heard this longer sentence all the way to the word window.",
                 "This is the last one, so press button two when you hear the word finished.")
        heard, lost = 0, []
        for index, line in enumerate(lines, 1):
            _id, outcome = self.say(line)
            if outcome != "played":
                lost.append(f"line {index} {outcome}")
            heard += bool(self.answer())
        ok = heard == len(lines) and not lost
        self._result("voice", "pass" if ok else "fail",
                     f"{heard} of {len(lines)} confirmed" + (f"; {', '.join(lost)}" if lost else "; none cut off"),
                     confirmed=heard)

    def _part_zap(self) -> None:
        output = next((o for o in self.outputs("pishock") if o.role == "pulse"), None)
        if output is None or not self.hub.output_connected(output.id):
            return self._result("zap", "skipped", "PiShock not set up or not connected")
        self.say("Next, two zaps are sent. The first one comes during the next sentence.")
        speech, _ = self.say("Keep listening to this sentence, because the zap is sent somewhere in the middle, and "
                             "the sentence should still go on until it reaches the word river.", wait=False)
        self.pump(lambda: speech in self._speaking or speech in self._spoken, 45.0)
        self.wait(2.0)
        sent = [self._zap(output, ZAP_LEVEL, ZAP_S)]
        outcome = self.outcome(speech) if speech is not None else "audio off"
        heard = self.yes("Did you hear the word river? One press for yes, two presses for no.")
        self.wait(max(0.0, float(output.gap_s) - 5))
        sent.append(self._zap(output, ZAP_LEVEL, ZAP_S))
        problems = [w for w in sent if w]
        ok = not problems and outcome == "played" and heard is True
        self._result("zap", "pass" if ok else "fail",
                     f"{2 - len(problems)} of 2 zaps sent" + (f" ({'; '.join(problems)})" if problems else "")
                     + f"; the sentence was {outcome}" + ("" if heard else ", its end not confirmed"),
                     sent=2 - len(problems))

    def _phase(self, text: str, seconds: float, settle: float = 1.0) -> dict:
        """Say what to do, let it settle, then collect both hands' readings."""
        self.say(text)
        self.wait(settle)
        since = time.monotonic()
        self.wait(seconds)
        return {b: [r for r in rows if r[0] >= since] for b, rows in self.readings.items()}

    def _part_hands(self) -> None:
        since = time.monotonic()
        if not self.pump(lambda: all(any(r[0] >= since for r in rows) for rows in self.readings.values()), 5.0):
            quiet = [b for b, rows in self.readings.items() if not any(r[0] >= since for r in rows)]
            return self._result("hands", "fail", f"no movement data from {' and '.join(quiet)}")
        still = self._phase("Raise both hands above your head and keep them still.", 8, settle=2.5)
        shake = self._phase("Keep them up and shake both hands.", 4)
        again = self._phase("Hold them still again.", 4, settle=2.0)
        left = self._phase("Lower only your left hand, to your side.", 3, settle=2.0)
        self._phase("Raise it again.", 1.5, settle=1.5)
        right = self._phase("Lower only your right hand, to your side.", 3, settle=2.0)
        self.say("Good. Rest both hands.")
        for rows in (still, shake, again, left, right):
            if any(len(r) < 3 for r in rows.values()):
                return self._result("hands", "fail", "the movement data stopped during the test")
        up = {b: tuple(round(statistics.median(r[1][i] for r in again[b])) for i in range(3)) for b in again}

        def moved(rows, button):
            return round(statistics.median(angle_gap(r[1], up[button]) for r in rows[button]))

        def motion(rows, button):
            return statistics.mean(r[2] for r in rows[button])
        drift = max(moved(still, "B1"), moved(still, "B2"))
        rest, wild = max(motion(still, b) for b in up), min(motion(shake, b) for b in up)
        lefts, rights = (moved(left, "B1"), moved(left, "B2")), (moved(right, "B1"), moved(right, "B2"))
        faults = []
        if drift >= LOWERED:
            faults.append("still hands look lowered")
        if wild < rest * 2 or wild - rest < 5:
            faults.append("shaking looks like holding still")
        for name, (own, other) in (("left", lefts), ("right", rights[::-1])):
            if own < LOWERED:
                faults.append(f"lowering the {name} hand not noticed")
            elif other >= own * 0.7:
                faults.append(f"can't tell that it was the {name} hand")
        self._result("hands", "fail" if faults else "pass",
                     "; ".join(faults) or "still, shaking, left and right were all told apart",
                     drift=drift, motion_still=round(rest), motion_shake=round(wild), left=list(lefts),
                     right=list(rights))

    def _part_press(self) -> None:
        self.say("When I say now, press button two briefly, three times, with a pause in between. Now.")
        since = time.monotonic()
        self.pump(lambda: len(self.pressed("B2", since)) >= 3, 12 * self.pace)
        self.wait(1.0)
        count = len(self.pressed("B2", since))
        self.say("Now hold both buttons loosely and don't press them.")
        since = time.monotonic()
        self.wait(15)
        touches = [(b, held) for b, began, held in self.presses if began >= since and b in ("B1", "B2")]
        faults = ([f"{count} of 3 presses counted"] if count != 3 else []) + (
            [f"{len(touches)} accidental ({max(h for _b, h in touches):.1f} s at most)"] if touches else [])
        self._result("press", "fail" if faults else "pass", "; ".join(faults) or "3 of 3 counted, none by accident",
                     counted=count, accidental=[round(h, 2) for _b, h in touches])

    def _part_tug(self) -> None:
        if not self.buttons["B3"]:
            return self._result("tug", "skipped", "B3 is not set up")
        self.say("Take button three and pull its ring three times. Let go completely each time. Now.")
        since = time.monotonic()

        def pulls():
            return [p for p in self.presses if p[0] == "B3" and p[1] >= since]
        self.pump(lambda: len(pulls()) >= 3, 15 * self.pace)
        self.wait(1.5)
        self._result("tug", "pass" if len(pulls()) == 3 else "fail", f"{len(pulls())} of 3 pulls noticed",
                     counted=len(pulls()))

    def _part_vibe(self) -> None:
        outs = [o for o in self.outputs("opossum") if o.role == "level" and self.hub.output_connected(o.id)]
        if not outs:
            return self._result("vibe", "skipped", "Opossum not set up or not connected")
        self.say("Hold the sleeve with the bullets in your hand.")
        ends, faults = {}, []
        for output in outs[:2]:
            self.say("Feel which end buzzes now.")
            if not self._sent(output, LEVEL):
                faults.append(f"{output.name} got no level")
            self.wait(3)
            tip = self.yes("Is it the tip? One press for yes, two presses for no.")
            self._levels_zero()
            ends[output.name] = "tip" if tip else "base" if tip is False else "?"
        if "?" in ends.values() or (len(ends) == 2 and len(set(ends.values())) == 1):
            faults.append("tip and base not told apart (put both bullets of one output at the same end)")
        felt = self._voice_clip(outs[0])
        if felt is not True:
            faults.append(felt or "the voice was not felt")
        # Which output sits where depends on how Diara loaded the sleeve; the Master's notes say A = tip.
        swap = not faults and len(ends) == 2 and list(ends.values()) == ["base", "tip"]
        self._result("vibe", "fail" if faults else "pass",
                     ", ".join(f"{name} is the {end}" for name, end in ends.items())
                     + ("; " + "; ".join(faults) if faults else "; the voice was felt")
                     + (f". The Master expects {outs[0].name} at the tip: swap the two plugs on the Opossum"
                        if swap else ""), ends=ends)

    def _voice_clip(self, output):
        """The same line as sound and as vibration. True when felt, else "" or what went wrong."""
        line = "You feel my voice. Slow. Then faster, and faster, and faster. And stop."
        self.hub.play_prepare([{"text": line, "tone": "neutral"}], takes=1)
        if not self.pump(lambda: self.hub.play_line_file(line, "neutral") is not None, 60.0):
            return "no recording of the voice"
        self.say("Now my voice comes as vibration too.")
        try:
            self.hub.session_pattern(output.id, None, str(self.hub.play_line_file(line, "neutral")))
        except Exception as exc:
            return f"voice as vibration refused: {str(exc)[:80]}"
        self.hub.session_level(output.id, min(LEVEL, int(output.ceiling)))
        self.say(line)
        self._levels_zero()
        self.hub.clear_patterns(SOURCE)
        return self.yes("Did the buzz follow my voice? One press for yes, two presses for no.") or ""

    def _part_estim(self) -> None:
        outs = [o for o in self.outputs("coyote") if self.hub.output_connected(o.id)]
        if not outs:
            return self._result("estim", "skipped", "Coyote not set up or not connected")
        self.say("Don't touch the e-stim pads now. A weak signal is sent to each channel.")
        missing = []
        for output in outs:
            if not self._sent(output, ESTIM_LEVEL):
                missing.append(output.name)
            self.wait(1)
            self._levels_zero()
            self.wait(0.5)
        self._result("estim", "fail" if missing else "pass",
                     "no level on " + ", ".join(missing) if missing
                     else "sent on " + ", ".join(o.name for o in outs) + " (not felt: nothing is worn)")

    def _part_mic(self) -> None:
        self.say("Stay quiet for a moment.")
        self.wait(1.0)
        since = time.monotonic()
        self.wait(3)
        quiet = [db for t, db, muted in self._level if t >= since and not muted]
        if not quiet:
            return self._result("mic", "fail" if (self.hub.play_status() or {}).get("mic") else "skipped",
                                "no readings from the microphone (off, or muted)")
        self.say("Now say: hello bridge.")
        self._heard.clear()
        self.pump(lambda: bool(self._heard), 8 * self.pace)
        words = " ".join(self._heard).strip()
        self.say("Now hum or moan until I speak again.")
        self.wait(0.8)
        since = time.monotonic()
        self.wait(4)
        loud = [db for t, db, muted in self._level if t >= since and not muted]
        gap = (statistics.median(loud) - statistics.median(quiet)) if loud else 0
        faults = ([] if words else ["no words understood"]) + ([] if gap >= 8 else ["humming not louder than silence"])
        self._result("mic", "fail" if faults else "pass",
                     ("; ".join(faults) + "; " if faults else "") + (f'heard "{words[:40]}"; ' if words else "")
                     + f"humming {gap:.0f} dB above silence", gap_db=round(gap))
