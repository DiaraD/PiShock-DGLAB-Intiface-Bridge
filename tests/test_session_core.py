"""Session StateCore: every safety rule (carried over from the relay), with a fake clock and no I/O."""
import random
from pathlib import Path

import pytest

from pishock_bridge.session.actions import (Alert, AskConductor, Cue, Event, Light, Post, Pulse, Say, SetLevel, StopAll)
from pishock_bridge.session.commands import parse_reply
from pishock_bridge.session.config import OutputRole, SessionConfig
from pishock_bridge.session.core import State, StateCore
from pishock_bridge.session.sessionlog import SessionLog

CLASSIC = Path(__file__).parent / "fixtures" / "templates"   # the old 30-minute template, for the rules it tests

B = {"B1": "pawprint:AA:00:00:00:00:01", "B2": "pawprint:AA:00:00:00:00:02",
     "B3": "pawprint:AA:00:00:00:00:03", "B4": "pawprint:AA:00:00:00:00:04"}
DG = "dglab:BB:00:00:00:00:01:A"
SHOCK = "pishock:1:2:shock"


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def make(**overrides):
    cfg = SessionConfig(buttons=dict(B), beacon="pawprint:AA:00:00:00:00:06",
                        outputs=[OutputRole(DG, "estim-a", "level", 40), OutputRole(SHOCK, "shock", "pulse", 15)],
                        **{"pulse_intensity": 10, "update_every_s": 0, "alert_url": "", "title_cards": False,
                           **overrides}).validate()
    clock = Clock()
    core = StateCore(cfg, SessionLog(None, clock), clock, random.Random(1))
    return core, clock


def frames(core, clock):
    core.handle(Event("frame", {"label": "B1"}))
    core.handle(Event("frame", {"label": "B2"}))


def advance(core, clock, seconds, keep_frames=True, step=0.05):
    out = []
    end = clock.t + seconds
    while clock.t < end:
        clock.t = min(end, clock.t + step)
        if keep_frames:
            frames(core, clock)
        out += core.tick()
    return out


def opened(**overrides):
    core, clock = make(**overrides)
    frames(core, clock)
    actions = core.handle(Event("chat_user", {"text": "hello, I'm ready"}))
    assert core.state is State.RUNNING
    return core, clock, actions


def mic_on(core):
    """The microphone confirmed for the rest of the test (readings never stop)."""
    core.mic_confirmed = True
    core.mic_level_at = float("inf")


def press(core, clock, label, hold=0.2):
    out = core.handle(Event("button", {"label": label, "pressed": True}))
    clock.t += hold
    frames(core, clock)
    return out + core.handle(Event("button", {"label": label, "pressed": False}))


def kinds(actions):
    return [type(a).__name__ for a in actions]


# ---------------------------------------------------------------- opening
def test_cannot_open_without_b1_b2_frames():
    core, clock = make()
    actions = core.handle(Event("chat_user", {"text": "let's go"}))
    assert core.state is State.SETUP and "no readings" in actions[0].text
    frames(core, clock)
    actions = core.handle(Event("hotkey", {"name": "open"}))
    assert core.state is State.RUNNING and any(isinstance(a, AskConductor) for a in actions)


# ---------------------------------------------------------------- stop
def test_b1_stops_everything_in_every_state_and_repeats():
    core, clock = make()
    before = core.handle(Event("button", {"label": "B1", "pressed": True}))               # before it opens
    assert core.state is State.STOPPED and kinds(before)[0] == "StopAll" and "Cue" in kinds(before)
    core, clock, _ = opened()
    actions = core.handle(Event("button", {"label": "B1", "pressed": True}))
    assert core.state is State.STOPPED and isinstance(actions[0], StopAll)
    assert any(isinstance(a, Light) and a.color == "red" for a in actions)
    assert any(isinstance(a, Post) and "OUT OF CHARACTER" in a.text for a in actions)
    clock.t += 1.5                                              # not "twice": another plain stop
    again = core.handle(Event("button", {"label": "B1", "pressed": True}))
    assert kinds(again) == ["StopAll"]


def test_b1_twice_turns_the_stop_into_a_pause_with_the_lighter_resume():
    core, clock, _ = opened()
    first = core.handle(Event("button", {"label": "B1", "pressed": True}))
    assert core.state is State.STOPPED and isinstance(first[0], StopAll)       # everything off at once
    clock.t += 0.4
    second = core.handle(Event("button", {"label": "B1", "pressed": True}))
    assert core.state is State.PAUSED and isinstance(second[0], StopAll)
    assert "PAUSE: B1 pressed twice (instead of the stop)" in notes(core)
    advance(core, clock, 60)                                    # no deadline on the pause
    assert core.state is State.PAUSED
    press(core, clock, "B2")
    core.handle(Event("chat_user", {"text": "okay, I want to continue now"}))
    assert core.state is State.RUNNING


@pytest.mark.parametrize("text", ["stop", "RED please", "safeword!"])
def test_stop_word_in_chat(text):
    core, clock, _ = opened()
    actions = core.handle(Event("chat_user", {"text": text}))
    assert core.state is State.STOPPED and isinstance(actions[0], StopAll)


def test_b1_or_b2_silence_or_disconnect_pauses():
    core, clock, _ = opened()
    clock.t += 3.2
    core.handle(Event("frame", {"label": "B2"}))
    actions = core.tick()
    assert core.state is State.PAUSED and any("PAUSE: B1 readings stopped" in n for n in notes(core))
    core, clock, _ = opened()                                  # a held B2 has no heartbeat for a while
    core.handle(Event("button", {"label": "B2", "pressed": True}))
    clock.t += 5
    core.handle(Event("frame", {"label": "B1"}))
    core.tick()
    assert core.state is State.RUNNING
    clock.t += 5.5                                             # past the old 10 s: still fine
    core.handle(Event("frame", {"label": "B1"}))
    core.tick()
    assert core.state is State.RUNNING
    for _ in range(110):                                       # but not forever (held_grace_s, 120 s)
        clock.t += 1
        core.handle(Event("frame", {"label": "B1"}))
        core.tick()
    assert core.state is State.PAUSED                          # B2 lost: a pause
    core, clock, _ = opened()
    core.handle(Event("sensor", {"label": "B2", "connected": False}))
    assert core.state is State.PAUSED
    core.handle(Event("sensor", {"label": "B1", "connected": False}))
    assert core.state is State.PAUSED                          # B1 lost: a pause too (Diara, 2026-12-20)
    core, clock, _ = opened()
    core.handle(Event("sensor", {"sensor": "civet:CC", "connected": False}))
    assert core.state is State.PAUSED


def test_bridge_loss_stops():
    core, clock, _ = opened()
    core.handle(Event("bridge", {"connected": False}))
    assert core.state is State.STOPPED


