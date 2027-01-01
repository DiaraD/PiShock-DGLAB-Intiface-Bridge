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
        self.legs = 0
        super().__init__(hub, **how)

    def _stream(self):
        while not self.over:
            run = self.hub.device_test          # like the real buttons: movement only from those in movement mode
            moving = run.raw_now if run is not None else {"B1", "B2", "B3", "B4"}
            for n, angle in ((1, self.angle[1]), (2, self.angle[2]), (3, self.UP), (4, self.body)):
                if f"B{n}" not in moving:
                    self.hub._dg_event("pawprint", (PAWS[n], "heartbeat", {"source": "ping"}))
                    continue
                self.hub._dg_event("pawprint", (PAWS[n], "raw", {
                    "pressed": False, "acceleration": self.legs if n == 4 and self.legs else self.motion, "angle": list(angle), "voltage": 0, "sequence": 0,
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
        self.motion, self.legs = 4, 0
        if "Now squirm" in text:
            self.legs = 60
        elif "but turn your wrists" in text or "shift your weight" in text:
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
            press(self.hub, 3, False)
        elif "over the hook" in text:
            press(self.hub, 3)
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
        elif "Are you close?" in text:
            self.tap(2, getattr(self, "close", 1))
        elif "How strong was it" in text:
            self.tap(2, getattr(self, "strong", 1))
        elif "again another time" in text:
            self.tap(2, getattr(self, "idea", 1))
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
    save_json(ready.results_path(), {"zaps": {"state": "pass", "numbers": {"sting": 12, "real": True}},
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


MIXED = ("title: M\n[start]\ntask: Lie down and press button two.\nready press\n-> mix\n[mix]\nmix 2 -> last\n"
         "[a]\ntry: idea a\nsay: A.\n-> mix\n[b]\ntry: idea b\nsay: B.\n-> mix\n[c]\ntry: idea c\nsay: C.\n-> mix\n"
         "[last]\nsay: Last.\nend")


def test_experiments_are_shuffled_in_untried_first_and_a_no_stays_out(play):
    assert story.check(story.parse(MIXED))["ok"]
    assert "nothing to mix" in problems("title: M\n[a]\nmix 2 -> b\n[b]\nend")
    assert "round forever" in problems(MIXED.replace("say: Last.\nend", "say: Last.\n-> mix"))
    story.keep(MIXED)
    run = play(title="M")                             # one press for every question: again, and keep
    run.person.idea = 2
    assert ended(run)
    scenes = [e[1] for e in happened(run, "scene")]
    first = [s for s in scenes if s in "abc"]
    assert len(first) == 2 and scenes[-1] == "last" and len(set(first)) == 2
    known = storyplay.ideas()["M"]
    assert all(known[s]["played"] == 1 and known[s]["again"] == "no" for s in first)
    run = play(title="M", dice=5)
    run.person.idea = 1
    assert ended(run)
    left = (set("abc") - set(first)).pop()
    assert [e[1] for e in happened(run, "scene") if e[1] in "abc"] == [left]
    assert storyplay.ideas()["M"][left]["again"] == "yes" and "idea" in storyplay.report()


PAY = ("title: Pay\n[start]\ntask: Lie down and press button two.\nready press\n-> pay\n[pay]\n"
       "task: Hold button two for as long as you hold your breath.\n"
       "breath 20 plus 10 per debt up to 60: climb all 40 to 100, zaps 4 at 50, squirm 60\n"
       "taunt: Climb.\nhurry scold: Again.\n-> out\n[out]\nlevel all 0\nend")


def test_breath_is_paid_only_while_the_button_is_held(play, shub):  # noqa: F811
    assert story.check(story.parse(PAY))["ok"]
    assert "say to hold" in problems(PAY.replace("Hold button two for", "Press for"))
    assert "write it as" in problems(PAY.replace("climb all 40 to 100, ", ""))
    story.keep(PAY)
    Ledger.load(__import__("pishock_bridge.session.runner", fromlist=["x"]).ledger_path()).change("debt", 2, "test")
    for output in shub.settings.session["outputs"]:
        output["gap_s"] = 1
    run = play(title="Pay")
    assert wait_until(lambda: run.counting == "breath", 20)
    out = next(o for o in run.cfg.outputs if o.name == "vibe-a")
    time.sleep(0.4)
    assert run.breath_left == 40 and run.levels[out.id] == 40              # nothing runs while he breathes
    rest_zaps = len(shub.service.pulses)
    run.person.hold(2, 1.2)                                               # far over the two seconds of a refusal
    assert wait_until(lambda: not run.holding, 3)
    left, level = run.breath_left, run.levels[out.id]
    assert left < 40 and 40 < level < 100 and run.scene == "pay"
    time.sleep(0.5)
    assert run.breath_left == left and run.levels[out.id] == level         # and nothing drops either
    assert wait_until(lambda: "Again." in shub.audio.lines, 5)
    run.person.deaf, run.person.legs = True, 60      # squirms on, whatever is said
    press(shub, 2)
    assert ended(run, 30)
    press(shub, 2, False)
    assert run.error == "" and [e[1] for e in happened(run, "scene")] == ["start", "pay", "out"]
    assert run.ledger.debt == 0 and len(shub.service.pulses) > rest_zaps
    assert {e[3]["how"] for e in happened(run, "zap")} >= {"while holding", "squirming"}
    assert "Climb." in shub.audio.lines and not happened(run, "event")


def test_no_zap_comes_after_letting_go(play, shub):  # noqa: F811
    story.keep(PAY.replace("zaps 4 at 50, squirm 60", "zaps 0"))
    run = play(title="Pay")
    assert wait_until(lambda: run.counting == "breath", 20)
    run._order_zap(50, time.monotonic(), "while holding")["held"] = True    # its moment passes just as he lets go
    time.sleep(0.4)
    assert not run.zaps and not shub.service.pulses


def test_nobody_holding_ends_it(play, monkeypatch):
    monkeypatch.setattr(storyplay, "IDLE_S", 6.0)
    story.keep(PAY)
    run = play(title="Pay")
    assert ended(run, 30) and "nobody holds" in run.error


def test_a_pull_that_nothing_waits_for_means_i_like_this(play, shub):  # noqa: F811
    run = play()
    assert wait_until(lambda: run.scene == "hold" and run.levels, 20)
    run.person.tap(3)
    assert wait_until(lambda: happened(run, "liked"), 3)
    assert run.scene == "hold" and happened(run, "liked")[0][3]["levels"]


def test_legs_that_squirm_lead_on(play):
    story.keep("title: Legs\n[start]\ntask: Keep your legs still. Press button two.\nready hands-up\n"
               "wait 60: legs -> caught, time -> out\n[caught]\nsay: Caught.\n-> out\n[out]\nend")
    run = play(title="Legs")
    assert "B4" in run.raw_labels and wait_until(lambda: run.counting == "wait", 20)
    time.sleep(0.3)
    assert not happened(run, "event")
    run.person.legs = 60
    assert ended(run) and [e[1] for e in happened(run, "scene")] == ["start", "caught", "out"]


def test_versions_random_waits_and_zaps_that_nobody_can_foresee(play, shub):  # noqa: F811
    text = ("title: V\n[start]\ntask: Press button two.\nready press\nsay: One. || Two. {zap 40} Three.\nwait 1 to 4\n-> b\n"
            "[b]\nsay: Now.\nzaps 2 at 60 in 20\nwait 40\n-> c\n[c]\nzaps 5 at 60 in 600\nwait 3\nend")
    book = story.parse(text)
    assert story.check(book)["ok"] and {("One.", "tease"), ("Two. Three.", "tease")} <= set(book.lines())
    assert "write it as" in problems(text.replace("zaps 2 at 60 in 20", "zaps many"))
    for output in shub.settings.session["outputs"]:
        output["gap_s"] = 1
    story.keep(text)
    run = play(title="V")
    assert ended(run)
    surprises = [e for e in happened(run, "zap") if e[3]["how"] == "surprise"]
    assert len([e for e in surprises if e[1] == "b"]) == 2          # and those of [c] end with their scene
    assert len(surprises) < 7 and not run.zaps
    step = book.scenes["start"].steps[2]
    said = [run._version(step) for _ in range(6)]
    assert all(a != b for a, b in zip(said, said[1:]))


def test_the_story_brings_back_what_he_liked(play, shub):  # noqa: F811
    text = ("title: K\n[start]\ntask: Press button two.\nready hands-up\nlevel tip 60\nlevel base 30\npattern tip Tide\nwait 30\n"
            "level all 0\nif kept -> kept, else -> none\n[none]\nsay: Nothing.\n-> clean\n"
            "[kept]\nrecall 50 to 100 to the end\nsay soft: Back.\nwait 30\nif clean -> clean, else -> end\n"
            "[clean]\nvoice vibe soft: Never down.\nend")
    assert story.check(story.parse(text))["ok"]
    assert "write it as" in problems(text.replace("recall 50 to 100 to the end", "recall all"))
    assert ("Never down.", "soft") in story.parse(text).lines()
    story.keep(text)
    run = play(title="K")
    out = {o.name: o.id for o in run.cfg.outputs}
    assert wait_until(lambda: run.levels.get(out["vibe-b"]) == 30, 20)
    run.person.angle[1] = run.person.DOWN                  # reaching for the ring moves a hand: no slip
    run.person.tap(3)
    assert wait_until(lambda: run.scene == "kept" and run.levels.get(out["vibe-a"], 0) > 60, 20)
    a, b = run.levels[out["vibe-a"]], run.levels[out["vibe-b"]]
    assert abs(b * 2 - a) <= 2 and not run.levels.get(out["estim-a"])         # the same mix, stronger
    assert ended(run) and run.slips == 0 and "Never down." in shub.audio.lines
    run = play(title="K")
    assert ended(run) and "none" in [e[1] for e in happened(run, "scene")]


def test_a_word_he_says_leads_on(play, shub):  # noqa: F811
    text = ("title: W\n[start]\ntask: Say please.\nlisten please, yes sir\nwait 60: said -> yes, time -> no\n[yes]\nsay: Good.\nend\n"
            "[no]\nend")
    assert story.check(story.parse(text))["ok"]
    assert "which words count" in problems(text.replace("listen please, yes sir\n", ""))
    story.keep(text)
    run = play(title="W")
    assert wait_until(lambda: run.counting == "wait", 20)
    shub.bus.publish("hear.text", {"text": "Pleased to meet you.", "confidence": 0.9})
    time.sleep(0.3)
    assert run.scene == "start"
    shub.bus.publish("hear.text", {"text": "Oh, PLEASE!", "confidence": 0.9})
    assert ended(run) and [e[1] for e in happened(run, "scene")] == ["start", "yes"]


def test_a_climb_to_the_end_fits_the_voice(play, shub, monkeypatch):  # noqa: F811
    story.keep("title: C\n[start]\ntask: Press button two.\nready press\nclimb vibe 10 to 90 to the end\nsay: One.\nwait 4 to 6\n"
               "say: Two.\nend")
    run = play(title="C")
    scene = run.story.scenes["start"]
    monkeypatch.setattr(run, "_length", lambda text, tone: 10.0)               # a slow voice
    assert run._rest_of(scene, scene.steps[2]) == pytest.approx(25.6)
    monkeypatch.setattr(run, "_length", lambda text, tone: 3.0)
    assert run._rest_of(scene, scene.steps[2]) == pytest.approx(11.6)
    assert ended(run)


def test_recording_a_story_makes_only_what_is_missing(play, shub):  # noqa: F811
    story.keep(MIXED)
    asked = []
    shub.audio = Voice(shub, Person(shub))
    shub.audio.person.over = True
    shub.audio.line_file = lambda text, tone: "x.wav" if text == "A." else None
    shub.audio.prepare = lambda lines, voice=None, takes=None: asked.extend(lines)
    state = shub.story_voice("M", record=True)
    assert state["ready"] == 1 and len(asked) == state["total"] - 1
    assert any("again another time" in line["text"] for line in asked)


def test_an_answer_counts_from_the_task_on_not_only_when_he_waits(play, shub):  # noqa: F811
    story.keep("title: E\n[start]\ntask: Say please, or press button two.\nlisten please\nsay: A long tease.\nwait 6\n"
               "wait 60: said -> yes, press -> yes, time -> no\n[yes]\nend\n[no]\nend")
    run = play(title="E")
    assert wait_until(lambda: "said" in run.watch, 20)
    assert run.counting == ""                                    # still teasing
    shub.bus.publish("hear.text", {"text": "please", "confidence": 0.9})
    assert ended(run) and [e[1] for e in happened(run, "scene")] == ["start", "yes"]


LONG = ("title: Q\n{came}[start]\ntask: Press button two.\nready press\nlevel vibe 60\n-> on\n"
        "[on]\ntask: Keep still.\nwait 60\nend\n[calm]\nsay soft: Well done.\nend")


def test_three_presses_end_it_softly_wherever_he_is(play, shub):  # noqa: F811
    story.keep(LONG.format(came="came: calm\n"))
    run = play(title="Q")
    assert wait_until(lambda: run.scene == "on" and run.levels, 20)
    time.sleep(0.8)
    run.person.tap(2, 3)
    assert wait_until(lambda: run.scene == "calm" or not run.running, 10) and not run.levels
    assert ended(run, 20) and run.error == ""
    assert [e[1] for e in happened(run, "scene")] == ["start", "on", "calm"] and run.ledger.debt == run.debt_before
    assert "no scene [calm]" in problems(LONG.format(came="came: calm\n").split("[calm]")[0])


def test_a_story_without_a_scene_for_it_still_ends_kindly_when_he_says_it(play, shub):  # noqa: F811
    story.keep(LONG.format(came=""))
    run = play(title="Q")
    assert wait_until(lambda: run.scene == "on" and run.levels, 20)
    run.heard_at.append((time.monotonic(), "I'm coming"))
    time.sleep(0.5)
    assert run.scene == "on" and run.levels                     # nothing goes off in that moment
    run.heard_at.append((time.monotonic(), "I came."))
    assert ended(run, 20) and run.error == "" and happened(run, "finished early")


def test_a_button_that_never_comes_back_still_gets_an_ending(play, shub, monkeypatch):  # noqa: F811
    monkeypatch.setattr(storyplay, "LOST_S", 0.5)
    monkeypatch.setattr(storyplay, "LOST_WAIT_S", 5)
    story.keep(LONG.format(came="came: calm\n"))
    run = play(title="Q")
    assert wait_until(lambda: run.scene == "on" and run.levels, 20)
    run.person.over = True
    assert ended(run, 40) and run.error == ""
    assert [e[1] for e in happened(run, "scene")] == ["start", "on", "calm"]


def test_an_output_that_drops_out_is_seen_and_climbs_back(play, shub, monkeypatch):  # noqa: F811
    monkeypatch.setattr(storyplay, "RAMP_S", 1.5)
    story.keep(LONG.format(came=""))
    run = play(title="Q")
    key = next(o.id for o in run.cfg.outputs if o.name == "vibe-a")
    assert wait_until(lambda: run.sent.get(key), 20)
    full = run.sent[key]
    time.sleep(0.5)
    shub.dg_status[OPOSSUM_A] = "Disconnected"
    assert wait_until(lambda: "vibe-a" in run.snapshot()["gone"], 5)
    assert run.sent[key] == 0 and run.levels[key] == 60
    shub.dg_status[OPOSSUM_A] = "Connected"
    assert wait_until(lambda: 0 < run.sent[key] < full, 5)
    assert wait_until(lambda: run.sent[key] == full, 5) and not run.snapshot()["gone"]
    assert happened(run, "output lost") and happened(run, "output back")


def test_a_zap_is_what_really_arrives(play, shub):  # noqa: F811
    from pishock_bridge.session.live import save_json
    for output in shub.settings.session["outputs"]:
        if output["id"].startswith("pishock:"):
            output["ceiling"] = 60
    shub.settings.max_shock_percent = 20
    assert next(o for o in shub.session_config().outputs if o.name == "shock").ceiling == 20
    run = play("ready", parts=["zaps"], stings_at=1000)
    assert ended(run) and "Max shock on the PiShock page (now 20 %)" in run.results["zaps"]["detail"]
    shub.settings.max_shock_percent = 100
    story.keep(LONG.format(came=""))
    save_json(ready.results_path(), {"zaps": {"state": "pass", "numbers": {"sting": 50, "seconds": 4.0}}})
    run = play(title="Q")
    shock = next(o for o in run.cfg.outputs if o.name == "shock")
    assert run._zap_percent(shock, 1) == min(60, run.cfg.pulse_intensity)        # an old measurement means nothing
    run.ready_data["zaps"]["numbers"]["real"] = True
    assert run._zap_percent(shock, 1) == 50 and run._zap_seconds(shock) == min(4.0, shock.max_seconds)


def test_strength_today_turns_everything_down(play, shub):  # noqa: F811
    toys.save({**toys.load(), "strength": 50})
    story.keep(LONG.format(came=""))
    run = play(title="Q")
    vibe = next(o for o in run.cfg.outputs if o.name == "vibe-a")
    assert run._percent(vibe, 100) == round(vibe.ceiling / 2)


def test_quiet_noise_is_not_loud(play):
    run = play()
    now = time.monotonic()
    level = [(now - 20 + i * 0.1, -90.0, False) for i in range(190)] + [(now - 0.5 + i * 0.1, -50.0, False) for i in range(5)]
    run._level = level
    assert not run._loud(0, now)                                  # a headset that sends silence, then a breath
    run._level = level[:-5] + [(t, -30.0, False) for t, _db, _m in level[-5:]]
    assert run._loud(0, now)


def test_a_scene_called_down_is_the_ending_and_everything_stays_off(play, shub):  # noqa: F811
    story.keep(LONG.format(came="").replace("[calm]\n", "[down]\nclimb all 25 to 0 in 12\n"))
    run = play(title="Q")
    assert wait_until(lambda: run.scene == "on" and run.levels, 20)
    time.sleep(0.8)
    run.person.tap(2, 3)
    assert wait_until(lambda: run.scene == "down", 10)
    loudest = 0
    while run.running:
        loudest = max([loudest, *run.sent.values()])
        time.sleep(0.02)
    assert loudest == 0 and run.error == ""


QUIET = """title: Quiet
[start]
task: Lie down and press button two.
ready hands-up
-> up
[up]
task: Keep your hands up.
wait 4: moved -> rest, time -> rest
[rest]
say: Rest now.
wait 30
-> over
[over]
say: Done.
end"""


def test_a_story_asks_for_movement_only_where_a_scene_reads_it(play, shub):  # noqa: F811
    story.keep(QUIET)
    run = play("story", "Quiet")
    assert run.raw_now == {"B1", "B2"}
    assert wait_until(lambda: run.scene == "rest", 30) and wait_until(lambda: run.raw_now == {"B1"}, 5)
    modes = {a[-2:]: c for a, c in shub.ble_manager.sensor_modes[-1].items()}
    sent = {label: modes[run.buttons[label][-2:].upper()] for label in ("B1", "B2", "B3", "B4")}
    assert {k: v["detection"] for k, v in sent.items()} == {"B1": "raw", "B2": "trigger", "B3": "trigger", "B4": "trigger"}
    assert not any(v["motion_events"] for v in sent.values())
    ended(run)
    assert not run.error and not happened(run, "button lost")


def test_a_button_windows_reports_gone_pauses_at_once(play, shub):  # noqa: F811
    story.keep(QUIET)
    run = play("story", "Quiet")
    assert wait_until(lambda: run.scene == "rest", 30)
    shub._dg_event("device-status", (PAWS[3], "Disconnected"))        # not needed here: the story goes on
    shub._dg_event("device-status", (PAWS[1], "Disconnected"))
    assert wait_until(lambda: happened(run, "button lost"), 2)
    ended(run)


# ---------------------------------------------------------------- strengths by hand, and "I am close"
def strengths_of(shub):  # noqa: F811
    cfg = shub.session_config()
    cfg.kinds = {o.id: shub._output_family(o.id) for o in cfg.outputs}
    return cfg, {o.name: o for o in cfg.outputs}


def test_strengths_typed_by_hand_are_what_a_story_uses(play, shub):  # noqa: F811
    from pishock_bridge.session import strengths
    cfg, out = strengths_of(shub)
    assert strengths.put(cfg, out["vibe-a"], top=30) == {"felt": 5, "top": 30}
    assert strengths.put(cfg, out["vibe-a"], felt=40)["top"] == min(40, out["vibe-a"].ceiling)   # kept in order
    strengths.put(cfg, out["vibe-a"], felt=10, top=30)
    strengths.put(cfg, out["estim-a"], felt=4, good=9, top=14)
    zap = strengths.put(cfg, out["shock"], felt=11, top=14, seconds=99)
    assert zap == {"felt": 11, "top": 14, "seconds": out["shock"].max_seconds}
    assert strengths.put(cfg, out["vibe-b"], top=500)["top"] == out["vibe-b"].ceiling            # never above Max
    story.keep(LONG.format(came=""))
    run = play(title="Q")
    mine = {o.name: o for o in run.cfg.outputs}
    assert [run._percent(mine["vibe-a"], s) for s in (0, 1, 100)] == [0, 10, 30]
    assert [run._percent(mine["estim-a"], s) for s in (1, 50, 100)] == [4, 9, 14]
    assert [run._zap_percent(mine["shock"], s) for s in (1, 100)] == [11, 14]
    assert run._zap_seconds(mine["shock"]) == out["shock"].max_seconds


def test_one_number_can_be_felt_without_buttons_or_voice(play, shub):  # noqa: F811
    cfg, out = strengths_of(shub)
    shub.start_try(out["vibe-a"].id, 20, 1.0)
    manager = shub.ble_manager.managers[OPOSSUM_A]
    channel = out["vibe-a"].id[-1].upper()
    assert wait_until(lambda: manager.level(channel), 3)
    assert ended(shub.device_test, 5) and not manager.level(channel)
    shub.start_try(out["shock"].id, 500, 0.5)
    assert ended(shub.device_test, 8) and shub.device_test.error == ""
    assert shub.service.pulses[-1][2] == out["shock"].ceiling
    shub.dg_status[COYOTE] = "Disconnected"
    with pytest.raises(RuntimeError, match="not connected"):
        shub.start_try(out["estim-a"].id, 5)


def test_one_press_means_close_and_it_comes_back_as_strong(play, shub):  # noqa: F811
    story.keep(LONG.format(came="came: calm\nclose: Not yet.\n").replace("level vibe 60", "level vibe 80"))
    run = play(title="Q")
    key = next(o.id for o in run.cfg.outputs if o.name == "vibe-a")
    assert wait_until(lambda: run.scene == "on" and run.sent.get(key), 20)
    full = run.sent[key]
    time.sleep(0.8)
    run.person.tap(2)
    assert wait_until(lambda: run.sent[key] == 0, 2) and run.snapshot()["close"] and run.scene == "on"
    assert wait_until(lambda: run.sent[key] > 0, 10)
    assert wait_until(lambda: run.sent[key] == full, 10) and run.scene == "on"                   # nothing is taken away
    assert happened(run, "close")[0][3] == {"at": 80}
    run.person.tap(2, 3)                                         # three are still "I came"
    assert ended(run, 20) and [e[1] for e in happened(run, "scene")][-1] == "calm"


def test_a_press_that_means_something_else_is_not_close(play, shub):  # noqa: F811
    story.keep("title: W\n[start]\ntask: Press button two.\nready press\nlevel vibe 90\n-> up\n[up]\non press -> edge\n"
               "task: One press when you are close.\nwait 60\nend\n[edge]\nlevel all 0\nwait 2\n-> last\n"
               "[last]\non press -> down\nlevel vibe 100\ntask: One press when you have come.\nwait 60\nend\n"
               "[down]\nsay soft: Good.\nend")
    run = play(title="W")
    key = next(o.id for o in run.cfg.outputs if o.name == "vibe-a")
    assert wait_until(lambda: run.scene == "up" and "press" in run.watch, 20)
    assert not happened(run, "close")                            # the press for "ready" meant ready
    time.sleep(0.3)
    run.person.tap(2)
    assert wait_until(lambda: run.scene == "last" and "press" in run.watch and run.sent.get(key), 20)
    assert wait_until(lambda: run.sent[key] == run._percent(run.cfg.output(key), 100), 5)
    run.person.tap(2)
    assert ended(run, 20) and not happened(run, "close") and run.scene == "end"


def test_recorded_lines_play_without_the_voice_model(play, shub, monkeypatch):  # noqa: F811
    monkeypatch.setattr(Voice, "status", lambda self: {"mic": True, "tts": False})
    story.keep(LONG.format(came=""))
    run = play(title="Q")
    assert wait_until(lambda: run.scene == "on", 20)
    run.stop()
    run.thread.join(5)
    monkeypatch.setattr(Voice, "line_file", lambda self, text, tone="neutral": None)
    with pytest.raises(RuntimeError, match="not recorded"):
        play(title="Q")


@pytest.mark.parametrize("presses, before, after", [(1, 100, 100), (2, 100, 90), (3, 80, 90), (3, 100, 100), (2, 40, 40)])
def test_his_word_on_the_strength_sets_the_next_story(play, shub, presses, before, after):  # noqa: F811
    toys.save({**toys.load(), "strength": before})
    story.keep("title: Z\n[start]\nsay: Hello.\nend")
    Player.strong = presses
    try:
        run = play(title="Z")
        assert ended(run, 20) and toys.load()["strength"] == after
        assert happened(run, "strength")[0][3]["next"] == after and run.verdict == "keep"
    finally:
        del Player.strong


def test_ready_and_a_double_no_are_not_three_presses(play, shub, monkeypatch):  # noqa: F811
    monkeypatch.setattr(storyplay, "CAME_S", 60.0)               # as if it all happened within a moment
    story.keep("title: N\n[start]\ntask: Lie down and press button two.\nready press\n"
               "ask: Are you close? | yes -> down, no -> on, none -> down\n[on]\nsay: Good.\nend\n[down]\nsay: Done.\nend")
    Player.close = 2
    try:
        run = play(title="N")
        assert ended(run, 20) and [e[1] for e in happened(run, "scene")] == ["start", "on"]
        assert not happened(run, "finished early")
    finally:
        del Player.close


def test_no_answer_to_a_check_counts_as_yes_at_once(play):
    story.keep("title: C\n[start]\ntask: Lie down and press button two.\nready press\n"
               "ask: Are you close? | yes -> stop, no -> on, none -> stop\n[on]\nend\n[stop]\nlevel all 0\nsay: Done.\nend")
    Player.close = 0
    try:
        run = play(title="C")
        assert ended(run, 20) and [e[1] for e in happened(run, "scene")] == ["start", "stop"]
        assert happened(run, "answer")[0][3] == {"answer": "none"}
    finally:
        del Player.close


def test_trying_e_stim_shows_what_the_coyote_really_gives(play, shub):  # noqa: F811
    cfg = shub.session_config()
    output = next(o for o in cfg.outputs if o.name == "estim-b")
    shub.dg_frame[output.id[6:-2].upper()] = {"asked": (0, 122), "actual": (0, 30)}
    shub.start_try(output.id, 80, 1.0)
    run = shub.device_test
    assert ended(run, 10) and "asked 122, the Coyote gives 30: its own limit" in run.snapshot()["really"]
