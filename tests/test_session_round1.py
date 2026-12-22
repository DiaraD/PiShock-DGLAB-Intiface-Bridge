"""Fixes from the first hosted session (log 2026-12-21_13-52-06): lines that were never said, the first answer
arriving twice, the count-in and the metronome out of step with the grade, and rules in plain words."""
import time

import pytest

from pishock_bridge.session.actions import AskConductor, Event, Metronome, Prepare, Say, SetLevel, SkipSpeech
from pishock_bridge.session.commands import parse_reply
from pishock_bridge.session.config import SessionConfig
from pishock_bridge.session.conductor import FakeConductor
from pishock_bridge.session.core import State
from pishock_bridge.session.games import GameRun, GameSpec
from pishock_bridge.session.template import brief, load_template
from test_session_core import advance, frames, make, opened, press
from test_session_runner import Heartbeats, configure, shub  # noqa: F401 (fixture)
from test_session_runner import press as hub_press
from test_hub import wait_until


def notes(core):
    return " | ".join(e.get("text", "") for e in core.log.since(-1, {"note"}))


def says(actions):
    return [(a.text, a.tone) for a in actions if isinstance(a, Say) and not a.ooc]


def hosted(**overrides):
    core, clock, _ = opened(title_cards=True, **overrides)
    core.template = load_template("hosted")
    return core, clock


# ------------------------------------------------------------ the Master's lines
def test_a_reply_with_only_prepared_lines_says_the_one_that_fits_its_tone():
    core, clock, _ = opened()
    out = core.apply(parse_reply('tone:scold | debt:+1 "early" | prepare:praise "Better." | '
                                 'prepare:scold "I said wait."'))
    assert says(out) == [("I said wait.", "scold")]
    assert [a.lines for a in out if isinstance(a, Prepare)] == [[("praise", "Better.")]]
    assert 'your prepared line was said: "I said wait."' in notes(core)


@pytest.mark.parametrize("reply", ['speak "Good." | prepare:scold "Bad."', 'ask:yesno "Fun?" | prepare:tease "Well?"',
                                   'card:"Hands flat." | prepare:tease "Still."'])
def test_a_reply_that_already_says_something_keeps_its_prepared_lines_silent(reply):
    core, clock, _ = opened()
    out = core.apply(parse_reply(reply))
    assert not any(text in ("Bad.", "Well?", "Still.") for text, _tone in says(out))


def test_prepared_lines_stay_silent_before_the_start_and_while_stopped():
    core, clock = make()
    frames(core, clock)
    assert not says(core.apply(parse_reply('prepare:command "Begin."')))
    core, clock, _ = opened()
    core.stop("test")
    assert not says(core.apply(parse_reply('prepare:command "Begin."')))


def test_the_master_hears_that_it_has_been_silent():
    core, clock, _ = opened()
    for _ in range(2):
        core.apply(parse_reply("tone:neutral"))
    assert "nothing said aloud" not in notes(core)
    core.apply(parse_reply("tone:neutral"))
    assert "nothing said aloud in your last 3 replies" in notes(core)
    core.apply(parse_reply('speak "Here."'))
    assert core.silent_replies == 0


def test_the_master_hears_which_line_was_lost_but_not_the_bridges_own():
    core, clock, _ = opened()
    core.handle(Event("voice", {"text": "Good boy.", "who": "Master", "result": "failed", "why": "audio off"}))
    core.handle(Event("voice", {"text": "Next: Zero.", "who": "bridge", "result": "cut off", "why": ""}))
    core.handle(Event("voice", {"text": "Fine.", "who": "Master", "result": "played", "why": ""}))
    assert 'your line "Good boy." was not heard in full (failed: audio off)' in notes(core)
    assert "Next: Zero" not in notes(core) and "Fine." not in notes(core)
    assert len(core.log.since(-1, {"voice"})) == 3