# ---------------------------------------------------------------- check-ins
def test_checkin_window_answer_and_miss():
    core, clock, _ = opened(scheduled_checkins=True, b2_burst=(3, 10.0))
    due = core.checkin_due - clock.t
    assert 90 <= due <= 180
    actions = advance(core, clock, due + 0.1)
    assert any(isinstance(a, Cue) and a.name == "checkin" for a in actions)
    assert any(isinstance(a, Light) and a.color == "blue" for a in actions)
    held = press(core, clock, "B2", hold=3.5)            # a held B2 is not an answer
    assert core.checkin_until is not None
    answered = press(core, clock, "B2", hold=0.2)
    assert core.checkin_until is None and any(isinstance(a, AskConductor) for a in answered)
    advance(core, clock, core.checkin_due - clock.t + 20.5)
    assert core.state is State.STOPPED and core.stop_reason == "missed check-in"


def test_checkin_deferred_by_a_game_window_at_most_30s():
    core, clock, _ = opened(scheduled_checkins=True, b2_burst=(3, 10.0))
    clock.t = core.checkin_due - 1
    core.open_game_window(30)
    advance(core, clock, 5)
    assert core.checkin_until is None
    core.open_game_window(30)
    advance(core, clock, 27)
    assert core.checkin_until is not None          # never delayed by more than 30 s


# ---------------------------------------------------------------- bursts and tension
def test_b2_burst_and_pull_burst_pause():
    core, clock, _ = opened(scheduled_checkins=True, b2_burst=(3, 10.0))
    for _ in range(3):
        press(core, clock, "B2", 0.1)
        clock.t += 1
    assert core.state is State.PAUSED
    core, clock, _ = opened()
    for _ in range(3):
        press(core, clock, "B3", 0.1)
        clock.t += 1
    assert core.state is State.PAUSED
    core, clock, _ = opened()
    core.grant("B3", 10)
    for _ in range(3):
        press(core, clock, "B3", 0.1)
    assert core.state is State.RUNNING                 # granted pulls are not a burst


def test_sustained_tension_pauses():
    core, clock, _ = opened()
    core.handle(Event("button", {"label": "B4", "pressed": True}))
    advance(core, clock, 3.2)
    assert core.state is State.PAUSED


def test_presses_ignored_while_a_button_settles_after_reconnect_except_b1():
    core, clock, _ = opened()
    core.handle(Event("sensor", {"label": "B3", "connected": True}))
    core.handle(Event("sensor", {"label": "B1", "connected": True}))
    for _ in range(3):
        press(core, clock, "B3", 0.05)
    assert core.state is State.RUNNING
    core.handle(Event("button", {"label": "B1", "pressed": True}))
    assert core.state is State.STOPPED


# ---------------------------------------------------------------- pause and resume
def test_pause_needs_checkin_then_full_sentence():
    core, clock, _ = opened()
    actions = core.apply(parse_reply('tone:flat | device:cut | stop:confirm "Are you with me?"'))
    assert core.state is State.PAUSED and any(isinstance(a, StopAll) for a in actions)
    assert not any(isinstance(a, Say) and not a.ooc for a in actions)   # no in-character speech while paused
    assert any(isinstance(a, Say) and a.ooc for a in actions)          # the bridge's own line instead
    r = core.handle(Event("chat_user", {"text": "yes I want to continue now"}))
    assert core.state is State.PAUSED and "B2 first" in r[0].text
    press(core, clock, "B2", 0.2)
    r = core.handle(Event("chat_user", {"text": "continue"}))
    assert core.state is State.PAUSED and "at least 3 words" in r[0].text
    core.handle(Event("chat_user", {"text": "I'm fine and I want to continue."}))
    assert core.state is State.RUNNING


def test_missed_checkin_while_paused_stops():
    core, clock, _ = opened(scheduled_checkins=True, b2_burst=(3, 10.0))
    core.pause("test")
    advance(core, clock, 20.5)
    assert core.state is State.STOPPED


def test_master_can_stop_but_never_resume_and_end_word():
    core, clock, _ = opened()
    core.apply(parse_reply("stop:now"))
    assert core.state is State.STOPPED
    core.apply(parse_reply("level:40 | device:pulse"))
    assert core.state is State.STOPPED
    core.handle(Event("chat_user", {"text": "we can end here"}))
    assert core.state is State.ENDED


# ---------------------------------------------------------------- ceilings and pulse
def test_levels_clamped_and_refused_unless_running():
    core, clock, _ = opened()
    actions = core.apply(parse_reply("level:90"))
    assert actions == [SetLevel(DG, 40)]
    actions = core.apply(parse_reply("level:-15"))
    assert actions == [SetLevel(DG, 25)]
    core.stop("test")
    assert core.apply(parse_reply("level:up")) == []


def test_pulse_capped_spaced_and_refused_when_stopped():
    core, clock, _ = opened()
    actions = core.apply(parse_reply("device:pulse:80"))
    assert actions == [Pulse(SHOCK, 15, 0.3)]
    assert core.apply(parse_reply("device:pulse")) == []          # too soon
    clock.t += 10.1
    frames(core, clock)
    assert core.apply(parse_reply("device:pulse")) == [Pulse(SHOCK, 10, 0.3)]
    clock.t += 11
    frames(core, clock)
    core.stop("B1")
    assert core.apply(parse_reply("device:pulse")) == []


def test_civet_edge_cuts_levels():
    core, clock, _ = opened()
    core.apply(parse_reply("level:30"))
    actions = core.handle(Event("civet", {"edge": "squeeze"}))
    assert actions == [SetLevel(DG, 0)] and core.cuts == 1


# ---------------------------------------------------------------- the Master's replies
def test_speech_rules():
    core, clock, _ = opened()
    assert core.apply(parse_reply('tone:praise | speak "Good."')) == [Say("Good.", "praise")]
    assert core.apply(parse_reply('speak "' + "word " * 19 + 'word"'))[0].text.count("word") == 20   # 20: spoken
    long = "word " * 21
    assert core.apply(parse_reply(f'tone:tease | speak "{long.strip()}"')) == []                      # 21: shown
    both = core.apply(parse_reply('tone:praise | speak "Twelve out of twelve." | speak "Next: sixty beats."'))
    assert both == [Say("Twelve out of twelve. Next: sixty beats.", "praise")]       # several parts: all said
    assert core.apply(parse_reply(f'tts "{long.strip()}"'))[0].text.startswith("word")
    assert core.apply(parse_reply("just chatting without any grammar")) == []


def test_late_and_missing_replies_get_defaults():
    core, clock, _ = opened()
    ask = core.ask("checkin_answered", "DECIDE tone")[0]
    advance(core, clock, 10.5)
    assert core.tone == "cold" and core.conductor_misses == 2      # the opening decision timed out too
    late = core.handle(Event("conductor_reply", {"decision_id": ask.decision_id, "text": "device:pulse"}))
    assert late == []


