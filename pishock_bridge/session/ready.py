"""Getting ready for stories: positions and feel. Measured on Diara, not guessed.

Positions: for each one, how much the buttons turn when Diara keeps still, shifts a bit and really leaves it.
The limit lies halfway between, so small movements are free and leaving is noticed. All assigned buttons run in
movement mode, which also shows whether four of them at once keep up.

Feel: how strong a zap must be to sting, and per e-stim channel where it starts, where it is good and where
the top is. Stories use strengths from 1 to 100 inside these, so "always stings" and "never too much" hold
without a story knowing any percent.
"""
from __future__ import annotations

import statistics
import time

from .. import models
from . import toys as toybox
from .live import PartsRun, angle_gap, middle

# position -> (title, button that tells, how to get into it, how to leave it)
POSITIONS = {
    "hands-up": ("Lying, hands up", ("B1", "B2"),
                 "Lie on your back. Hold button one in your left hand and button two in your right, and raise both "
                 "hands above your head.", ""),
    "kneel": ("Kneeling", ("B4",),
              "Strap button four to the front of your shin. Then kneel down.", "Now stand up."),
    "flat": ("Lying flat", ("B4",),
             "Strap button four to the front of your thigh. Then lie flat on your back.", "Now sit up and stand up."),
    "hook": ("Arms on the hook", ("B3",),
             "Put button three between your cuffs. Stand on the floor and put it over the hook, so that your arms "
             "pull on it.", "Now take your hands off the hook."),
}
PARTS = (("hands-up", POSITIONS["hands-up"][0]), ("legs", "Legs"),
         *((key, POSITIONS[key][0]) for key in ("kneel", "flat", "hook")),
         ("zaps", "Zaps that sting"), ("estim", "E-stim that feels good"))
HOLDS = "Stories can use this position."
MEANS = {**{key: (HOLDS, "Stories can't rely on this position yet. Repeat it, or see the detail.")
            for key in POSITIONS},
         "legs": ("Squirming with your legs is noticed.", "Squirming isn't told apart from lying still yet."),
         "zaps": ("Every punishment will be at least this strong.", "Punishments won't sting yet."),
         "estim": ("Stories stay between the first feeling and your top.", "Stories guess the e-stim strength.")}
READY_S = 240.0
STILL_S, SHIFT_S, LEAVE_S, HOOK_S = 10.0, 8.0, 4.0, 60.0
MIN_ANGLE = 15              # leaving must turn a button at least this much
RATE_OK, GAP_OK = 5.0, 1.5  # readings a second, and the longest silence between two
ZAP_STEP = 10
ESTIM_STEP, ESTIM_EVERY_S = 5, 4.0


def results_path():
    return models.config_directory() / "ready.json"


def share(values, percent: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, round((len(ordered) - 1) * percent / 100)))]


def angle_limit(staying, leaving) -> tuple[int | None, int, int]:
    """(limit or None when the two look alike, how far staying went, how far leaving went)"""
    stay, leave = share(staying, 95), share(leaving, 20)
    if leave < MIN_ANGLE or leave < stay * 1.4:
        return None, round(stay), round(leave)
    return round((stay + leave) / 2), round(stay), round(leave)


def swings(rows, window: int = 7) -> list[float]:
    """The movement of one button, averaged over about 0.7 s: single jolts don't count."""
    values = [r[2] for r in rows]
    return [sum(values[i:i + window]) / window for i in range(max(1, len(values) - window + 1))] if values else []