# ------------------------------------------------------------ the first answer
def test_opening_before_the_brief_is_answered_asks_once_and_only_after_it():
    core, clock = make(update_every_s=10)
    frames(core, clock)
    core.brief_pending = True
    out = core.open("B2 pressed")
    assert core.state is State.RUNNING and not any(isinstance(a, AskConductor) for a in out)
    out = advance(core, clock, 11.8)
    assert not any(isinstance(a, AskConductor) for a in out) and core.conductor_misses == 0
    out = core.handle(Event("brief_reply", {"text": 'prelude:"Diara." | level:estim=30 | prepare:praise "There."'}))
    assert [a.kind for a in out if isinstance(a, AskConductor)] == ["phase"]
    assert not any(isinstance(a, (SetLevel, Say)) for a in out)      # written for a session not yet begun
    assert core.prelude == "Diara." and any(isinstance(a, Prepare) for a in out)


def test_no_answer_to_the_brief_still_starts_the_master():
    core, clock = make()
    frames(core, clock)
    core.brief_pending = True
    core.open("B2 pressed")
    assert [a.kind for a in core.handle(Event("brief_reply", {"text": None}))
            if isinstance(a, AskConductor)] == ["phase"]


def test_a_reply_after_its_deadline_is_never_applied():
    core, clock, _ = opened()
    decision = next(iter(core.decisions))
    advance(core, clock, core.cfg.decision_timeout_s + 1)
    out = core.handle(Event("conductor_reply", {"decision_id": decision, "text": 'level:estim=30 | speak "Late."'}))
    assert out == [] and set(core.levels.values()) == {0} and "came too late" in notes(core)


# ------------------------------------------------------------ count-in and metronome
def test_zero_is_graded_from_the_count_that_was_heard():
    core, clock = hosted()
    core.start_game("Zero", "test")
    out = press(core, clock, "B2")
    assert any(isinstance(a, SkipSpeech) for a in out)               # the rest of the rules doesn't run on
    advance(core, clock, 1.2)                                        # the voice starts late
    core.handle(Event("countdown", {"n": 10, "spoken": True}))
    heard = clock.t
    run = core.game_run
    assert run.starts_at == pytest.approx(heard + 10) and run.ends_at == pytest.approx(heard + 15)
    assert core.game_window_until == run.ends_at
    core.handle(Event("countdown", {"n": 9}))
    assert run.starts_at == pytest.approx(heard + 10)                # only the first number sets it
    advance(core, clock, 10.0)
    press(core, clock, "B2")
    advance(core, clock, 6)
    assert core.results[-1]["grade"] == "pass" and abs(core.results[-1]["error_s"]) < 0.1


def test_the_display_shows_the_number_the_voice_says():
    run = GameRun(GameSpec("Zero", 5, grade="timing", countdown=10), 0.0)
    run.anchor(0.4)
    assert [run.progress(0.4 + s) for s in (0.1, 1.1, 9.1, 10.0)] == ["count 10", "count 9", "count 1", "zero: now"]


def test_beats_follow_the_ticks_that_are_heard():
    run = GameRun(GameSpec("Beat", 10, grade="on_beat", metronome_bpm=100, countdown=5), 0.0)
    run.metronome_started(100, 0.3)
    run.metronome_started(100, 0.9)                                  # a restart later changes nothing
    beats = run.beat_times()
    assert beats[0] >= run.starts_at and (beats[0] - 0.3) / 0.6 == pytest.approx(round((beats[0] - 0.3) / 0.6))


def test_the_games_own_tempo_is_not_restarted_and_another_only_changes_the_sound():
    core, clock = hosted()
    core.start_game("OddBeats", "test")
    assert not any(isinstance(a, Metronome) for a in core.apply(parse_reply("metronome:60")))   # title card
    press(core, clock, "B2")
    before = core.game_run.beat_times()
    assert not any(isinstance(a, Metronome) for a in core.apply(parse_reply("metronome:60")))
    advance(core, clock, 10)
    out = [a for a in core.apply(parse_reply("metronome:90")) if isinstance(a, Metronome)]
    assert len(out) == 1 and out[0].bpm == 90 and out[0].seconds <= 50.1
    assert core.game_run.beat_times() == before
    assert "still graded at 60" in notes(core)
    core2, _clock, _ = opened()
    assert [a.bpm for a in core2.apply(parse_reply("metronome:60")) if isinstance(a, Metronome)] == [60]


# ------------------------------------------------------------ a game always finishes
def playing(name="TightCount"):
    core, clock = hosted()
    core._phase_tick()
    core.decisions.clear()
    core.start_game(name, "test")
    press(core, clock, "B2")
    assert core.game_run.spec.name == name
    return core, clock