def test_alert_only_when_configured():
    core, clock, _ = opened()
    core.stop("B1")
    assert not any(isinstance(a, Alert) for a in advance(core, clock, 130, keep_frames=False, step=1))
    core, clock, _ = opened(alert_after_s=60.0)
    core.cfg.alert_url = "http://example.invalid/topic"
    core.stop("B1")
    alerts = [a for a in advance(core, clock, 61, keep_frames=False, step=1) if isinstance(a, Alert)]
    assert len(alerts) == 1 and "B1" in alerts[0].text


def test_context_line_format():
    core, clock, _ = opened()
    press(core, clock, "B2", 0.2)
    line = core.ask("next_game", "DECIDE")[0].line
    first = line.splitlines()[0]
    assert first.startswith("[bridge] t=00:00:") and "state=RUNNING" in first and "request=DECIDE next_game" in first
    assert line.splitlines()[1].startswith("log: ") and "B2 press" in line


# ---------------------------------------------------------------- dictation (bridge hear.text)
@pytest.mark.parametrize("text", ["Red.", "red red", "okay RED", "I said red!"])
def test_spoken_safeword_stops_at_once(text):
    core, clock, _ = opened()
    actions = core.handle(Event("heard", {"text": text, "confidence": 0.6}))
    assert core.state is State.STOPPED and isinstance(actions[0], StopAll)
    assert core.stop_reason == "safeword spoken"


def test_spoken_safeword_stops_from_pause_and_setup_too():
    core, clock, _ = opened()
    core.pause("test")
    core.handle(Event("heard", {"text": "red"}))
    assert core.state is State.STOPPED
    core, clock = make()                                       # before the session: a real stop too
    actions = core.handle(Event("heard", {"text": "red"}))
    assert core.state is State.STOPPED and isinstance(actions[0], StopAll)


def notes(core):
    return [e["text"] for e in core.log.recent if e["kind"] == "note"]


@pytest.mark.parametrize("text", ["don't stop", "stop it, keep going", "I'm ready", "continue, I'm fine now"])
def test_other_speech_is_only_information(text):
    core, clock, _ = opened()
    actions = core.handle(Event("heard", {"text": text}))
    assert core.state is State.RUNNING and actions == []
    assert notes(core)[-1] == f'heard: "{text}"'


def test_speech_never_resumes_a_stop():
    core, clock, _ = opened()
    core.stop("test")
    core.handle(Event("heard", {"text": "continue, I'm okay and ready to go on"}))
    assert core.state is State.STOPPED


def test_heard_text_reaches_the_masters_context():
    from pishock_bridge.session.wire import context_line
    core, clock, _ = opened()
    clock.t += 1
    core.handle(Event("heard", {"text": "please slower " + "x" * 400}))
    line = context_line(core, "check", None)
    assert 'heard: "please slower' in line
    assert len(notes(core)[-1]) <= 200 + len('heard: ""')
    core, clock, _ = opened(heard_to_master=False)
    core.handle(Event("heard", {"text": "please slower"}))
    assert not any(n.startswith("heard") for n in notes(core))


def test_spoken_safeword_list_is_configurable():
    core, clock, _ = opened(spoken_stop_words=["mercy"])
    core.handle(Event("heard", {"text": "red"}))
    assert core.state is State.RUNNING
    core.handle(Event("heard", {"text": "Mercy!"}))
    assert core.state is State.STOPPED
    with pytest.raises(ValueError):
        make(spoken_stop_words=["two words"])


# ================================================================ in the bridge: outputs, games, schedule, speech
from pishock_bridge.session.actions import GameNote, Metronome, Prepare, Voice  # noqa: E402
from pishock_bridge.session.games import GameRun, GameSpec  # noqa: E402
from pishock_bridge.session.template import Template, brief, list_templates, load_template  # noqa: E402

VIBE = "dglab:CC:00:00:00:00:01:A"
ESTIM_B = "dglab:BB:00:00:00:00:01:B"


def make_full(template=None, **overrides):
    cfg = SessionConfig(buttons=dict(B), beacon="pawprint:AA:00:00:00:00:06",
                        outputs=[OutputRole(DG, "estim-a", "level", 40), OutputRole(ESTIM_B, "estim-b", "level", 30),
                                 OutputRole(VIBE, "vibe-a", "level", 60), OutputRole(SHOCK, "shock", "pulse", 15)],
                        **{"update_every_s": 0, "pulse_intensity": 10, "title_cards": False, **overrides}).validate()
    clock = Clock()
    core = StateCore(cfg, SessionLog(None, clock), clock, random.Random(1),
                     template or load_template("thirty-minutes", CLASSIC), {})
    return core, clock


def opened_full(**overrides):
    core, clock = make_full(**overrides)
    frames(core, clock)
    actions = core.handle(Event("button", {"label": "B2", "pressed": True}))   # B2 opens the session
    core.handle(Event("button", {"label": "B2", "pressed": False}))
    assert core.state is State.RUNNING
    return core, clock, actions


def test_levels_per_output_and_group_each_clamped():
    core, clock, _ = opened_full()
    actions = core.apply(parse_reply("level:estim=35,vibe=50"))
    assert {(a.output, a.level) for a in actions if isinstance(a, SetLevel)} == {(DG, 35), (ESTIM_B, 30), (VIBE, 50)}
    actions = core.apply(parse_reply("level:vibe-a=+20"))
    assert [(a.output, a.level) for a in actions if isinstance(a, SetLevel)] == [(VIBE, 60)]     # ceiling 60
    actions = core.apply(parse_reply("level:down"))
    assert {(a.output, a.level) for a in actions if isinstance(a, SetLevel)} == {(DG, 30), (ESTIM_B, 25), (VIBE, 55)}
    core.apply(parse_reply("level:shock=50"))                     # a pulse output never gets a level
    assert SHOCK not in core.levels
    assert any("no level output called 'nothing'" in n for n in notes(core)) is False
    core.apply(parse_reply("level:nothing=5"))
    assert any("no level output called 'nothing'" in n for n in notes(core))


def test_stop_speaks_the_bridges_own_line_and_plays_the_stop_cue():
    core, clock, _ = opened_full()
    actions = core.handle(Event("button", {"label": "B1", "pressed": True}))
    assert isinstance(actions[0], StopAll)
    says = [a for a in actions if isinstance(a, Say)]
    assert [s.ooc for s in says] == [True] and says[0].text == core.cfg.ooc_stop_line
    assert any(isinstance(a, Cue) and a.name == "stop" for a in actions)
    # while stopped, the Master's lines are on screen only
    reply = core.apply(parse_reply('tone:tease | speak "Come back."'))
    assert not any(isinstance(a, Say) for a in reply)


