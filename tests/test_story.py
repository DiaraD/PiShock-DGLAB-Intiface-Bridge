"""Stories: reading, checking every way through, and playing them against a simulated person."""
import random
import time

import pytest

from pishock_bridge.session import ready, story, storyplay, toys
from pishock_bridge.session.ledger import Ledger
from pishock_bridge.session.ready import GettingReady, angle_limit
from test_device_test import Person, Voice
from test_hub import wait_until
from test_session_runner import COYOTE, OPOSSUM_A, PAWS, configure, press, shub  # noqa: F401 (fixture)

PACE = 0.12
HEAD = "title: T\n[start]\ntask: Lie down and press button two.\nready hands-up\n"


def problems(text):
    return " / ".join(story.check(story.parse(text))["problems"])


# ---------------------------------------------------------------- reading and checking
def test_the_test_round_is_playable_and_every_command_is_read():
    book = story.load("Test round")
    result = story.check(book)
    assert result["ok"] and not result["hints"], result
    assert "always ended" in result["summary"]
    assert all("{" not in text for text, _tone in book.lines())


def test_a_line_is_read_the_ways_a_writer_types_it():
    book = story.parse(HEAD + 'say "Hands up."\nsay scold "No."\nsay: praise me: now\nsay tease: A {zap} b {zap 80}\nend')
    says = [(s.tone, story.spoken(s)) for s in book.scenes["start"].steps if s.verb == "say"]
    assert not book.problems
    assert says == [("tease", "Hands up."), ("scold", "No."), ("tease", "praise me: now"), ("tease", "A b")]
    marks = story.zap_marks("A {zap} b {zap 80}")
    assert [m[1] for m in marks] == [30, 80] and 0 < marks[0][0] < marks[1][0] <= 1


@pytest.mark.parametrize("text, expected", [
    (HEAD + "-> nowhere", "no scene [nowhere]"),
    (HEAD + "say: hi", "no way out"),
    (HEAD + "end\nsay: hi\nend", "nothing after this line"),
    (HEAD + "-> b\n[b]\nsay: x\n-> start", "round forever"),
    (HEAD + "-> b\n[b]\nmax 2 -> c\n-> c\n[c]\nmax 2 -> b\n-> b", "circle"),
    ("title: T\n[start]\nwait 5: press -> start, time -> x\n[x]\nend", "what to do"),
    ("title: T\n[start]\ntask: Do it.\nwait 5: left -> x, time -> x\n[x]\nend", "isn't in position"),
    # after lowering a hand the position is gone until the next ready
    (HEAD.replace("press", "lower your left hand or press") + "wait 5: left -> b, time -> c\n[b]\ntask: Hold.\nwait 5: moved -> c, time -> c\n[c]\nend", "isn't in position"),
    (HEAD + "dance\nend", "unknown command"),
    (HEAD + "say cold: x\nend", "unknown tone"),
    (HEAD + "ask: Really? | yes -> start\nend", "both yes"),
    (HEAD + "wait 5: tug -> x, time -> x\n[x]\nend", "doesn't tell him to pull"),
    ("title: T\n[start]\ntask: Lie down.\nready hands-up\nend", "doesn't say to press"),
    (HEAD + "say: {Good.} Boy.\nend", "braces"),
    ("[start]\nend", "no title"),
])
def test_mistakes_are_named_with_their_line(text, expected):
    assert expected in problems(text), problems(text)


def test_every_circle_allowed_by_max_ends():
    text = HEAD + "-> b\n[b]\nmax 3 -> c\n-> b\n[c]\nend"
    assert not problems(text)


def test_gear_that_is_missing_or_clashes_is_named(shub):  # noqa: F811
    configure(shub)
    cfg = shub.session_config()
    cfg.kinds = {o.id: shub._output_family(o.id) for o in cfg.outputs}
    mine = {"places": {"estim-b": "inside"}, "today": ["cage", "plug"]}
    text = "title: T\nneeds: magic wand\n[start]\ntask: Lie down.\nready hands-up\nlevel tip 20\nlevel neck 5\nlevel moon 3\nend"
    result = story.check(story.parse(text), cfg, mine, {})
    assert any('nothing is set up at "neck"' in p for p in result["problems"])
    assert any('called "moon"' in p for p in result["problems"]) and not any('"tip"' in p for p in result["problems"])
    hints = " ".join(result["hints"])
    assert "cage" in hints and "inside" in hints and "isn't measured yet" in hints and "magic wand" in hints