class GettingReady(PartsRun):
    topic = "session.ready"
    name = "getting ready"
    raw_labels = ("B1", "B2", "B3", "B4")
    PARTS, MEANS = PARTS, MEANS
    FINISHED = "Everything is off. The results are on the screen."

    def __init__(self, hub, cfg, parts=None, pace: float = 1.0):
        super().__init__(hub, cfg, parts, pace)
        self.toys = toybox.load()

    @staticmethod
    def path():
        return results_path()

    # ------------------------------------------------------------ helpers
    def in_place(self, instruction: str) -> bool:
        """Say what to do and wait for button two. False: skipped (button two held, or nobody there)."""
        self.say(instruction + " Press button two when you are there, or hold it for two seconds to skip this.")
        since = time.monotonic() - 0.7 * self.pace
        reminded = time.monotonic()
        while time.monotonic() - since < READY_S * max(self.pace, 0.05):
            if self.pump(lambda: bool(self.pressed("B2", since)) or self._held(2.0), 1.0):
                if self._held(2.0):
                    self.pump(lambda: "B2" not in self._down, 10.0)
                    return False
                return True
            if time.monotonic() - reminded > 70:
                reminded = time.monotonic()
                self.say(instruction + " Press button two when you are there.")
        return False

    def _held(self, seconds: float) -> bool:
        began = self._down.get("B2")
        return began is not None and time.monotonic() - began >= seconds * max(self.pace, 0.2)

    def collect(self, labels, seconds: float) -> dict:
        since = time.monotonic()
        self.wait(seconds)
        return {b: [r for r in self.readings[b] if r[0] >= since] for b in labels}

    def flow(self, since: float, until: float) -> dict:
        """label -> (readings a second, longest silence) for every assigned button."""
        out = {}
        for label in self.raw_labels:
            if not self.buttons[label]:
                continue
            times = [since] + [r[0] for r in self.readings[label] if since <= r[0] <= until] + [until]
            out[label] = (round((len(times) - 2) / max(0.1, until - since), 1),
                          round(max(b - a for a, b in zip(times, times[1:])), 1))
        return out

    def slow(self, flow: dict) -> list[str]:
        return [f"{label} sent only {rate:g} readings a second" if rate < RATE_OK else f"{label} was silent for {gap_s:g} s"
                for label, (rate, gap_s) in flow.items() if rate < RATE_OK or gap_s > GAP_OK]

    # ------------------------------------------------------------ positions
    def _part_hands_up(self) -> None:
        self._hands("hands-up")

    def _hands(self, key: str) -> None:
        labels = POSITIONS[key][1]
        if not self.in_place(POSITIONS[key][2]):
            return self._result(key, "skipped", "skipped")
        self.say("Keep still for ten seconds.")
        self.wait(1)
        began = time.monotonic()
        still = self.collect(labels, STILL_S)
        self.say("Keep your hands up, but turn your wrists and move them a little. This is what I will ignore.")
        shift = self.collect(labels, SHIFT_S)
        self.say("Lower only your left hand, as far as it should count.")
        self.wait(2)
        left = self.collect(labels, LEAVE_S)
        self.say("Back up. Now lower only your right hand, as far as it should count.")
        self.wait(2)
        right = self.collect(labels, LEAVE_S)
        self.say("And back up to where you started. Keep still.")
        self.wait(2)
        back = self.collect(labels, LEAVE_S)
        flow = self.flow(began, time.monotonic())
        self.say("Good. Rest your hands.")
        if any(len(rows) < 3 for part in (still, shift, left, right, back) for rows in part.values()):
            return self._result(key, "fail", "the movement data stopped: " + (", ".join(self.slow(flow)) or "too few"))
        limits, moved, faults = {}, {}, self.slow(flow)
        for label, name, own, other in (("B1", "left", left, right), ("B2", "right", right, left)):
            start = middle([r[1] for r in still[label]])

            def gaps(rows):
                return [angle_gap(r[1], start) for r in rows[label]]
            limit, stay, leave = angle_limit(gaps(still) + gaps(shift) + gaps(back) + gaps(other), gaps(own))
            moved[label] = [stay, leave]
            if limit is None:
                faults.append(f"lowering the {name} hand ({leave}) looks like turning the wrist ({stay})")
            else:
                limits[label] = limit
        self._result(key, "fail" if faults else "pass",
                     "; ".join(faults) or f"staying moved up to {max(m[0] for m in moved.values())}, lowering at "
                                          f"least {min(m[1] for m in moved.values())}; counts from "
                                          f"{limits['B1']} left and {limits['B2']} right",
                     limits=limits, moved=moved, fidget=self._fidget(still, shift), flow=flow)

    @staticmethod
    def _fidget(still: dict, shift: dict) -> int:
        """How much movement is more than lying still."""
        quiet = max(share([r[2] for r in rows], 90) for rows in still.values())
        busy = max(share([r[2] for r in rows], 60) for rows in shift.values())
        return round(max(quiet + 4, quiet * 2, (quiet + busy) / 2))

    def _body(self, key: str) -> None:
        _title, (label,), instruction, leave = POSITIONS[key]
        if not self.buttons[label]:
            return self._result(key, "skipped", f"{label} is not set up")
        if not self.in_place(instruction):
            return self._result(key, "skipped", "skipped")
        self.say("Keep still for ten seconds.")
        self.wait(1)
        began = time.monotonic()
        still = self.collect((label,), STILL_S)
        self.say("Stay in position, but shift your weight a little. This is what I will ignore.")
        shift = self.collect((label,), SHIFT_S)
        self.say(leave)
        self.wait(4)
        gone = self.collect((label,), LEAVE_S)
        flow = self.flow(began, time.monotonic())
        if any(len(part[label]) < 3 for part in (still, shift, gone)):
            return self._result(key, "fail", f"the movement data from {label} stopped")
        start = middle([r[1] for r in still[label]])
        limit, stay, left = angle_limit([angle_gap(r[1], start) for r in still[label] + shift[label]],
                                        [angle_gap(r[1], start) for r in gone[label]])
        faults = self.slow(flow)
        if limit is None:
            faults.append(f"getting up ({left}) looks like shifting ({stay}): strap {label} flatter, so it tilts with "
                          "your leg")
        self._result(key, "fail" if faults else "pass",
                     "; ".join(faults) or f"staying moved up to {stay}, getting up at least {left}; counts from {limit}",
                     limits={label: limit} if limit is not None else {}, moved={label: [stay, left]},
                     fidget=self._fidget(still, shift), flow=flow)

    def _part_kneel(self) -> None:
        self._body("kneel")

    def _part_flat(self) -> None:
        self._body("flat")

    def _part_legs(self) -> None:
        if not self.buttons["B4"]:
            return self._result("legs", "skipped", "B4 is not set up")
        if not self.in_place("Strap button four to the front of your thigh and lie on your back."):
            return self._result("legs", "skipped", "skipped")
        self.say("Lie still for eight seconds.")
        self.wait(1)
        still = self.collect(("B4",), 8)["B4"]
        self.say("Breathe deeply and tense your body a little, but keep your legs where they are. This is what I will "
                 "ignore.")
        tense = self.collect(("B4",), 8)["B4"]
        self.say("Now squirm. Rub your thighs together and move your legs until I say stop.")
        self.wait(1)
        squirm = self.collect(("B4",), 7)["B4"]
        self.say("Stop.")
        if min(len(still), len(tense), len(squirm)) < 8:
            return self._result("legs", "fail", "the movement data from B4 stopped")
        calm, wild = share(swings(still) + swings(tense), 97), share(swings(squirm), 35)
        ok = wild >= calm * 1.4 and wild - calm >= 2
        self._result("legs", "pass" if ok else "fail",
                     f"lying still moves up to {calm:.0f}, squirming {wild:.0f}" + ("" if ok else ": too alike"),
                     **({"limit": round((calm + wild) / 2, 1)} if ok else {}))

    def _part_hook(self) -> None:
        _title, (label,), instruction, leave = POSITIONS["hook"]
        if not self.buttons[label]:
            return self._result("hook", "skipped", f"{label} is not set up")
        if not self.in_place(instruction):
            return self._result("hook", "skipped", "skipped")
        if not self.pump(lambda: label in self._down, 8.0 * self.pace):
            return self._result("hook", "fail", f"{label} doesn't notice the pull: pull harder, or turn the ring")
        self.say("Stay like that for one minute. Move a little if you like.")
        began, drops = time.monotonic(), len([p for p in self.presses if p[0] == label])
        self.wait(HOOK_S)
        held = label in self._down
        gaps = len([p for p in self.presses if p[0] == label]) - drops
        flow = self.flow(began, time.monotonic())
        self.say(leave)
        off = self.pump(lambda: label not in self._down, 12.0 * self.pace)
        faults = self.slow(flow)
        if not held or gaps > 2:
            faults.append(f"the pull was lost {gaps} times in a minute")
        if not off:
            faults.append("taking your hands off wasn't noticed")
        self._result("hook", "fail" if faults else "pass",
                     "; ".join(faults) or "a steady pull was seen for the whole minute, and letting go too",
                     lost=gaps, flow=flow)

    # ------------------------------------------------------------ feel
    def _part_zaps(self) -> None:
        output = next((o for o in self.outputs("pishock") if o.role == "pulse"), None)
        if output is None or not self.hub.output_connected(output.id):
            return self._result("zaps", "skipped", "PiShock not set up or not connected")
        place = toybox.place_of(self.toys, output.name)
        if not self.in_place(f"Put the PiShock on where you wear it, {self._at(place)}. Real zaps come now, starting "
                             "low."):
            return self._result("zaps", "skipped", "skipped")
        seconds = min(float(self.cfg.pulse_seconds), float(output.max_seconds))
        top, sure, failed = int(output.ceiling), 0, 0
        level = min(top, ZAP_STEP)
        while True:
            problem = self._zap(output, level, seconds)
            last = time.monotonic()
            if problem:
                failed += 1
                if failed == 3:
                    return self._result("zaps", "fail", f"zaps don't arrive: {problem}")
            else:
                failed = 0
                stung = self.yes("Did that sting? One press for yes, two presses for no.")
                if stung is None:
                    return self._result("zaps", "skipped", "no answer")
                if stung:
                    sure += 1
                    if sure == 2:
                        return self._result("zaps", "pass", f"{level} % for {seconds:g} s stings, twice in a row",
                                            sting=level, seconds=seconds, real=True)
                elif level >= top:
                    return self._result("zaps", "fail", f"your highest setting ({top} % for {seconds:g} s) doesn't "
                                        f"sting: raise {self._zap_limit(output)}, or the zap length on the Session page",
                                        sting=top, seconds=seconds, real=True)
                else:
                    sure, level = 0, min(top, level + ZAP_STEP)
            self.wait(max(1.0, float(output.gap_s) - (time.monotonic() - last)))

    def _zap_limit(self, output) -> str:
        own = next((o.ceiling for o in self.cfg.from_settings(self.hub.settings.session).outputs if o.id == output.id), 0)
        page = int(self.hub.settings.max_shock_percent)
        return f"Max shock on the PiShock page (now {page} %)" if page < own else "Max on the Session page"

    @staticmethod
    def _at(place: str) -> str:
        return {"inside": "inside", "ring": "at the ring", "balls": "at your balls", "in the hand": "in your hand",
                "somewhere else": "in its place", "not used": "in its place"}.get(place, f"on your {place}")

    def _part_estim(self) -> None:
        outs = [o for o in self.outputs("coyote") if o.role == "level" and self.hub.output_connected(o.id)
                and toybox.place_of(self.toys, o.name) != "not used"]
        if not outs:
            return self._result("estim", "skipped", "Coyote not set up or not connected")
        feel, words, faults = {}, [], []
        for output in outs:
            place = toybox.place_of(self.toys, output.name)
            letter = output.name.split("-")[-1].upper()
            if not self.in_place(f"Put on the e-stim of channel {letter}, {self._at(place)}. It starts at zero and climbs "
                                 "slowly."):
                words.append(f"{output.name} skipped")
                continue
            got = self._climb(output)
            if not got:
                faults.append(f"{output.name}: nothing felt up to {int(output.ceiling)} %")
                continue
            feel[output.name] = got
            words.append(f"{output.name} starts at {got['felt']} %, good at {got['good']} %, top {got['top']} %")
        state = "fail" if faults else "pass" if feel else "skipped"
        self._result("estim", state, "; ".join(faults + words) or "skipped", feel=feel)

    def _climb(self, output) -> dict:
        """0 to the ceiling in steps; three presses mark the first feeling, good, and the top."""
        self.say("Press button two when you feel it. Press again when it feels good. Press a third time when it "
                 "should not get stronger, and it goes off.")
        since, level, marks = time.monotonic(), 0, []

        def new():
            return len(self.pressed("B2", since)) > len(marks)
        while len(marks) < 3:
            at_top = level >= int(output.ceiling)
            level = min(int(output.ceiling), level + (ESTIM_STEP if len(marks) < 3 else 0))
            self.hub.session_level(output.id, level)
            for _ in range(3 if at_top else 1):
                if self.pump(new, ESTIM_EVERY_S * self.pace):
                    break
            if new():
                marks.append(level)
            elif at_top:
                break
        self._levels_zero()
        if not marks:
            return {}
        felt, good, top = (marks + [int(output.ceiling)] * 3)[:3]
        return {"felt": felt, "good": max(felt, good), "top": max(felt, good, top)}


setattr(GettingReady, "_part_hands-up", GettingReady._part_hands_up)