def test_b2_or_a_message_opens_and_setup_takes_prepared_lines():
    core, clock = make_full()
    actions = core.apply(parse_reply('prepare:scold "There\'s the pull."\nprepare:praise "Good."\nvoice:blend'))
    assert any(isinstance(a, Prepare) and a.lines == [("scold", "There's the pull."), ("praise", "Good.")]
               for a in actions)
    assert any(isinstance(a, Voice) and a.name == "blend" for a in actions)
    assert core.state is State.SETUP
    frames(core, clock)
    core.handle(Event("button", {"label": "B2", "pressed": True}))
    assert core.state is State.RUNNING and core.phase_id == "OPEN"


NO_CHECKINS = {"checkin_min_s": 1e6, "checkin_max_s": 1e6 + 1}


def test_schedule_runs_phases_default_games_and_ends_without_the_master():
    core, clock, _ = opened_full(**NO_CHECKINS)
    out = advance(core, clock, 61)                              # minute 1: phase 1, the first default game
    assert core.phase_id == "P1" and core.game == "Count"
    assert any(isinstance(a, GameNote) and a.name == "Count" for a in out)
    out = advance(core, clock, 61)                              # Count ends -> graded
    assert any(n.startswith("result: Count MISS") for n in notes(core))     # nobody pressed
    assert core.game is None                                    # a rest between games
    out = advance(core, clock, core.template.rest_s)            # then the next default game
    assert core.game == "Metronome" and any(isinstance(a, Metronome) and a.bpm == 60 for a in out)
    out = advance(core, clock, 13 * 60 - core.session_time() + 1, step=0.5)
    assert core.phase_id == "BREAK"
    advance(core, clock, 2 * 60, step=0.5)
    assert core.phase_id == "P2"
    advance(core, clock, 13 * 60, step=0.5)
    assert core.phase_id == "CLOSE"
    advance(core, clock, 2 * 60 + 2, step=0.5)
    assert core.state is State.ENDED and any("session's time is up" in n for n in notes(core))


def test_the_master_picks_games_and_results_come_back_on_its_next_turn():
    core, clock, _ = opened_full()
    actions = core.apply(parse_reply("game:Count"))
    assert core.game == "Count" and any(isinstance(a, GameNote) for a in actions)
    for _ in range(12):
        clock.t += 0.5
        frames(core, clock)
        core.handle(Event("button", {"label": "B2", "pressed": True}))
        clock.t += 0.1
        core.handle(Event("button", {"label": "B2", "pressed": False}))
    assert core.state is State.RUNNING                              # game presses are not a burst
    out = advance(core, clock, 60)
    asks = [a for a in out if isinstance(a, AskConductor) and a.kind == "game_done"]
    assert asks and "result: Count PASS (presses 12, target 12)" in asks[0].line
    assert core.results[-1]["grade"] == "pass"


def test_next_game_waits_for_the_current_one_and_pulls_are_allowed_in_a_pull_game():
    core, clock, _ = opened_full(**NO_CHECKINS)
    core.apply(parse_reply("game:Pulls | next:Zero"))
    assert core.game == "Pulls" and core.next_game == "Zero"
    for _ in range(6):
        clock.t += 2
        frames(core, clock)
        core.handle(Event("button", {"label": "B3", "pressed": True}))
        clock.t += 0.5
        core.handle(Event("button", {"label": "B3", "pressed": False}))
    assert core.state is State.RUNNING                              # pulls in a pull game: no burst
    advance(core, clock, 90)
    assert core.results[-1]["game"] == "Pulls" and core.results[-1]["grade"] == "pass"
    advance(core, clock, core.template.rest_s + 1)
    assert "game Zero started (it waited its turn)" in notes(core)    # next: comes after a rest
    core.apply(parse_reply("game:Nonsense"))
    assert any("unknown game 'Nonsense'" in n for n in notes(core))


def test_a_metronome_game_grades_presses_on_the_beat():
    spec = GameSpec.from_dict("M", {"seconds": 10, "metronome_bpm": 60, "grade": "on_beat", "target": 0.7,
                                    "tolerance": 1})
    run = GameRun(spec, 100.0)
    for beat in run.beat_times()[:8]:
        run.press(beat + 0.05)
    run.press(run.beat_times()[8] + 0.5)                       # one off the beat
    result = run.result()
    assert result["on_beat"] == 8 and result["off_beat"] == 1 and result["grade"] == "pass"
    odd = GameRun(GameSpec.from_dict("O", {"seconds": 10, "metronome_bpm": 60, "every": 2, "grade": "on_beat"}), 0)
    assert len(odd.beat_times()) == 5


@pytest.mark.parametrize("data,inputs,grade", [
    ({"grade": "timing", "countdown": 5, "seconds": 5, "tolerance": 0.3}, [("press", 5.2)], "pass"),
    ({"grade": "timing", "countdown": 5, "seconds": 5, "tolerance": 0.3}, [("press", 4.0)], "miss"),
    ({"grade": "race", "seconds": 10}, [("press", 1)] * 3, "pass"),
    ({"grade": "gap", "seconds": 30, "max_gap_s": 8}, [("press", t) for t in (5, 12, 19, 26)], "pass"),
    ({"grade": "gap", "seconds": 30, "max_gap_s": 8}, [("press", 5)], "miss"),
    ({"grade": "quiet", "seconds": 30, "quiet_db": -40, "max_loud_s": 2},
     [("level", t / 10, -30) for t in range(10, 60)], "miss"),
    ({"grade": "quiet", "seconds": 30, "quiet_db": -40, "max_loud_s": 2},
     [("level", t / 10, -55) for t in range(10, 60)], "pass"),
    ({"grade": "cuts", "seconds": 30, "max_cuts": 0}, [("cut", 3)], "miss"),
    ({"grade": "words", "seconds": 30, "words": ["close", "hold"], "target": 2},
     [("word", 3, "close"), ("word", 4, "zero"), ("word", 5, "hold")], "pass"),
])
def test_every_grade_kind(data, inputs, grade):
    run = GameRun(GameSpec.from_dict("G", data), 0.0)
    for item in inputs:
        kind, t = item[0], item[1]
        if kind == "press":
            run.press(t)
        elif kind == "level":
            run.level(t, item[2], False)
        elif kind == "cut":
            run.cut(t)
        elif kind == "word":
            run.word(t, item[2])
    assert run.result()["grade"] == grade


def test_race_must_match_the_best_earlier_run():
    run = GameRun(GameSpec.from_dict("Race", {"grade": "race", "seconds": 10}), 0.0, best=5)
    for t in range(4):
        run.press(t + 1)
    assert run.result() == {"game": "Race", "grade": "miss", "presses": 4, "best_before": 5}