def test_a_pasted_story_is_kept_and_listed(shub):  # noqa: F811
    story.keep("Here it is:\n**MY NIGHT**\n```\ntitle: My Night\n[start]\nsay: Hello.\nend\n```")
    assert "My Night" in story.shelf() and (story.folder() / "my-night.txt").exists()
    with pytest.raises(ValueError):
        story.keep("just some words")


# ---------------------------------------------------------------- limits from measurements
def test_limits_lie_between_staying_and_leaving():
    limit, stay, leave = angle_limit([0, 4, 22, 20], [74, 71, 73])
    assert stay == 22 and leave >= 71 and stay < limit < leave
    assert angle_limit([30, 35, 40], [44, 45])[0] is None and angle_limit([0], [9])[0] is None


# ---------------------------------------------------------------- a person for getting ready and for stories
class Player(Person):
    """Does what the voice says, in the words of getting ready and of the test round."""

    def __init__(self, hub, **how):
        self.refuse = how.pop("refuse", True)
        self.drop = how.pop("drop", 0)               # how often the hands come down when they shouldn't
        self.choose = how.pop("choose", 1)
        self.wobbly = how.pop("wobbly", False)
        self.stings_at = how.pop("stings_at", 15)
        self.verdict = how.pop("verdict", 1)
        self.body = self.UP
        self.pull = False
        super().__init__(hub, **how)

    def _stream(self):
        while not self.over:
            for n, angle in ((1, self.angle[1]), (2, self.angle[2]), (3, self.body), (4, self.UP)):
                self.hub._dg_event("pawprint", (PAWS[n], "raw", {
                    "pressed": False, "acceleration": self.motion, "angle": list(angle), "voltage": 0, "sequence": 0,
                    "tilt": 0}))
            self.hub.bus.publish("hear.level", {"db": self.db, "muted": False})
            time.sleep(0.01)

    def hold(self, n, seconds):
        press(self.hub, n)
        time.sleep(seconds)
        press(self.hub, n, False)

    def hear(self, text):
        import threading
        if self.deaf:
            return
        self.motion = 4
        if "but turn your wrists" in text or "shift your weight" in text:
            self.motion = 20
            self.angle = {1: (0, 75 if self.wobbly else 8, 95), 2: (0, 8, 95)}
        elif "Lower only your left" in text:
            self.angle[1], self.angle[2] = self.DOWN, self.UP
        elif "only your right hand" in text:
            self.angle[1], self.angle[2] = self.UP, self.DOWN
        elif "And back up" in text or "Rest your hands" in text:
            self.angle = {1: self.UP, 2: self.UP}
        elif "stand up." in text and "Now" in text:
            self.body = self.DOWN
        elif "Now take your hands off" in text:
            press(self.hub, 4, False)
        elif "over the hook" in text:
            press(self.hub, 4)
            self.tap(2)
        elif "Did that sting" in text:
            self.tap(2, 1 if self.hub.service.pulses[-1][2] >= self.stings_at else 2)
        elif "Press button two when you feel it" in text:
            threading.Thread(target=lambda: [time.sleep(0.9) or self.tap(2) for _ in range(3)], daemon=True).start()
        elif "Keep both hands up until" in text and self.drop:
            self.drop -= 1
            self.angle[1] = self.DOWN
        elif "Lower your left hand for slow" in text:
            if self.choose:
                self.angle[self.choose] = self.DOWN
        elif "almost too much" in text:
            threading.Timer(0.3, self.tap, (2,)).start()
        elif "try refusing me" in text and self.refuse:
            threading.Timer(0.1, self.hold, (2, 0.6)).start()
        elif text.startswith("The story is over"):
            self.tap(2, self.verdict)
        elif "every instruction" in text:
            self.tap(2)
        elif "ress button two" in text:
            self.angle = {1: self.UP, 2: self.UP}
            self.body = self.UP
            self.tap(2)


@pytest.fixture
def play(shub, monkeypatch):  # noqa: F811
    configure(shub)
    monkeypatch.setattr(Voice, "status", lambda self: {"mic": True, "tts": True})
    shub.patterns_used = []
    monkeypatch.setattr(shub, "session_pattern", lambda *a: shub.patterns_used.append(a))
    people = []

    def go(kind="story", title="Test round", parts=None, scene="", dice=1, **how):
        people.append(Player(shub, **how))
        shub.audio = Voice(shub, people[-1])
        if kind == "ready":
            shub.start_getting_ready(parts, pace=PACE)
        else:
            shub.start_story(title, scene, pace=PACE, dice=random.Random(dice))
        shub.device_test.person = people[-1]
        return shub.device_test
    yield go
    for p in people:
        p.over = True
    if shub.device_test is not None:
        shub.device_test.stop()
        shub.device_test.thread.join(3)


