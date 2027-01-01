"""Plays a story (session/story.py) with the real devices. No Master is asked: every line is written before.

* Strengths are 1..100 inside Diara's own range (Get ready -> feel): a zap of 1 already stings, 100 is Max.
* A zap that doesn't arrive is sent again; a punishment that can't arrive as a zap comes as a burst of e-stim, or
  goes on the debt. Nothing is dropped silently.
* B2 held for two seconds refuses what is asked: it costs debt and the scene is left. B1 held stops everything.
* A button that drops out pauses: everything off, and the scene starts again when the button is back.
"""
from __future__ import annotations

import random
import time

from .. import link_load
from . import story as book
from . import toys as toybox
from .ledger import Ledger
from .live import BRIEF_MAX_S, LiveRun, Stopped, angle_gap, load_json, middle, save_json
from .ready import POSITIONS, results_path, swings
from .strengths import numbers, zap_numbers

REFUSE_S = 2.0
CONFIRM_S = 0.6             # a hand must stay away this long: a quick swing is free
LOST_S = 3.0                # no reading from a button this long: it is gone
LOST_QUIET_S = 4.5          # the same for a button that only reports presses (it answers once a second)
LOST_WAIT_S = 180.0
READY_AGAIN_S = 45.0
ROUGH_LIMIT = 45            # angle units, until the position has been measured
ROUGH_FIDGET = 12
LOUD_DB = 14
QUIET_DB = -55              # a headset that mutes silence reads far lower: then this is the quiet
CAME_S = 2.5                # three presses of B2 within this time: he came
CAME_WORDS = ("i came", "i just came", "i have come", "i finished")   # not "I'm coming": nothing goes off in that moment
CLOSE_S = (12.0, 20.0)      # "I am close": everything is off this long ...
CLOSE_BACK_S = 15.0         # ... and climbs back this slowly ...
CLOSE_KEEPS = 0.7           # ... but only to this share of where it was too much ...
CLOSE_FLOOR = 25.0          # ... and never below this top ...
CLOSE_GIVES = 3.0           # ... which comes back by this much a minute
TAP_S = 0.4                 # in the breath round a hold is a breath, so only a real tap means "I am close"
RAMP_S = 10.0               # an output that comes back climbs to its level again
BURST_S = 1.5
ROUGH_LEGS = 15
IDLE_S = 180.0              # breath: this long without a hold and nobody seems to be there
VERDICTS = {1: "keep", 2: "change", 3: "remove"}


HOW_WAS_IT = ("The story is over, and everything is off. How was it? One press: keep it. Two: change it. Three: "
              "remove it.")
HOW_STRONG = "How strong was it? One press: just right. Two: too strong. Three: too weak."
WEAKER = "Noted. Next time it is weaker."
STRONGER = "Noted. Next time it is stronger."
AT_THE_TOP = "It already used your strongest numbers. Raise them on the Strengths card."
ANSWERS = {"keep": "It stays.", "change": "Write down on the screen what should change.", "remove": "It is gone."}
SOFT_END = "That's it. Everything is off. Lie still and breathe."
STOPPED = "Stopped. Everything is off."
# What the bridge itself says around every story: recorded with it, so nothing needs the voice model while playing.
OWN_LINES = (*((t, "neutral") for t in (HOW_STRONG, WEAKER, STRONGER, AT_THE_TOP, HOW_WAS_IT)), *((t, "neutral") for t in ANSWERS.values()), (SOFT_END, "soft"),
             (STOPPED, "neutral"))


class Jump(Exception):
    def __init__(self, scene: str, why: str):
        super().__init__(why)
        self.scene, self.why = scene, why


def notes_path():
    return book.folder() / "notes.json"


def last_run_path():
    return book.folder() / "last_run.json"


def ideas_path():
    return book.folder() / "ideas.json"


def ideas() -> dict:
    """story title -> scene -> {"idea", "played", "again": "yes" | "no" | "", "when"}: what stuck so far."""
    return load_json(ideas_path())


def note_idea(title: str, scene: str, **changes) -> None:
    data = ideas()
    entry = data.setdefault(title, {}).setdefault(scene, {"idea": "", "played": 0, "again": ""})
    entry.update(changes, when=time.strftime("%Y-%m-%d %H:%M"))
    save_json(ideas_path(), data)


def pick_idea(story, dice, but=()) -> str:
    """The experiment for now: the least played first, never one Diara didn't want again."""
    known = ideas().get(story.title, {})
    left = [(known.get(s, {}).get("played", 0), dice.random(), s) for s in story.ideas()
            if s not in but and known.get(s, {}).get("again") != "no"]
    return min(left)[2] if left else ""


def notes() -> dict:
    return load_json(notes_path())


def set_verdict(title: str, verdict: str | None = None, note: str | None = None) -> dict:
    """Diara's word on a story. "remove" only hides it from the list; the file stays."""
    data = notes()
    entry = dict(data.get(title) or {})
    if verdict is not None:
        entry["verdict"] = verdict
    if note is not None:
        entry["note"] = note[:2000]
    entry["when"] = time.strftime("%Y-%m-%d %H:%M")
    data[title] = entry
    save_json(notes_path(), data)
    return entry