def test_hearing_is_routed_by_state_and_game_and_red_always_stops():
    core, clock, _ = opened_full()
    core.handle(Event("heard", {"text": "I'm fine, keep going"}))
    assert notes(core)[-1] == 'heard: "I\'m fine, keep going"'
    core.apply(parse_reply("game:Report"))
    clock.t += 1
    before = len(notes(core))
    core.handle(Event("heard", {"text": "this is so much"}))        # in a game: only its words
    core.handle(Event("heard_word", {"word": "close"}))
    assert notes(core)[before:] == ["said close"]
    core.handle(Event("heard", {"text": "red"}))                    # the safeword, even in a game
    assert core.state is State.STOPPED
    count = len(notes(core))
    core.handle(Event("heard", {"text": "hello?"}))                 # stopped: dropped
    core.handle(Event("heard_word", {"word": "hold"}))
    assert len(notes(core)) == count


def test_quiet_game_uses_the_loudness_stream():
    core, clock, _ = opened_full()
    core.mic_confirmed = True                     # a listening game needs the microphone confirmed
    core.apply(parse_reply("game:Quiet"))
    for _ in range(50):
        clock.t += 0.1
        frames(core, clock)
        core.handle(Event("level", {"db": -20, "muted": False}))
    advance(core, clock, 90)
    assert core.results[-1]["game"] == "Quiet" and core.results[-1]["grade"] == "miss"


def test_a_civet_cut_counts_in_an_edge_game():
    core, clock, _ = opened_full(civet="civet:EE")
    core.apply(parse_reply("game:Edge | level:estim=20"))
    clock.t += 1
    actions = core.handle(Event("civet", {"edge": "squeeze"}))
    assert all(a.level == 0 for a in actions if isinstance(a, SetLevel)) and actions
    advance(core, clock, 120)
    assert core.results[-1]["grade"] == "miss" and core.results[-1]["cuts"] == 1


def test_update_turns_send_what_happened_when_the_master_was_quiet():
    core, clock, _ = opened_full(update_every_s=20)
    core.decisions.clear()
    core.handle(Event("heard", {"text": "it's getting intense"}))
    out = advance(core, clock, 21)
    updates = [a for a in out if isinstance(a, AskConductor) and a.kind == "update"]
    assert updates and 'heard: "it\'s getting intense"' in updates[0].line and "request=INFO update" in updates[0].line


def test_stop_ends_the_game_without_a_grade_and_the_game_restarts_after_the_pause():
    # Diara, 2026-12-20: the typed sentence after a stop leads into a pause (to get back into position), and the
    # game the stop broke off comes back with a fresh clock; the broken attempt is not graded.
    core, clock, _ = opened_full()
    core.apply(parse_reply("game:Count"))
    core.handle(Event("button", {"label": "B1", "pressed": True}))
    assert core.game is None and not core.results
    core.handle(Event("chat_user", {"text": "I'm okay, let's continue please"}))
    assert core.state is State.PAUSED and core.game is None
    press(core, clock, "B2", hold=2.5)
    assert core.state is State.RUNNING and core.game == "Count" and not core.results
    assert "Count restarted after the pause" in notes(core)


def test_templates_load_and_the_brief_tells_the_master_everything():
    assert list_templates() == [("hosted", "Master-hosted session")]     # the 30-minute template is gone
    template = load_template("thirty-minutes", CLASSIC)
    assert [p.id for p in template.phases] == ["OPEN", "P1", "BREAK", "P2", "CLOSE"]
    assert len(template.phases[1].games) == 6 and len(template.phases[3].games) == 5
    core, _ = make_full()
    text = brief(template, core.cfg, ["blend", "warm"])
    for needle in ("estim-a: level, ceiling 40", "shock: pulse (zaps up to 15 %", "level:estim=30,vibe=+10",
                   'prepare:TONE "line"', "OddBeats", "Voices: blend, warm", "can never"):
        assert needle in text
    with pytest.raises(ValueError):
        Template.from_dict({"id": "x", "minutes": 10, "phases": [{"id": "A", "start_min": 1}], "games": {}})
    with pytest.raises(ValueError):
        Template.from_dict({"id": "x", "minutes": 10, "phases": [{"id": "A", "start_min": 0, "games": ["Z"]}],
                            "games": {}})


def test_context_line_has_levels_by_name_and_the_next_checkin():
    from pishock_bridge.session.wire import context_line
    core, clock, _ = opened_full(scheduled_checkins=True, b2_burst=(3, 10.0))
    core.apply(parse_reply("level:estim-a=20"))
    line = context_line(core, "check", "DECIDE x")
    assert line.startswith("[bridge] ") and "levels=estim-a 20, estim-b 0, vibe-a 0" in line
    assert "next_checkin=" in line and "level estim-a 20%" in line


# ---------------------------------------------------------------- the Master's wiring (requirements memo R1-R5)
def test_brief_states_the_pulse_from_the_real_settings():
    core, _ = make_full(pulse_intensity=25)
    core.cfg.outputs[-1].max_seconds, core.cfg.outputs[-1].gap_s = 5.0, 20.0
    text = brief(load_template("thirty-minutes", CLASSIC), core.cfg)
    assert "shock: up to 15 % and 5 s, at least 20 s between zaps. Anything inside them is yours to choose." in text
    assert "device:pulse:50:3" in text and "device:pulse alone gives 15 % for 0.3 s" in text
    assert 'pulse refused (too soon): NAME gap N s remaining' in text and "capped to" in text
    core, _ = make_full()
    core.cfg.outputs = [o for o in core.cfg.outputs if o.role != "pulse"]
    assert "Pulse: no pulse output is configured; device:pulse is refused." in brief(
        load_template("thirty-minutes", CLASSIC), core.cfg)


def test_brief_documents_every_tone_tts_hold_and_the_answer_deadline():
    core, _ = make_full()
    text = brief(load_template("thirty-minutes", CLASSIC), core.cfg)
    for tone in ("praise", "scold", "tease", "command", "neutral", "cold", "flat", "playful"):
        assert tone in text
    from pishock_bridge.session.commands import TONES
    assert TONES == {"praise", "scold", "tease", "cold", "flat", "command", "playful", "neutral"}
    assert 'tts "line"' in text and "always spoken, whatever its length" in text
    assert "spoken if 20 words or fewer" in text
    assert "level:hold" in text and "explicitly no change" in text
    assert "Answer within 10 s" in text and "came too late" in text


def test_every_tone_has_a_voice_delivery():
    from pishock_bridge.play.config import PlayConfig
    from pishock_bridge.session.commands import TONES
    cfg = PlayConfig()
    delivered = {tone: cfg.tone(tone)[0] for tone in TONES}
    assert delivered == {"praise": "praise", "scold": "scold", "tease": "tease", "command": "command",
                         "neutral": "neutral", "cold": "neutral", "flat": "neutral", "playful": "tease"}


def test_level_hold_is_an_explicit_no_change():
    core, clock, _ = opened_full()
    core.apply(parse_reply("level:estim=20"))
    cmd = parse_reply("level:hold | tone:praise")
    assert cmd.level == "hold" and not cmd.unknown
    assert not [a for a in core.apply(cmd) if isinstance(a, SetLevel)] and core.levels[DG] == 20