def ended(run, seconds=60):
    return wait_until(lambda: not run.running, seconds)


def happened(run, what):
    return [entry for entry in run.log_lines if entry[2] == what]


# ---------------------------------------------------------------- getting ready
def test_getting_ready_measures_every_part(play, shub):  # noqa: F811
    run = play("ready", )
    assert ended(run, 120)
    states = {k: v["state"] for k, v in run.results.items()}
    assert states == {k: "pass" for k, _t in ready.PARTS}, {k: v["detail"] for k, v in run.results.items()}
    hands = run.results["hands-up"]["numbers"]
    assert 8 < hands["limits"]["B1"] < 90 and hands["fidget"] >= 8
    assert set(hands["flow"]) == {"B1", "B2", "B3", "B4"}            # all four at once
    assert run.results["zaps"]["numbers"]["sting"] >= 10
    feel = run.results["estim"]["numbers"]["feel"]
    assert set(feel) == {"estim-a", "estim-b"} and all(0 < f["felt"] <= f["good"] <= f["top"] for f in feel.values())
    assert GettingReady.load().keys() == run.results.keys()


def test_movements_that_look_alike_are_not_passed(play):
    run = play("ready", parts=["hands-up"], wobbly=True)
    assert ended(run)
    assert run.results["hands-up"]["state"] == "fail" and "left" in run.results["hands-up"]["detail"]


def test_zaps_that_never_sting_say_what_to_raise(play):
    run = play("ready", parts=["zaps"], stings_at=1000)
    assert ended(run)
    assert run.results["zaps"]["state"] == "fail" and "raise Max" in run.results["zaps"]["detail"]


# ---------------------------------------------------------------- playing
def test_someone_who_obeys_gets_through_the_whole_story(play, shub):  # noqa: F811
    run = play()
    assert ended(run), run.snapshot()
    assert run.error == ""
    seen = [entry[1] for entry in happened(run, "scene")]
    assert seen == ["start", "hold", "choose", "slow", "up", "close", "edge", "refusing", "question", "done"]
    assert [e[3]["event"] for e in happened(run, "event")] == ["left", "press", "refused"]
    assert run.ledger.debt == run.debt_before + 1 and run.verdict == "keep"
    assert len(shub.service.pulses) == 1 and any(p[2] == "voice.wav" for p in shub.patterns_used if len(p) > 2)
    assert not run.levels and storyplay.notes()["Test round"]["verdict"] == "keep"
    text = storyplay.report()
    assert "last_story" in text and "Look at you" not in text       # what happened, never the lines


def test_hands_that_come_down_are_punished_every_time_and_it_still_ends(play, shub):  # noqa: F811
    run = play(drop=9, choose=2)
    assert ended(run)
    seen = [entry[1] for entry in happened(run, "scene")]
    assert seen.count("dropped") == 3 and "fast" in seen and seen[-1] == "done"
    assert len(shub.service.pulses) >= 3 and run.zap_count["failed"] == 0


def test_someone_who_chooses_nothing_gets_the_masters_choice(play):
    run = play(choose=0, refuse=False, verdict=3)
    assert ended(run)
    seen = [entry[1] for entry in happened(run, "scene")]
    assert "mine" in seen and ("slow" in seen or "fast" in seen) and run.ledger.debt == run.debt_before
    assert run.verdict == "remove"


def test_a_punishment_arrives_even_when_the_pishock_does_not(play, shub):  # noqa: F811
    story.keep("title: P\n[start]\ntask: Press button two.\nready press\npunish 50: test\nend")
    run = play(title="P")

    def gone(*_a):
        raise ConnectionError("PiShock is not connected")
    shub.service.pulse = gone
    assert ended(run)
    assert happened(run, "zap failed") and happened(run, "punished with e-stim")
    shub.dg_status[COYOTE] = "Offline"
    run = play(title="P")
    assert ended(run)
    assert happened(run, "punishment on the debt") and run.ledger.debt == run.debt_before + 2