class StoryRun(LiveRun):
    topic = "session.story"
    name = "story"

    def __init__(self, hub, cfg, title: str, scene: str = "", pace: float = 1.0, dice: random.Random | None = None):
        self.story = book.load(title)
        self.toys = toybox.load()
        try:
            self.patterns = hub.session_pattern_library(cfg.wav_folder)
        except Exception:
            self.patterns = {}
        report = book.check(self.story, cfg, self.toys, self.patterns, rounds=20)
        if not report["ok"]:
            raise ValueError("it can't be played yet: " + "; ".join(report["problems"][:3]))
        # Recorded lines need no voice model, so a full graphics card is no reason not to play.
        self.can_record = bool((hub.play_status() or {}).get("tts"))
        if not self.can_record:
            missing = sum(1 for text, tone in self.story.lines() if hub.play_line_file(text, tone) is None)
            if missing:
                raise RuntimeError(f"{missing} lines are not recorded and the voice isn't ready (Voice page)")
        labels = {"B1", "B2"} | {b for p in self.story.positions() if p != "press" for b in POSITIONS[p][1]}
        if self.story.uses_legs():
            labels.add("B4")
        self.raw_labels = tuple(sorted(labels))
        super().__init__(hub, cfg, pace)
        self.dice = dice or random.Random()
        self.ready_data = load_json(results_path())
        from .runner import ledger_path
        self.ledger = Ledger.load(ledger_path())
        self.debt_before = self.ledger.debt
        self.scene = scene if scene in self.story.scenes else self.story.first
        self.visits: dict[str, int] = {}
        self.raw_now = self.story.reads(self.scene)
        self.mode_since = time.monotonic()
        self.task = ""
        self.line = {"tone": "neutral", "text": ""}
        self.state = "preparing"
        self.left_until = 0.0
        self.counting = ""
        self.position, self.home, self.settled = "", {}, 0.0
        self.levels: dict[str, int] = {}                # output id -> story strength 0..100
        self.sent: dict[str, int] = {}                  # output id -> percent
        self.climbs: dict[str, tuple] = {}              # output id -> (from, to, began, seconds)
        self.zaps: list[dict] = []                      # {"due", "strength", "tries", "future", "why"}
        self.last_zap = -1e9
        self.zap_count = {"sent": 0, "failed": 0}
        self.watch: dict[str, tuple[str, float]] = {}   # event -> (scene, since)
        self.free = False                               # events, refusals and a lost button count only while True
        self.skip = False
        self.away: dict[str, float] = {}
        self.floor: float | None = None
        self.began = time.monotonic()
        self.log_lines: list = []
        self.verdict = ""
        self.kept: dict = {}                            # what ran when Diara pulled B3: {"levels", "patterns"}
        self.muted = False                              # finished early in a story that has no scene of its own for it
        self.finished = False                           # he came, or the story is on its way out
        self.offline: dict[str, bool] = {}              # output id -> gone right now
        self.back: dict[str, float] = {}                # output id -> when it came back
        self.looked = 0.0
        self.top = 100.0                                # the strongest a story gets, after "I am close"
        self.topped = time.monotonic()
        self.close_from = time.monotonic()              # presses before this meant something else
        self.close_until = 0.0
        self.close_last = ""
        self.asking = False
        self.slips = 0                                  # how often a hand came down
        self.last_version: dict[int, str] = {}
        self.mixed: list[str] = []                      # the experiments of this evening
        self.chosen: dict[str, tuple] = {}              # output id -> the pattern the story picked
        self.no_refusing = False                        # B2 means something else in this scene
        self.breath: dict[str, float] = {}              # scene -> seconds held so far
        self.breath_left = 0.0
        self.holding = False
        self._loud_now, self._listened = False, 0.0
        self._published = 0.0
        self.lost_label = ""

    # ------------------------------------------------------------ what is seen
    def snapshot(self) -> dict:
        return {"running": self.running, "state": self.state if self.running else "over", "title": self.story.title,
                "scene": self.scene, "task": self.task, "line": dict(self.line), "say": self.say_text,
                "error": self.error, "left_s": self._left(), "holding": self.holding,
                "counting": self.counting, "levels": {self.cfg.output_name(o): v for o, v in self.levels.items() if v},
                "debt": self.ledger.debt, "position": self.position, "zaps": dict(self.zap_count),
                "verdict": self.verdict,
                "close": self.close_until > time.monotonic(), "gone": [o.name for o in self.cfg.outputs if self.offline.get(o.id)]}

    def _left(self) -> int | None:
        if self.counting == "breath":
            return max(0, int(self.breath_left + 0.99))
        return max(0, round(self.left_until - time.monotonic())) if self.counting else None

    def uses_output(self, output) -> bool:
        return super().uses_output(output) and toybox.place_of(self.toys, output.name) != "not used"

    def _modes(self, scene) -> None:
        """Movement mode only for the buttons this scene reads. Every button in it sends ten messages a second over
        the one Bluetooth adapter all links share."""
        need = self.story.reads(scene.name, self.position)
        if self.position and self.story.still_counts(scene.name):
            need |= book._turning(self.position)         # its angle at "ready" is still compared with
        for following in self.story.ways(scene.name)[0]:
            need |= self.story.reads(following, self.position) & self.raw_now      # no off and on again
        now = time.monotonic()
        for label in self.raw_now - need:
            # Back to presses only. Not for B1: a button ignores presses for a moment after that switch, and B1 has
            # to stop at any moment. Not in the middle of a press either.
            if label == "B1" or label in self._down or self.pressed(label, now - 1.5):
                need.add(label)
        if need != self.raw_now:
            self.raw_now, self.mode_since = need, now
            self.note("movement mode", buttons=sorted(need))
            self.hub.push_sensors()

    def _event(self, topic: str, data: dict) -> None:
        super()._event(topic, data)
        if topic == "dglab.link-drop":
            self.note("link drop", **data)
            return
        # A pull on B3 that the scene isn't waiting for means "I like this": only noted, nothing happens.
        if topic == "pawprint.button" and data.get("pressed") and self.state == "playing" \
                and self._label(data.get("sensor")) == "B3" and "tug" not in self.watch and self.position != "hook":
            self.note("liked", levels={self.cfg.output_name(o): v for o, v in self.levels.items() if v})
            if any(self.levels.values()):
                self.kept = {"levels": dict(self.levels), "patterns": dict(self.chosen)}

    def _listen(self, now: float) -> None:
        """Note when Diara gets louder: how loud, never what."""
        if now - self._listened < 0.3:
            return
        self._listened = now
        loud = self._loud(0.0, now)
        if loud and not self._loud_now:
            self.note("loud", levels={self.cfg.output_name(o): v for o, v in self.levels.items() if v})
        self._loud_now = loud

    def _publish(self) -> None:
        self._published = time.monotonic()
        super()._publish()

    def note(self, what: str, **data) -> None:
        self.log_lines.append([round(time.monotonic() - self.began, 1), self.scene, what, data])

    def _save_run(self) -> None:
        # the scenes and what the devices did, never the lines themselves
        save_json(last_run_path(), {"title": self.story.title, "when": time.strftime("%Y-%m-%d %H:%M"),
                                    "ended": self.error or "finished", "scene": self.scene, "zaps": self.zap_count,
                                    "debt": [self.debt_before, self.ledger.debt], "verdict": self.verdict,
                                    "log": self.log_lines[-600:]})

    # ------------------------------------------------------------ the run
    def run(self) -> None:
        self._prepare_voice()
        self.state = "playing"
        self.began = time.monotonic()
        while self.scene != "end":
            scene = self.story.scenes[self.scene]
            self.visits[scene.name] = self.visits.get(scene.name, 0) + 1
            if scene.most and self.visits[scene.name] > scene.most:
                self.scene = scene.then
                continue
            self.note("scene", visit=self.visits[scene.name], messages=link_load.now())
            self._modes(scene)
            before = dict(self.levels)
            try:
                following = self._play_scene(scene)
            except Jump as jump:
                following = jump.scene
                if jump.why == "lost":
                    if self._come_back(before):
                        self.visits[scene.name] -= 1
                        following = scene.name
                    else:
                        following = self._came("the story ended there")
                elif jump.why == "came":
                    following = self._came("came")
                else:
                    self.hub.play_stop()
                    self.note("event", event=jump.why, to=following)
                    if jump.why == "refused":
                        self._refused()
            self.climbs.clear()
            self.scene = following
        self.free = False
        self._drain_zaps()
        self._all_zero()
        self._debrief()

    def after(self) -> None:
        self.state = "over"
        self.watch, self.free, self.counting = {}, False, ""
        if self.error.startswith("stopped"):
            self.hub.play_speak(STOPPED, "neutral")
        self.note("over", why=self.error or "finished")
        self._save_run()
        self.hub.log(f"Story \"{self.story.title}\": {self.error or 'finished'}; zaps {self.zap_count['sent']} sent, "
                     f"{self.zap_count['failed']} failed; debt {self.debt_before} -> {self.ledger.debt}", source="session")

    def _prepare_voice(self) -> None:
        """Make every line first, so nothing in the story has to wait for the voice."""
        if not self.can_record:
            return
        lines = every_line(self.story)
        for start in range(0, len(lines), 100):
            self.hub.play_prepare(lines[start:start + 100], takes=1)

        def missing():
            return sum(1 for item in lines if self.hub.play_line_file(item["text"], item["tone"]) is None)
        left, moved = missing(), time.monotonic()
        while left:
            self.say_text = f"Making the voice: {len(lines) - left} of {len(lines)} lines"
            self._publish()
            self.pump(None, 0.5)
            now = missing()
            if now != left:
                left, moved = now, time.monotonic()
            elif time.monotonic() - moved > 240:
                self.note("voice", missing=left)         # the rest is made while playing
                break

    def _play_scene(self, scene) -> str:
        self.watch = {}
        self.no_refusing = any(s.verb == "breath" for s in scene.steps)
        for step in scene.steps:
            self.free = True
            answer = getattr(self, f"_do_{step.verb}")(step, scene)
            if answer:
                return answer
        return "end"

    # ------------------------------------------------------------ always running
    def tick(self) -> None:
        now = time.monotonic()
        self._move_climbs(now)
        self._move_zaps(now)
        if now - self._published >= 0.4:
            self._publish()
        self._watch_outputs(now)
        self._watch_close(now)
        if self.state == "playing":
            self._listen(now)
        if not self.free:
            return
        if self._has_come(now):
            self.free = False
            raise Jump(self.scene, "came")
        lost = self._lost(now)
        if lost and self.finished:                       # nothing to pause any more: quiet, and the last words go on
            if any(self.levels.values()) or self.zaps:
                self.zaps.clear()
                self._all_zero()
        elif lost:
            self.free = False
            self.lost_label = lost
            raise Jump(self.scene, "lost")
        scene = self.story.scenes.get(self.scene)
        held = None if self.no_refusing else self._down.get("B2")
        if self.skip or (held is not None and now - held >= REFUSE_S * max(self.pace, 0.2)):
            why = "skipped" if self.skip else "refused"
            self.skip, self.free = False, False
            raise Jump(scene.way_out() or "end", why)
        pulled = max((b for label, b, _h in self.presses[-6:] if label == "B3"), default=-1e9)
        for event, (target, since) in list(self.watch.items()):
            if event in ("moved", "left", "right") and ("B3" in self._down or now - pulled < 1.5):
                self.away.clear()                        # pulling the ring moves the hands: that is no slip
                continue
            if self._happened(event, since, now):
                self.free = False
                if event == "press" and self._backs_off(target):
                    self._learn_top("press")
                if event in ("moved", "left", "right"):
                    self.slips += event == "moved"
                    self.position = ""                   # a new "ready" is needed before it counts again
                raise Jump(target, event)

    # ------------------------------------------------------------ "I am close"
    def _watch_close(self, now: float) -> None:
        """One brief press of B2 that nothing waits for: he is close. Everything goes off, then climbs back to a
        little less than what was too much. Each one teaches the story where his edge is tonight."""
        if self.finished or self.state != "playing" or self.counting == "ready" or self.asking or "press" in self.watch:
            self.close_from = now
        else:
            most = TAP_S if self.counting == "breath" else BRIEF_MAX_S
            if any(held <= most for held in self.pressed("B2", self.close_from)):
                self.close_from = now
                if now >= self.close_until:
                    self._learn_top("close")
                    self._close_line()
                self.close_until = now + self.dice.uniform(*CLOSE_S) * self.pace
                for key in self.levels:
                    self._send(self.cfg.output(key), 0)
        if self.top < 100:
            self.top = min(100.0, self.top + CLOSE_GIVES * (now - self.topped) / 60)
        self.topped = now
        if self.top < 100 or now < self.close_until + CLOSE_BACK_S * self.pace:
            for key, strength in list(self.levels.items()):
                self._set(self.cfg.output(key), strength)

    def _learn_top(self, how: str) -> None:
        at = min(self.top, max(self.levels.values(), default=0))
        self.note("close", at=round(at), how=how)
        if at > 0:
            self.top = min(self.top, max(CLOSE_FLOOR, at * CLOSE_KEEPS))

    def _close_line(self) -> None:
        if not self.story.headers.get("close"):
            return
        options = book.versions(self.story.headers["close"])
        self.close_last = self.dice.choice([o for o in options if o != self.close_last] or options)
        self.hub.play_speak(self.close_last, "tease")

    def _backs_off(self, scene: str) -> bool:
        """A scene that turns everything off: the story's own answer to "I am close"."""
        return any(s.verb == "level" and s.name == "all" and s.number == 0
                   for s in getattr(self.story.scenes.get(scene), "steps", ()))

    def _may_come(self) -> bool:
        """In a scene where a press means "I came", nothing holds back any more."""
        return bool(self.story.came) and self.watch.get("press", ("",))[0] == self.story.came

    def _has_come(self, now: float) -> bool:
        """Three brief presses of B2 in a row, or saying it. Counts once, and not after he was told to come."""
        if self.finished or self.state not in ("playing", "paused"):
            return False
        taps = self.pressed("B2", now - max(CAME_S * self.pace, 0.6))
        said = any(t >= now - 3 and any(f" {w} " in f" {book.plain(text)} " for w in CAME_WORDS) for t, text in self.heard_at)
        return len(taps) >= 3 or said

    def _came(self, why: str) -> str:
        """Everything off at once, and on to how the story ends for that. Without such a scene, a few kind words."""
        self.finished = True
        self.hub.play_stop()
        self.zaps.clear()
        self._all_zero()
        self.note("finished early", why=why, scene=self.scene)
        self.state = "playing"
        self.muted = not self.story.headers.get("came")
        if self.story.came:
            return self.story.came
        self.speak(SOFT_END, "soft")
        self.wait(8)
        return "end"

    def _watch_outputs(self, now: float) -> None:
        """An output that drops out is silent; back again it climbs from zero, never straight to where it was."""
        if now - self.looked < 0.3:
            return
        self.looked = now
        for output in self.cfg.outputs:
            if output.role != "level" or output.ceiling <= 0 or not output.id.startswith("dglab:"):
                continue
            gone = not self.hub.output_connected(output.id)
            was = self.offline.get(output.id)
            self.offline[output.id] = gone
            if gone and was is False:
                self.note("output lost", output=output.name)
                self._send(output, 0)
            elif was and not gone:
                self.note("output back", output=output.name)
                self.back[output.id] = now
            if output.id in self.back and self.levels.get(output.id):
                self._set(output, self.levels[output.id])
                if now - self.back[output.id] > RAMP_S:
                    self.back.pop(output.id)

    def _lost(self, now: float) -> str:
        labels = {"B1", "B2"} | set(POSITIONS[self.position][1] if self.position else ())
        for label in sorted(labels):
            if label in self.cut:
                return label
            if label in self.raw_now:
                last = max(self.seen.get(label, self.began + 5), self.mode_since + 1)   # the switch takes a moment
                if now - last > LOST_S:
                    return label
            elif label not in self._down:                # held down it isn't asked, so it can't answer
                if now - max(self.seen.get(label, self.began + 5), self.mode_since + 1) > LOST_QUIET_S:
                    return label
        return ""

    def _happened(self, event: str, since: float, now: float) -> bool:
        if event == "press":
            return bool(self.pressed("B2", since))
        if event == "tug":
            busy = POSITIONS[self.position][1] if self.position else ()
            return any(b == "B3" and b not in busy and began >= since for b, began, _h in self.presses)
        if event == "loud":
            return self._loud(since, now)
        if event == "legs":
            return self._squirms(since, now)
        if event == "said":
            words = self.story.scenes[self.scene].words
            return any(t >= since and any(f" {w} " in f" {book.plain(text)} " for w in words) for t, text in self.heard_at)
        if not self.position or now < self.settled:
            return False
        if event == "fidget":
            limit = self.ready_data.get(self.position, {}).get("numbers", {}).get("fidget") or ROUGH_FIDGET
            for label in POSITIONS[self.position][1]:
                rows = [r[2] for r in self.readings[label] if r[0] >= max(now - 1.0, since)]
                if len(rows) >= 5 and sum(rows) / len(rows) > limit:
                    return True
            return False
        if self.position == "hook":
            down = "B3" in self._down
            return event == "moved" and self._steady("hook", not down, now)
        off = {label: self._off(label, now) for label in POSITIONS[self.position][1]}
        if event == "moved":
            return self._steady("moved", any(v >= 1 for v in off.values()), now)
        own, other = ("B1", "B2") if event == "left" else ("B2", "B1")
        return self._steady(event, off[own] >= 1 and off[other] < 0.7, now)

    def _off(self, label: str, now: float) -> float:
        """How far a button has turned from where it was at "ready": 1 is the limit."""
        rows = [r[1] for r in self.readings[label] if r[0] >= now - 0.4]
        if not rows or label not in self.home:
            return 0.0
        limit = (self.ready_data.get(self.position, {}).get("numbers", {}).get("limits") or {}).get(label, ROUGH_LIMIT)
        return angle_gap(middle(rows), self.home[label]) / max(1, limit)

    def _steady(self, key: str, true: bool, now: float) -> bool:
        if not true:
            self.away.pop(key, None)
            return False
        return now - self.away.setdefault(key, now) >= CONFIRM_S * max(self.pace, 0.2)

    def _squirms(self, since: float, now: float) -> bool:
        limit = self.ready_data.get("legs", {}).get("numbers", {}).get("limit") or ROUGH_LEGS
        rows = [r for r in self.readings.get("B4", ()) if r[0] >= max(since, now - 1.2)][-7:]
        return len(rows) >= 7 and swings(rows)[0] > limit

    def _loud(self, since: float, now: float) -> bool:
        recent = [db for t, db, muted in self._level if t >= now - 30 and not muted]
        fresh = [db for t, db, muted in self._level if t >= max(since, now - 0.6) and not muted]
        if len(recent) < 10 or len(fresh) < 3:
            return False
        floor = max(QUIET_DB, sorted(recent)[len(recent) // 5])
        return sorted(fresh)[len(fresh) // 2] >= floor + LOUD_DB

    # ------------------------------------------------------------ strengths
    def _percent(self, output, strength: float) -> int:
        """A story's 0..100 in Diara's own range for this output, with today's strength."""
        if strength <= 0:
            return 0
        strength = max(1, strength * self.toys["strength"] / 100)
        ceiling = int(output.ceiling)
        if self.cfg.kinds.get(output.id) != "coyote":
            if output.name in (self.ready_data.get("vibes", {}).get("numbers", {}).get("feel") or {}):
                mine = numbers(self.ready_data, self.cfg, output)
                return round(mine["felt"] + (mine["top"] - mine["felt"]) * (max(1, strength) - 1) / 99)
        else:
            feel = (self.ready_data.get("estim", {}).get("numbers", {}).get("feel") or {}).get(output.name)
            if feel:
                felt, good, top = feel["felt"], feel["good"], feel["top"]
                value = (felt + (good - felt) * strength / 50 if strength <= 50
                         else good + (top - good) * (strength - 50) / 50)
                return min(ceiling, round(value))
        return min(ceiling, max(5, round(ceiling * strength / 100)))

    def _zap_percent(self, output, strength: float) -> int:
        mine = zap_numbers(self.ready_data, self.cfg, output)
        return round(mine["felt"] + (mine["top"] - mine["felt"]) * (max(1, min(100, strength)) - 1) / 99)

    def _zap_seconds(self, output) -> float:
        """As long as the zap that stung when it was measured."""
        return zap_numbers(self.ready_data, self.cfg, output)["seconds"]

    def _set(self, output, strength: float) -> None:
        self.levels[output.id] = round(strength)
        now = time.monotonic()
        percent = self._percent(output, strength if self._may_come() else min(strength, self.top))
        if now < self.close_until:
            percent = 0
        elif now < self.close_until + CLOSE_BACK_S * self.pace:
            percent = round(percent * (now - self.close_until) / (CLOSE_BACK_S * self.pace))
        if output.id in self.back:
            percent = round(percent * min(1.0, (time.monotonic() - self.back[output.id]) / RAMP_S))
        self._send(output, 0 if self.muted or self.offline.get(output.id) else percent)

    def _send(self, output, percent: int) -> None:
        if self.sent.get(output.id) == percent:
            return
        try:
            self.hub.session_level(output.id, percent)
            self.sent[output.id] = percent
        except Exception as exc:
            self.sent.pop(output.id, None)
            self.note("level failed", output=output.name, why=str(exc)[:80])

    def _all_zero(self) -> None:
        self.climbs.clear()
        self.levels.clear()
        self.sent.clear()
        self._levels_zero()

    def _outputs(self, name: str) -> list:
        return toybox.outputs_at(self.toys, self.cfg, name)

    def _move_climbs(self, now: float) -> None:
        for key, (low, high, began, seconds) in list(self.climbs.items()):
            part = min(1.0, (now - began) / max(0.01, seconds))
            output = self.cfg.output(key)
            self._set(output, low + (high - low) * part)
            if part >= 1:
                self.climbs.pop(key, None)

    # ------------------------------------------------------------ zaps
    def _zapper(self):
        found = toybox.outputs_at(self.toys, self.cfg, "all", "pulse")
        return next((o for o in found if o.id.startswith("pishock:")), found[0] if found else None)

    def _order_zap(self, strength: float, due: float, how: str = "alone") -> dict:
        zap = {"due": due, "strength": strength, "tries": 0, "future": None, "done": "", "why": "", "how": how}
        self.zaps.append(zap)
        return zap

    def _move_zaps(self, now: float) -> None:
        for zap in list(self.zaps):
            if zap["future"] is not None:
                if not zap["future"].done() and now - zap["at"] < 6:
                    continue
                try:
                    ok, text = zap["future"].result(timeout=0)
                except Exception as exc:
                    ok, text = False, f"{type(exc).__name__}: {exc}"
                zap["future"] = None
                self._zap_answer(zap, ok, str(text), now)
                continue
            here = (self.scene, self.visits.get(self.scene))
            if (zap.get("held") and not self.holding) or zap.get("scene", here) != here:
                self.zaps.remove(zap)                    # he breathes, or the scene is over: it doesn't come any more
                continue
            output = self._zapper()
            if now < zap["due"] or output is None:
                continue
            if now - self.last_zap < float(output.gap_s) * self.pace:
                continue                                 # Diara's own gap between two zaps: it comes right after it
            zap["tries"] += 1
            self.last_zap = zap["at"] = now
            percent = self._zap_percent(output, zap["strength"])
            try:
                zap["future"] = self.hub.session_pulse(output.id, percent, self._zap_seconds(output))
                zap["percent"] = percent
                if zap["future"] is None:
                    self._zap_answer(zap, True, "", now)
            except Exception as exc:
                self._zap_answer(zap, False, str(exc), now)

    def _zap_answer(self, zap: dict, ok: bool, text: str, now: float) -> None:
        if ok:
            zap["done"] = "sent"
            self.zap_count["sent"] += 1
            self.note("zap", percent=zap.get("percent"), tries=zap["tries"], how=zap.get("how", ""))
        elif zap["tries"] >= 3:
            zap["done"], zap["why"] = "failed", text[:80]
            self.zap_count["failed"] += 1
            self.note("zap failed", why=text[:80])
        else:
            zap["due"], self.last_zap = now + 1.0, -1e9   # nothing arrived, so no gap is due either
            return
        self.zaps.remove(zap)

    def _drain_zaps(self) -> None:
        if self.zaps:
            self.pump(lambda: not self.zaps, 60.0)

    # ------------------------------------------------------------ the commands
    def speak(self, text: str, tone: str, marks=()) -> str:
        """Say a line; {zap} marks are sent while it is spoken. Events may cut it off (Jump)."""
        self.line = {"tone": tone, "text": text}
        self.say_text = text
        self._publish()
        answer = self.hub.play_speak(text, tone)
        speech = answer.get("speech") if isinstance(answer, dict) else None
        if speech is None:
            return "audio off"
        if marks:
            self.pump(lambda: speech in self._speaking or speech in self._spoken, 45.0)
            length = self._length(text, tone)
            for part, strength in marks:
                self._order_zap(strength, time.monotonic() + part * length * self.pace, "in a line")
        outcome = self.outcome(speech)
        if outcome != "played":
            self.note("line", outcome=outcome)
        return outcome

    def _length(self, text: str, tone: str) -> float:
        try:
            import soundfile
            info = soundfile.info(str(self.hub.play_line_file(text, tone)))
            return float(info.frames) / float(info.samplerate)
        except Exception:
            return len(text.split()) * book.WORDS_S

    def _version(self, step) -> str:
        """One of the versions of a line, not the one said last time."""
        options = book.versions(step.text)
        fresh = [o for o in options if o != self.last_version.get(step.line)] or options
        self.last_version[step.line] = text = self.dice.choice(fresh)
        return text

    def _do_say(self, step, _scene) -> None:
        text = self._version(step)
        self.speak(book.spoken(step, text), step.tone, book.zap_marks(text))

    def _do_task(self, step, scene) -> None:
        text = self._version(step)
        self.task = book.spoken(step, text)
        self.speak(self.task, step.tone, book.zap_marks(text))
        # What the task asks for counts from now on, also while the next lines are still being said.
        for later in scene.steps[scene.steps.index(step) + 1:]:
            if later.verb in ("ready", "ask", "breath", "task"):
                break
            if later.verb == "wait" and later.targets:
                for event, target in later.targets.items():
                    if event != "time":
                        self.watch[event] = (target, time.monotonic())
                self.away.clear()
                break

    def _do_voice(self, step, _scene) -> None:
        outs = self._outputs(step.name)
        version = self._version(step)
        text = book.spoken(step, version)
        path = self.hub.play_line_file(text, step.tone)
        quiet = [o for o in outs if not self.levels.get(o.id)]
        for output in outs if path else ():
            try:
                self.hub.session_pattern(output.id, None, str(path))
            except Exception as exc:
                self.note("voice as vibration failed", why=str(exc)[:80])
        for output in quiet:
            self._set(output, 40)
        try:
            self.speak(text, step.tone, book.zap_marks(version))
        finally:
            for output in quiet:
                self._set(output, 0)
            for output in outs:
                try:
                    self.hub.session_pattern(output.id, *self.chosen.get(output.id, ()))
                except Exception:
                    pass

    def _do_level(self, step, _scene) -> None:
        for output in self._outputs(step.name):
            self.climbs.pop(output.id, None)
            self._set(output, step.number)

    def _rest_of(self, scene, step) -> float:
        """Seconds until this scene ends if nothing happens, with the real length of every recorded line. So a climb
        "to the end" fits whichever voice speaks."""
        total = 0.0
        for later in scene.steps[scene.steps.index(step) + 1:]:
            if later.verb in ("say", "voice", "task"):
                options = book.versions(later.text)
                total += sum(self._length(book.spoken(later, o), later.tone) for o in options) / len(options) + 0.3
            elif later.verb == "wait":
                total += (later.number + max(later.number, later.number2)) / 2
            elif later.verb == "punish":
                total += 3
            elif later.verb in ("ready", "breath"):
                break
        return max(5.0, total)

    def _do_climb(self, step, scene) -> None:
        seconds = step.more["in"] or self._rest_of(scene, step)
        for output in self._outputs(step.name):
            self.climbs[output.id] = (step.number, step.number2, time.monotonic(), seconds * self.pace)

    def _do_recall(self, step, scene) -> None:
        """Bring back the mix that ran when Diara pulled B3 last: the same patterns, the same balance."""
        outs = self._outputs("all")
        levels = self.kept.get("levels") or {o.id: 1 for o in outs}
        most = max(levels.values()) or 1
        seconds = (step.more["in"] or self._rest_of(scene, step)) if step.more["climbs"] else 0
        for output in outs:
            pattern = (self.kept.get("patterns") or {}).get(output.id)
            if pattern:
                try:
                    self.hub.session_pattern(output.id, *pattern)
                    self.chosen[output.id] = pattern
                except Exception as exc:
                    self.note("pattern failed", why=str(exc)[:80])
            share = levels.get(output.id, 0) / most
            self.climbs.pop(output.id, None)
            if seconds:
                self.climbs[output.id] = (step.number * share, step.number2 * share, time.monotonic(), seconds * self.pace)
            else:
                self._set(output, step.number * share)
        self.note("recalled", kept=bool(self.kept))

    def _do_if(self, step, _scene) -> str:
        true = bool(self.kept) if step.name == "kept" else self.slips == 0
        return step.targets["yes" if true else "no"]

    def _do_pattern(self, step, _scene) -> None:
        for output in self._outputs(step.name):
            found = toybox.pattern_for(self.patterns, self.cfg.kinds.get(output.id, ""), step.text)
            if found is None:
                continue
            try:
                self.hub.session_pattern(output.id, found[1], found[2])
                self.chosen[output.id] = (found[1], found[2])
            except Exception as exc:
                self.note("pattern failed", why=str(exc)[:80])

    def _do_zap(self, step, _scene) -> None:
        self._order_zap(step.number, time.monotonic())

    def _do_zaps(self, step, scene) -> None:
        """Some zaps at moments nobody knows, within the next seconds, as long as this scene lasts."""
        now, within = time.monotonic(), step.more["in"] or self._rest_of(scene, step)
        for _ in range(int(step.number)):
            zap = self._order_zap(step.more["at"], now + self.dice.uniform(0.05, 1) * within * self.pace, "surprise")
            zap["scene"] = (scene.name, self.visits.get(scene.name))

    def _do_punish(self, step, _scene) -> None:
        """Always arrives: tried three times, then as e-stim, then as debt."""
        self.free = False
        self._down.pop("B2", None)                       # a hold that began before can't refuse it
        zap = self._order_zap(step.number, time.monotonic(), "punishment")
        self.pump(lambda: bool(zap["done"]), 45.0)
        if zap["done"] == "sent":
            return
        if zap in self.zaps:
            self.zaps.remove(zap)
        burst = [o for o in self.cfg.outputs if o.role == "level" and self.cfg.kinds.get(o.id) == "coyote"
                 and o.ceiling > 0 and toybox.place_of(self.toys, o.name) != "not used"
                 and self.hub.output_connected(o.id)]
        if burst:
            before = {o.id: self.levels.get(o.id, 0) for o in burst}
            for output in burst:
                self._set(output, 100)
            self.wait(BURST_S)
            for output in burst:
                self._set(output, before[output.id])
            self.note("punished with e-stim")
            return
        self.ledger.change("debt", 2, step.text or "a punishment still owed")
        self.note("punishment on the debt")
        self.speak("That one goes on your debt.", "scold")

    def _do_debt(self, step, _scene) -> None:
        self.ledger.change("debt", int(step.number), step.text)
        self.note("debt", change=int(step.number))

    def _do_on(self, step, _scene) -> None:
        for event, target in step.targets.items():
            self.watch[event] = (target, time.monotonic())
            self.away.clear()

    def _do_wait(self, step, _scene) -> str:
        extra = {e: t for e, t in step.targets.items() if e != "time"}
        for event, target in extra.items():
            if self.watch.get(event, ("",))[0] != target:        # else it counts since the task
                self.watch[event] = (target, time.monotonic())
                self.away.clear()
        seconds = self.dice.uniform(step.number, step.number2) if step.number2 else step.number
        self.left_until = time.monotonic() + seconds * self.pace
        self.counting = "" if step.number2 or not step.targets else "wait"     # a surprise shows no clock
        self._publish()
        try:
            self.pump(None, seconds * self.pace)
        finally:
            self.counting = ""
        for event in extra:
            self.watch.pop(event, None)
        return step.targets.get("time", "")

    def _do_breath(self, step, scene) -> None:
        """Pay with held breath: button two is held as long as the breath is. The clock, the climb and the zaps run
        only then; between holds the strength stays. Letting go is never answered with anything."""
        more, now = step.more, time.monotonic()
        total = min(more["cap"], step.number + step.number2 * self.ledger.debt)
        held = min(self.breath.get(scene.name, 0.0), total)
        outs = self._outputs(step.name)
        for output in outs:
            self.climbs.pop(output.id, None)
            self._set(output, more["from"] + (more["to"] - more["from"]) * held / total)
        points = sorted(p for p in (self.dice.uniform(0.06, 0.97) * total for _ in range(more["zaps"])) if p > held)
        calls = {k: self.dice.sample(v, len(v)) for k, v in scene.calls.items()}
        said = {k: 0 for k in calls}
        speech, quiet_since, last, rest_since, squirmed, began = None, now, now, now, -1e9, 0.0
        self.counting, self.breath_left = "breath", total - held
        self.note("breath owed", seconds=round(total), debt=self.ledger.debt)
        try:
            while held < total:
                self.pump(None, 0.05)
                now, passed, last = time.monotonic(), time.monotonic() - last, time.monotonic()
                down, rows = self._down.get("B2"), self.readings["B2"]
                holding = down is not None and now - down >= 0.25 * self.pace and bool(rows) and now - rows[-1][0] < 1.0
                if holding != self.holding:
                    self.holding, quiet_since = holding, now
                    if holding:
                        began = held
                    else:
                        rest_since = now
                        self.note("held", seconds=round(held - began, 1))
                    self._publish()
                if holding:
                    held = min(total, held + passed / self.pace)
                    self.breath_left = total - held
                    self.breath[scene.name] = held
                    for output in outs:
                        self._set(output, more["from"] + (more["to"] - more["from"]) * held / total)
                    output = self._zapper()
                    free = output is not None and not self.zaps and now - self.last_zap >= float(output.gap_s) * self.pace
                    if free and points and held >= points[0]:
                        points.pop(0)
                        self._order_zap(more["at"], now, "while holding")["held"] = True
                    elif free and more["squirm"] and now - squirmed > 6 * self.pace and self._squirms(down, now):
                        squirmed = now
                        self._order_zap(more["squirm"], now, "squirming")["held"] = True
                elif now - rest_since > IDLE_S * max(self.pace, 0.05):
                    self.stop("stopped: nobody holds button two any more")
                    raise Stopped
                kind = "taunt" if holding else "hurry"
                if speech is not None and speech in self._spoken:
                    speech, quiet_since = None, now
                if speech is None and calls.get(kind) and now - quiet_since > (4 if holding else 6) * self.pace:
                    line = calls[kind][said[kind] % len(calls[kind])]
                    said[kind] += 1
                    speech = self._start_line(line)
                    quiet_since = now
        finally:
            self.counting, self.holding = "", False
            self._down.pop("B2", None)                   # still down: that is no refusal of what comes next
        self.note("breath paid", seconds=round(total), last=round(held - began, 1))
        if self.ledger.debt:
            self.ledger.change("debt", -self.ledger.debt, "paid with his breath")
        if speech is not None:
            self.outcome(speech)

    def _start_line(self, step):
        text = book.spoken(step, self._version(step))
        self.line, self.say_text = {"tone": step.tone, "text": text}, text
        answer = self.hub.play_speak(text, step.tone)
        return answer.get("speech") if isinstance(answer, dict) else None

    def _do_ask(self, step, _scene) -> str:
        self.asking = True
        try:
            for attempt in range(2):
                self.speak(book.spoken(step) if attempt == 0 else "One press for yes, two presses for no.", "neutral")
                count = self.answer(8.0)
                if count in (1, 2):
                    answer = "yes" if count == 1 else "no"
                    self.note("answer", answer=answer)
                    return step.targets[answer]
        finally:
            self.asking = False
        self.note("answer", answer="none")
        return step.targets.get("none", step.targets["no"])

    def _do_ready(self, step, _scene) -> None:
        self._ready(step.name)

    def _ready(self, position: str) -> None:
        """Wait for button two, then take how the buttons are held now as the starting point."""
        self.position = ""
        self.counting = "ready"
        self._publish()
        try:
            for _ in range(6):
                since = time.monotonic() - 0.7 * self.pace
                if self.pump(lambda: bool(self.pressed("B2", since)), READY_AGAIN_S * self.pace):
                    break
                self.speak(self.task, "neutral")
            else:
                self.stop("stopped: nobody pressed button two")
                raise Stopped
        finally:
            self.counting = ""
        if position == "press":
            return
        if position == "hook":
            self.pump(lambda: "B3" in self._down, 6.0 * self.pace)
        self._down.pop("B2", None)
        self.wait(1.0)
        now = time.monotonic()
        for label in POSITIONS[position][1]:
            rows = [r[1] for r in self.readings[label] if r[0] >= now - 0.8 * max(self.pace, 0.2)]
            if rows:
                self.home[label] = middle(rows)
        self.position, self.settled = position, now
        self.away.clear()
        self.note("ready", position=position)

    def _do_go(self, step, _scene) -> str:
        return self.dice.choice(step.ways)

    def _do_mix(self, step, _scene) -> str:
        """Untested ideas in the middle, then on to what works."""
        idea = pick_idea(self.story, self.dice, self.mixed) if len(self.mixed) < step.number else ""
        if not idea:
            return step.ways[0]
        self.mixed.append(idea)
        played = ideas().get(self.story.title, {}).get(idea, {}).get("played", 0)
        note_idea(self.story.title, idea, idea=self.story.ideas()[idea], played=played + 1)
        self.note("idea", name=idea, played=played + 1)
        return idea

    def _do_end(self, _step, _scene) -> str:
        return "end"

    # ------------------------------------------------------------ refusing, losing a button, the end
    def _refused(self) -> None:
        cost = self.story.refusal
        if cost:
            self.ledger.change("debt", cost, f"refused in {self.story.title}")
        self.speak(self.story.headers.get("refused") or "Refused. That goes on your debt.", "scold")
        self.pump(lambda: "B2" not in self._down, 10.0)

    def _come_back(self, levels: dict) -> bool:
        label, position = self.lost_label, self.position
        paused = time.monotonic()
        number = {"B1": "one", "B2": "two", "B3": "three", "B4": "four"}[label]
        self._all_zero()
        self.hub.play_stop()
        self.note("button lost", button=label)
        self.state = "paused"
        self.speak(f"Pause. Button {number} is gone, and everything is off. Press and hold it for a few seconds to wake it."
                   + ("" if label == "B2" else " Or press button two three times if you are done."), "neutral")

        def here():
            seen = self.seen.get(label, 0.0)
            return label not in self.cut and seen > paused and time.monotonic() - seen < 1.5
        self.pump(lambda: here() or self._has_come(time.monotonic()), LOST_WAIT_S * self.pace)
        if not here():
            return False                                 # done, or it stays gone: the story still ends well
        self.state = "playing"
        self.note("button back", button=label)
        if position:
            self.speak(f"It is back. {self.task} Press button two when you are ready.", "neutral")
            self._ready(position)
        for key, strength in levels.items():
            if self.cfg.output(key) is not None:
                self._set(self.cfg.output(key), strength)
        return True

    def _how_strong(self) -> None:
        """His word on the strength sets the next story: 10 points down or up, 20 down when it ended too early."""
        self.task = "Just right: 1 press.   Too strong: 2 presses.   Too weak: 3 presses."
        self.speak(HOW_STRONG, "neutral")
        answer = {1: "right", 2: "too strong", 3: "too weak"}.get(self.answer(12.0), "")
        before = toybox.load()["strength"]
        change = {"too strong": -20 if self.muted or self.finished else -10, "too weak": 10}.get(answer, 0)
        after = max(toybox.STRENGTHS[0], min(toybox.STRENGTHS[-1], before + change))
        self.note("strength", answer=answer, was=before, next=after)
        if after != before:
            toybox.save({**toybox.load(), "strength": after})
            self.speak(WEAKER if after < before else STRONGER, "neutral")
        elif answer == "too weak":
            self.speak(AT_THE_TOP, "neutral")

    def _debrief(self) -> None:
        self.state = "debrief"
        for scene in self.mixed:
            idea = self.story.ideas()[scene]
            self.task = f"{idea[:1].upper() + idea[1:]}: again?   Yes: 1 press.   No: 2 presses."
            wanted = self.yes(idea_question(idea))
            if wanted is not None:
                note_idea(self.story.title, scene, again="yes" if wanted else "no")
            self.note("again", idea=scene, answer=wanted)
        self._how_strong()
        self.task = "Keep: 1 press.   Change: 2 presses.   Remove: 3 presses."
        self.speak(HOW_WAS_IT, "neutral")
        self.verdict = VERDICTS.get(self.answer(12.0), "")
        if self.verdict:
            set_verdict(self.story.title, self.verdict)
            self.speak(ANSWERS[self.verdict], "neutral")


def idea_question(idea: str) -> str:
    return f"{idea[:1].upper() + idea[1:]}. Do you want that again another time? One press for yes, two presses for no."


def every_line(story) -> list[dict]:
    """All a story says: its own lines and the questions afterwards."""
    return ([{"text": t, "tone": tone} for t, tone in story.lines()]
            + [{"text": idea_question(i), "tone": "neutral"} for i in story.ideas().values()]
            + [{"text": t, "tone": tone} for t, tone in (*story.side_lines(), *OWN_LINES)])


def report() -> str:
    """Everything measured, for the engineer: no lines of any story."""
    import json
    from .devicetest import DeviceTest
    from .ready import GettingReady
    toys = toybox.load()
    return json.dumps({"device_test": {k: [v["state"], v["detail"]] for k, v in DeviceTest.load().items()},
                       "ready": GettingReady.load(), "toys": toys, "last_story": load_json(last_run_path()),
                       "verdicts": notes(), "ideas": ideas()}, indent=1, ensure_ascii=False)