def test_a_late_reply_is_not_applied_and_the_master_hears_about_it():
    from pishock_bridge.session.wire import context_line
    core, clock, _ = opened_full()
    ask = core.ask("game_done", "DECIDE next")[0]
    advance(core, clock, core.cfg.decision_timeout_s + 1)
    actions = core.handle(Event("conductor_reply", {"decision_id": ask.decision_id,
                                                     "text": "level:estim=35 | game:Count"}))
    assert actions == [] and core.levels[DG] == 0 and core.game is None
    line = context_line(core, "update", "INFO")
    assert "conductor absent (game_done): default applied" in line
    assert "your reply to game_done came too late (after 10 s) and was not applied: level:estim=35 | game:Count" in line


def test_prepare_in_an_ordinary_reply_while_running():
    core, clock, _ = opened_full()
    actions = core.apply(parse_reply('tone:praise | prepare:scold "That\'s a miss." | speak "Good."'))
    assert any(isinstance(a, Prepare) and a.lines == [("scold", "That's a miss.")] for a in actions)
    assert any(isinstance(a, Say) and a.text == "Good." for a in actions)   # the quoted prepare isn't spoken


def test_the_brief_survives_markdown_and_its_examples_parse():
    """The chat renders markdown, which drops anything that looks like an HTML tag (<tone> vanished
    once in review). No placeholder may use angle brackets, and the examples must do what they say."""
    import re as _re
    core, _ = make_full()
    text = brief(load_template("thirty-minutes", CLASSIC), core.cfg)
    assert not _re.search(r"<[A-Za-z/][^>]*>", text)
    example = _re.search(r"e\.g\. (prepare:\S+ \"[^\"]+\")", text).group(1)
    cmd = parse_reply(example)
    assert cmd.prepare == [("scold", "There's the pull.")] and not cmd.unknown
    for line in ('prepare:TONE "line"'.replace("TONE", tone) for tone in ("praise", "playful", "flat")):
        assert parse_reply(line).prepare and not parse_reply(line).unknown


# ---------------------------------------------------------------- the truth channel (ask:, prelude:)
def truths(core):
    return [e["text"] for e in core.log.recent if e["kind"] == "truth"]


def reply(core, text):
    return core.handle(Event("conductor_reply", {"text": text}))


def says(actions):
    return [a.text for a in actions if isinstance(a, Say)]


def test_ask_speaks_the_prelude_then_the_question_and_the_answer_is_a_truth_entry():
    core, clock, _ = opened()
    mic_on(core)
    reply(core, 'prelude:"Truth now."')
    actions = reply(core, 'tone:tease | ask:"Are you okay?"')
    assert says(actions) == ["Truth now. Are you okay?"]
    assert any(isinstance(a, Post) and "Are you okay?" in a.text for a in actions)
    assert core.truth_question == "Are you okay?"
    clock.t += 4
    answer = core.handle(Event("heard", {"text": "Yes, I'm fine, honestly."}))
    asks = [a for a in answer if isinstance(a, AskConductor)]
    assert len(asks) == 1 and asks[0].kind == "truth" and core.truth_until is None
    assert truths(core)[-1] == 'answer (spoken, 4s) to "Are you okay?": "Yes, I\'m fine, honestly."'
    lines = asks[0].line.splitlines()
    assert lines[1].startswith("truth: ") and "asked: \"Are you okay?\"" in lines[1] and "I'm fine" in lines[1]
    assert not any("heard:" in n or "I'm fine" in n for n in notes(core))     # never mixed with heard:


def test_a_question_already_carrying_the_prelude_is_not_doubled_and_typed_answers_count():
    core, clock, _ = opened()
    mic_on(core)
    reply(core, 'prelude:"Truth now."')
    assert says(reply(core, 'ask:"Truth now. Still with me?"')) == ["Truth now. Still with me?"]
    answer = core.handle(Event("chat_user", {"text": "yes, still here"}))
    assert any(isinstance(a, AskConductor) and a.kind == "truth" for a in answer)
    assert truths(core)[-1].startswith('answer (typed, ')


def test_an_unanswered_question_becomes_a_checkin_and_a_missed_one_stops():
    core, clock, _ = opened(truth_window_s=30, scheduled_checkins=True, b2_burst=(3, 10.0))
    mic_on(core)
    reply(core, 'prelude:"Truth now."')
    reply(core, 'ask:"Are you okay?"')
    actions = advance(core, clock, 29)
    assert core.checkin_until is None and core.truth_until is not None
    actions = advance(core, clock, 1.2)
    assert core.truth_until is None and core.checkin_until is not None
    assert kinds(actions).count("Cue") == 1 and says(actions) == ["Truth now.", "Check-in. Press two."]
    assert truths(core)[-2:] == ["no answer to \"Are you okay?\" in 30 s: check-in instead", "check-in"]
    advance(core, clock, 20.5)
    assert core.state is State.STOPPED and core.stop_reason == "missed check-in"
    assert truths(core)[-1] == "missed check-in"


def test_the_unanswered_questions_checkin_is_answered_with_b2_as_usual():
    core, clock, _ = opened(scheduled_checkins=True, b2_burst=(3, 10.0))
    mic_on(core)
    reply(core, 'ask:"Are you okay?"')
    advance(core, clock, 30.2)
    answered = press(core, clock, "B2", 0.2)
    assert core.state is State.RUNNING and core.checkin_until is None
    assert any(isinstance(a, AskConductor) and a.kind == "checkin_answered" for a in answered)


def test_scheduled_checkins_play_the_prelude_and_report_on_the_truth_line():
    core, clock, _ = opened(scheduled_checkins=True, b2_burst=(3, 10.0))
    actions = advance(core, clock, core.checkin_due - clock.t + 0.1)
    assert says(actions) == ["Diara. Press Button 2.", "Check-in. Press two."]   # the Session page's default
    press(core, clock, "B2", 0.2)
    reply(core, 'prelude:"Truth now."')
    actions = advance(core, clock, core.checkin_due - clock.t + 0.1)
    cue = next(i for i, a in enumerate(actions) if isinstance(a, Cue) and a.name == "checkin")
    assert isinstance(actions[cue + 1], Say) and actions[cue + 1].text == "Truth now."
    assert actions[cue + 2].text == "Check-in. Press two." and actions[cue + 2].ooc     # the bridge's own words
    assert any(isinstance(a, Post) and "press B2" in a.text for a in actions)
    answered = press(core, clock, "B2", 0.2)
    line = next(a for a in answered if isinstance(a, AskConductor)).line
    assert "truth: " in line and "check-in answered in" in line
    assert not any("check-in" in n for n in notes(core))


def test_prelude_is_prepared_silently_and_can_be_cleared():
    core, clock = make()
    actions = reply(core, 'prelude:"Truth now."')                      # works before the session opens
    assert kinds(actions) == ["Prepare"] and core.prelude == "Truth now."
    reply(core, "prelude:off")
    assert core.prelude == ""