NEW = 'game:new name="Mine" rules="Hold B2 for five seconds." measure=hold target=5 seconds=20 save=no'


@pytest.mark.parametrize("command, name", [("game:Count", "Count"), (NEW, "Mine")])
def test_another_game_waits_for_the_result_and_the_masters_answer(command, name):
    core, clock = playing()
    run = core.game_run
    core.apply(parse_reply(command))
    assert core.game_run is run and core.title is None and f"game {name} waits: TightCount finishes first" in notes(core)
    advance(core, clock, 46)
    assert core.results[-1]["game"] == "TightCount"
    advance(core, clock, 7)
    assert core.title is None                                    # the Master hasn't answered the result yet
    decision = max(core.decisions)
    core.handle(Event("conductor_reply", {"decision_id": decision, "text": 'speak "Missed."'}))
    advance(core, clock, 1)
    assert core.title["name"] == name and core.next_game is None


def test_a_game_chosen_after_the_result_replaces_the_waiting_one():
    core, clock = playing()
    core.apply(parse_reply("game:Count"))
    advance(core, clock, 46)
    core.handle(Event("conductor_reply", {"decision_id": max(core.decisions), "text": "game:Race"}))
    assert core.title["name"] == "Race" and core.next_game is None


def test_a_waiting_game_starts_even_if_the_master_says_nothing():
    core, clock = playing()
    core.apply(parse_reply("game:Count"))
    advance(core, clock, 45 + core.cfg.decision_timeout_s + 2)
    assert core.title["name"] == "Count"


def test_a_title_card_is_not_replaced_and_the_same_game_is_not_restarted():
    core, clock = hosted()
    core.start_game("Count", "test")
    core.apply(parse_reply('game:Race | card:"Kneel."'))
    core.apply(parse_reply("game:Count"))
    assert core.title["name"] == "Count" and core.next_game == "Race" and core.card is None
    assert "game Count is already on" in notes(core)


# ------------------------------------------------------------ rules and defaults
def test_every_games_rules_are_short_enough_to_be_read_out_and_name_what_to_do():
    for name, spec in load_template("hosted").games.items():
        assert len(spec.describe.split()) <= 30, name
        assert any(w in spec.describe for w in ("Press", "press", "Pull", "Say", "Hold", "Make no sound")), name


def test_diaras_two_times_are_the_defaults():
    cfg = SessionConfig()
    assert (cfg.truth_window_s, cfg.update_every_s, cfg.decision_timeout_s) == (15.0, 10.0, 10.0)
    assert "During" in brief(load_template("hosted"), cfg) and "use speak" in brief(load_template("hosted"), cfg)


# ------------------------------------------------------------ in the running session
class SlowBrief(FakeConductor):
    async def decide(self, line):
        import asyncio
        if "SESSION BRIEF" in line:
            await asyncio.sleep(1.0)
            self.asked = getattr(self, "asked", []) + ["brief"]
            return 'prepare:praise "There."'
        self.asked = getattr(self, "asked", []) + [line.splitlines()[0].split()[-2]]
        return 'speak "Welcome."'


def test_b2_during_the_brief_and_every_line_logged_with_what_became_of_it(shub, tmp_path):  # noqa: F811
    configure(shub)
    beats = Heartbeats(shub)
    conductor = SlowBrief()
    shub.start_session(conductor=conductor)
    session = shub.session
    try:
        assert wait_until(lambda: session.core.brief_pending)
        time.sleep(0.3)
        hub_press(shub, 2)
        hub_press(shub, 2, False)
        assert wait_until(lambda: session.core.state is State.RUNNING)
        assert wait_until(lambda: any(c[1][0] == "Welcome." for c in shub.audio.names("speak")))
        assert conductor.asked[0] == "brief"             # the first decision waited for it
        speech = next(i for i, c in enumerate(shub.audio.calls, 1) if c[0] == "speak" and c[1][0] == "Welcome.")
        shub.bus.publish("play.spoken", {"id": speech, "interrupted": True})
        assert wait_until(lambda: (session.last_voice or {}).get("result") == "cut off")
        assert session.snapshot()["voice"]["text"] == "Welcome."
        assert wait_until(lambda: 'your line "Welcome." was not heard' in notes(session.core))
        assert not session.core.log.since(-1, {"reply_late"})
    finally:
        beats.stop.set()