def test_strengths_stay_inside_diaras_range(play, shub):  # noqa: F811
    from pishock_bridge.session.live import save_json
    save_json(ready.results_path(), {"zaps": {"state": "pass", "numbers": {"sting": 12}},
                                     "estim": {"state": "pass", "numbers": {"feel": {"estim-a": {
                                         "felt": 5, "good": 15, "top": 25}}}}})
    story.keep("title: S\n[start]\ntask: Press button two.\nready press\nwait 60\nend")
    run = play(title="S")
    out = {o.name: o for o in run.cfg.outputs}
    assert [run._percent(out["estim-a"], s) for s in (0, 1, 50, 100)] == [0, 5, 15, 25]
    assert run._percent(out["vibe-a"], 100) == out["vibe-a"].ceiling
    assert run._zap_percent(out["shock"], 1) == 12 and run._zap_percent(out["shock"], 100) == out["shock"].ceiling


def test_a_lost_button_pauses_and_the_scene_starts_again(play, shub, monkeypatch):  # noqa: F811
    monkeypatch.setattr(storyplay, "LOST_S", 0.5)
    story.keep("title: L\n[start]\ntask: Press button two.\nready hands-up\nlevel vibe 50\n-> on\n[on]\n"
               "task: Keep still.\nwait 20\nend")
    run = play(title="L")
    assert wait_until(lambda: run.scene == "on" and run.position == "hands-up", 20)
    run.person.over = True                            # the buttons go silent
    assert wait_until(lambda: run.state == "paused", 10) and not run.levels
    again = Player(shub)
    run.person2 = again
    shub.audio.person = again
    assert wait_until(lambda: happened(run, "button back"), 20)
    assert ended(run, 30)
    again.over = True
    assert run.error == "" and [e[1] for e in happened(run, "scene")] == ["start", "on", "on"]


def test_b1_stops_a_story_and_everything_is_off(play, shub):  # noqa: F811
    run = play()
    assert wait_until(lambda: run.scene == "hold" and run.climbs, 20)
    press(shub, 1)
    assert ended(run, 5) and run.error == "stopped with B1"
    press(shub, 1, False)
    assert shub.service.stops and not shub.ble_manager.managers[OPOSSUM_A].level("A")


def test_the_safeword_stops_and_skip_costs_nothing(play, shub):  # noqa: F811
    run = play()
    assert wait_until(lambda: run.scene == "hold", 20)
    shub.story_skip()
    assert wait_until(lambda: run.scene == "choose", 5) and run.ledger.debt == run.debt_before
    shub.bus.publish("hear.text", {"text": "red.", "confidence": 0.9})
    assert ended(run, 5) and "safeword" in run.error


def test_it_can_start_again_at_the_scene_it_was_stopped_in(play):
    run = play(scene="question")
    assert ended(run)
    assert [e[1] for e in happened(run, "scene")] == ["question", "done"]


def test_a_story_with_a_mistake_does_not_start(play, shub):  # noqa: F811
    story.keep(HEAD.replace("title: T", "title: Bad") + "-> nowhere")
    with pytest.raises(ValueError, match="nowhere"):
        play(title="Bad")
    assert shub.device_test is None


def test_a_run_whose_thread_hangs_releases_everything(play, shub):  # noqa: F811
    run = play()
    assert wait_until(lambda: run.scene == "hold", 20)
    stops = len(shub.service.stops)
    shub._watch_live(time.monotonic() + 7)
    assert len(shub.service.stops) > stops and ended(run, 5)


def test_toys_name_the_output_at_a_place(shub):  # noqa: F811
    configure(shub)
    cfg = shub.session_config()
    mine = {"places": {"vibe-a": "base", "vibe-b": "tip", "estim-b": "not used"}, "today": []}
    assert [o.name for o in toys.outputs_at(mine, cfg, "tip")] == ["vibe-b"]
    assert [o.name for o in toys.outputs_at(mine, cfg, "estim")] == ["estim-a"]
    assert {o.name for o in toys.outputs_at(mine, cfg, "all")} == {"vibe-a", "vibe-b", "estim-a"}
    assert Ledger is not None


def test_the_writers_guide_shows_only_commands_that_exist():
    """Every example in docs/STORIES.md must be read by the bridge: the Master writes from it."""
    import re
    from pathlib import Path
    guide = (Path(__file__).parent.parent / "docs" / "STORIES.md").read_text(encoding="utf-8")
    table = guide.split("## Commands")[1].split("NAME is a place")[0]
    examples = [m.replace("\\|", "|").replace("TONE", "tease").replace("NAME", "vibe").replace(": text", ": Some text")
                for m in re.findall(r"^\| `(.+?)` \|", table, re.M)]
    assert len(examples) >= 18
    for example in examples:
        assert not story.parse(f"title: T\n[x]\n{example}").problems, example