def test_ask_is_refused_unless_running_and_never_while_another_question_or_a_checkin_is_open():
    core, clock, _ = opened(scheduled_checkins=True, b2_burst=(3, 10.0))
    mic_on(core)
    reply(core, 'ask:"One?"')
    assert says(reply(core, 'ask:"Two?"')) == [] and "ask refused (a question is already open)" in notes(core)
    core.handle(Event("heard", {"text": "fine"}))
    advance(core, clock, core.checkin_due - clock.t + 0.1)
    assert core.checkin_until is not None
    assert says(reply(core, 'ask:"Three?"')) == [] and "ask refused (a check-in is open)" in notes(core)
    press(core, clock, "B1")
    assert says(reply(core, 'ask:"Four?"')) == [] and "ask refused (state STOPPED)" in notes(core)


def test_safety_is_unchanged_while_a_question_is_open():
    core, clock, _ = opened()
    mic_on(core)
    reply(core, 'ask:"Are you okay?"')
    core.handle(Event("heard", {"text": "red"}))
    assert core.state is State.STOPPED and core.truth_until is None
    assert truths(core)[-1] == "question withdrawn (stopped)"
    core, clock, _ = opened()
    reply(core, 'ask:"Are you okay?"')
    core.handle(Event("chat_user", {"text": "stop"}))
    assert core.state is State.STOPPED
    core.handle(Event("chat_user", {"text": "I am fine, please continue now"}))     # a pause first
    assert core.state is State.PAUSED
    press(core, clock, "B2", hold=2.5)
    assert core.state is State.RUNNING
    reply(core, 'ask:"Are you okay?"')
    press(core, clock, "B1")
    assert core.state is State.STOPPED
    core.handle(Event("heard", {"text": "continue, I'm okay, really"}))            # speech never resumes
    assert core.state is State.STOPPED


def test_a_scheduled_checkin_waits_for_an_open_question():
    core, clock, _ = opened(scheduled_checkins=True, b2_burst=(3, 10.0))
    mic_on(core)
    clock.t = core.checkin_due - 1
    reply(core, 'ask:"Are you okay?"')
    advance(core, clock, 5)
    assert core.checkin_until is None
    core.handle(Event("heard", {"text": "yes"}))
    advance(core, clock, 0.2)
    assert core.checkin_until is not None


def test_a_question_pauses_the_games_speech_grading():
    core, clock, _ = opened_full()
    mic_on(core)
    core.start_game("Report", "test")
    reply(core, 'ask:"Are you okay?"')
    core.handle(Event("heard_word", {"word": "close"}))
    assert "said close" not in notes(core)
    core.handle(Event("heard", {"text": "yes, close to it"}))
    assert core.game == "Report" and truths(core)[-1].startswith("answer (spoken")
    core.handle(Event("heard_word", {"word": "close"}))
    assert "said close" in notes(core)


def test_a_bridge_line_coming_back_from_the_chat_never_counts_as_typed():
    core, clock, _ = opened()
    core.handle(Event("chat_user", {"text": "[bridge] t=00:00:30 state=RUNNING log: 00:20 STOP: B1 pressed"}))
    assert core.state is State.RUNNING                          # "STOP" in a bridge line stops nothing
    press(core, clock, "B1")
    echo = '[bridge] OUT OF CHARACTER. To go on, reply in a full sentence that includes the word "continue".'
    core.handle(Event("chat_user", {"text": echo}))
    assert core.state is State.STOPPED                          # and its "continue" resumes nothing
    assert not any("participant typed" in n for n in notes(core))


def test_b1_before_the_session_opens_is_a_real_stop_that_b2_cannot_skip():
    # Found in a real run: B1 pressed while waiting to open did nothing visible, and the next B2 opened the session.
    core, clock = make()
    frames(core, clock)
    actions = press(core, clock, "B1")
    assert core.state is State.STOPPED and core.stop_reason == "B1 pressed"
    assert any(isinstance(a, Cue) and a.name == "stop" for a in actions)
    assert any(isinstance(a, Say) and a.ooc for a in actions)
    press(core, clock, "B2")
    core.handle(Event("hotkey", {"name": "open"}))
    assert core.state is State.STOPPED                          # neither B2 nor "Open now" skips the stop
    core.handle(Event("chat_user", {"text": "I am fine, I want to continue now"}))
    assert core.state is State.SETUP                            # back to waiting, not into the session
    press(core, clock, "B2")
    assert core.state is State.RUNNING and core.session_time() < 1


def test_the_end_word_after_a_stop_before_the_start_ends_it():
    core, clock = make()
    frames(core, clock)
    press(core, clock, "B1")
    core.handle(Event("chat_user", {"text": "end"}))
    assert core.state is State.ENDED


def test_prepare_is_capped_per_reply_and_says_so():
    core, clock, _ = opened()
    lines = 'speak "Go."\n' + "\n".join(f'prepare:command "Line {i}."' for i in range(20))
    actions = core.apply(parse_reply(lines))
    assert [len(a.lines) for a in actions if type(a).__name__ == "Prepare"] == [8]
    assert "prepare: only the first 8 of 20 lines are made" in notes(core)


def test_games_the_hardware_cannot_play_are_left_out():
    template = load_template("thirty-minutes", CLASSIC)
    same, none = template.playable(pulls=True, civet=True, mic=True)
    assert same is template and none == {}
    today, left_out = template.playable(pulls=False, civet=False, mic=False)
    assert left_out == {"Pulls": "no B3/B4", "Report": "no microphone", "Edge": "no civet", "Quiet": "no microphone"}
    assert all(g not in left_out for p in today.phases for g in p.games) and "Pulls" not in today.games
    assert "Left out today" in today.notes_for_master[-1] and "Pulls (no B3/B4)" in today.notes_for_master[-1]
    assert "Pulls" in template.games                              # the saved template is untouched
    core = StateCore(SessionConfig(buttons=dict(B), outputs=[OutputRole(DG, "estim-a", "level", 40)]).validate(),
                     SessionLog(None, Clock()), Clock(), random.Random(1), today, {})
    assert core.template.game("Pulls") is None


def test_the_session_clock_stops_at_the_end():
    core, clock, _ = opened()
    advance(core, clock, 5)
    core.end("test")
    at_end = core.session_time()
    clock.t += 60
    assert core.session_time() == at_end


def test_while_stopped_or_paused_the_masters_lines_are_shown_never_spoken():
    core, clock, _ = opened()
    press(core, clock, "B1")
    actions = core.apply(parse_reply('tone:neutral | speak "All off. Breathe."'))
    assert not any(isinstance(a, Say) for a in actions)
    assert core.line == {"text": "All off. Breathe.", "tone": "neutral", "spoken": False,
                         "note": "shown only: the session is stopped"}
    assert [l["text"] for l in core.lines] == ["Stopped. Everything is off. Are you with me?", "All off. Breathe."]
    core, clock, _ = opened()
    core.pause("test")
    assert not any(isinstance(a, Say) for a in core.apply(parse_reply('speak "Still here?"')))
    assert core.line["note"] == "shown only: the session is paused"


def test_the_display_keeps_the_last_three_lines():
    core, clock, _ = opened()
    for text in ("One.", "Two.", "Three.", "Four."):
        core.apply(parse_reply(f'tone:praise | speak "{text}"'))
    assert [l["text"] for l in core.lines] == ["Two.", "Three.", "Four."] and core.line["text"] == "Four."


def test_games_show_a_live_counter():
    from pishock_bridge.session.games import GameRun, GameSpec
    count = GameRun(GameSpec("Count", 60, grade="count", target=12), 0.0)
    for t in (1, 2, 3):
        count.press(t)
    assert count.progress(5) == "presses 3/12"
    beat = GameRun(GameSpec("Metronome", 60, grade="on_beat", metronome_bpm=60, target=0.7, tolerance=3), 0.0)
    beat.press(1.05)
    beat.press(1.5)
    assert beat.progress(2.1) == "on the beat 1/3 · off 1"
    zero = GameRun(GameSpec("Zero", 5, grade="timing", countdown=10), 0.0)
    assert zero.progress(3) == "count 7" and zero.progress(10) == "zero: now"
    race = GameRun(GameSpec("Race", 10, grade="race", countdown=5), 0.0, best=14)
    assert race.progress(2) == "count 3" and race.progress(6) == "presses 0 · best 14"
    gap = GameRun(GameSpec("KeepAlive", 90, grade="gap", max_gap_s=8), 0.0)
    gap.press(4)
    assert gap.progress(10) == "6 s since the last press (at most 8)"
    assert GameRun(GameSpec("Edge", 120, grade="cuts"), 0.0).progress(1) == "cuts 0 (allowed 0)"


def test_holding_b2_for_a_long_time_is_not_a_lost_button():
    # Found in a test session: holding B2 for ~9 s stopped everything ("B2 readings stopped").
    core, clock, _ = opened(scheduled_checkins=True, b2_burst=(3, 10.0))
    core.handle(Event("button", {"label": "B2", "pressed": True}))     # held, no release
    for _ in range(40):                                         # 40 s held, only B1 keeps its heartbeat
        clock.t += 1
        core.handle(Event("frame", {"label": "B1"}))
        core.tick()
    assert core.state is State.RUNNING
    core.handle(Event("sensor", {"label": "B2", "connected": False}))
    assert core.state is State.PAUSED                           # a real loss pauses at once


def test_every_game_word_in_a_sentence_counts_and_unsure_speech_is_ignored():
    # Found in a test session: "zero zero hold" counted nothing in Report, because only single-word
    # utterances were scored.
    core, clock, _ = opened_full()
    core.mic_confirmed = True
    core.start_game("Report", "test")
    core.handle(Event("heard", {"text": "Zero, zero... hold.", "confidence": 0.76}))
    assert core.game_run.words and [w for _t, w in core.game_run.words] == ["zero", "zero", "hold"]
    core.handle(Event("heard", {"text": "close", "confidence": 0.2}))
    assert len(core.game_run.words) == 3                        # too unsure: not counted
    core.handle(Event("heard", {"text": "red", "confidence": 0.1}))
    assert core.state is State.STOPPED                          # the safeword counts whatever the confidence


def test_late_presses_right_after_a_game_are_not_a_burst():
    # Found in a test session: quick presses just after a game paused everything ("B2 burst").
    core, clock, _ = opened_full(scheduled_checkins=True, b2_burst=(3, 10.0))
    core.start_game("Count", "test")
    advance(core, clock, core.game_run.ends_at - clock.t + 0.1)          # the game ends
    for _ in range(4):
        press(core, clock, "B2", 0.1)
    assert core.state is State.RUNNING
    advance(core, clock, 5)                                              # later, a burst still pauses
    for _ in range(3):
        press(core, clock, "B2", 0.1)
    assert core.state is State.PAUSED


def test_the_metronome_allows_for_a_steady_delay():
    # From a test session: presses landed ~0.14 s after the beat (sound + Bluetooth); with a 0.15 s window
    # only 29 of 56 counted. The delay is measured from the presses themselves and allowed for.
    from pishock_bridge.session.games import GameRun, GameSpec
    import random as _random
    rng = _random.Random(3)
    spec = GameSpec("Metronome", 60, grade="on_beat", metronome_bpm=60, target=0.7, tolerance=3)
    run = GameRun(spec, 0.0)
    for beat in run.beat_times():
        run.press(beat + 0.14 + rng.uniform(-0.08, 0.08))
    result = run.result()
    assert result["grade"] == "pass" and result["on_beat"] == len(run.beat_times())
    assert 110 <= result["delay_ms"] <= 170
    sloppy = GameRun(spec, 0.0)                                   # random presses still miss
    for beat in sloppy.beat_times():
        sloppy.press(beat + rng.uniform(-0.5, 0.5))
    assert sloppy.result()["grade"] == "miss"
    on_time = GameRun(spec, 0.0)
    for beat in on_time.beat_times():
        on_time.press(beat + 0.01)
    assert on_time.result()["delay_ms"] <= 20 and on_time.result()["grade"] == "pass"


def test_a_game_started_with_a_spoken_line_waits_for_the_line():
    # Found in a test session: the Master's line and Zero's countdown shared one voice while the game clock
    # had already started; the spoken zero came 4.7 s after the real one.
    core, clock, _ = opened_full()
    actions = core.apply(parse_reply('tone:scold | speak "Zero presses. You froze. That is another pulse." | game:Zero'))
    assert core.game is None and [type(a).__name__ for a in actions] == ["Say"]
    assert "game Zero starts after your line" in notes(core)
    advance(core, clock, 1.0)
    assert core.game is None
    advance(core, clock, 3.5)                                   # 0.8 s + 0.42 s x 8 words, then it starts
    assert core.game == "Zero"
    core._end_game(silent=True)
    silent = core.apply(parse_reply("game:Count"))              # no line: starts at once, as before
    assert core.game == "Count" and "GameNote" in [type(a).__name__ for a in silent]



def test_without_a_default_prelude_a_checkin_is_the_cue_and_the_instruction():
    core, clock, _ = opened(default_prelude="", scheduled_checkins=True, b2_burst=(3, 10.0))
    actions = advance(core, clock, core.checkin_due - clock.t + 0.1)
    assert says(actions) == ["Check-in. Press two."]


def test_a_question_does_not_start_with_the_default_checkin_prelude():
    core, clock, _ = opened()                                   # default "Diara. Press Button 2."
    mic_on(core)
    assert says(reply(core, 'ask:"Are you okay?"')) == ["Are you okay?"]
