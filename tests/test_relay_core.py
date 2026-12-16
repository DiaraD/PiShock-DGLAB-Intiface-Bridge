"""StateCore: every safety rule, with a fake clock and no I/O."""
import random

import pytest

from relay.actions import (Alert, AskConductor, Cue, Event, Light, Post, Pulse, Say, SetLevel, StopAll)
from relay.commands import parse_reply
from relay.config import RelayConfig
from relay.core import State, StateCore
from relay.sessionlog import SessionLog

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
    cfg = RelayConfig(buttons=dict(B), beacon="pawprint:AA:00:00:00:00:06", level_outputs=[DG],
                      pulse_output=SHOCK, ceilings={DG: 40, SHOCK: 15}, pulse_intensity=10,
                      alert_url="", **overrides).validate()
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
    assert kinds(core.handle(Event("button", {"label": "B1", "pressed": True}))) == ["StopAll"]   # SETUP
    core, clock, _ = opened()
    actions = core.handle(Event("button", {"label": "B1", "pressed": True}))
    assert core.state is State.STOPPED and isinstance(actions[0], StopAll)
    assert any(isinstance(a, Light) and a.color == "red" for a in actions)
    assert any(isinstance(a, Post) and "OUT OF CHARACTER" in a.text for a in actions)
    again = core.handle(Event("button", {"label": "B1", "pressed": True}))
    assert kinds(again) == ["StopAll"]


@pytest.mark.parametrize("text", ["stop", "RED please", "safeword!"])
def test_stop_word_in_chat(text):
    core, clock, _ = opened()
    actions = core.handle(Event("chat_user", {"text": text}))
    assert core.state is State.STOPPED and isinstance(actions[0], StopAll)


def test_b1_or_b2_silence_or_disconnect_stops_other_sensors_pause():
    core, clock, _ = opened()
    clock.t += 3.2
    core.handle(Event("frame", {"label": "B2"}))
    actions = core.tick()
    assert core.state is State.STOPPED and "B1 readings stopped" in core.stop_reason
    core, clock, _ = opened()                                  # a held B2 has no heartbeat for a while
    core.handle(Event("button", {"label": "B2", "pressed": True}))
    clock.t += 5
    core.handle(Event("frame", {"label": "B1"}))
    core.tick()
    assert core.state is State.RUNNING
    clock.t += 5.5
    core.handle(Event("frame", {"label": "B1"}))
    core.tick()
    assert core.state is State.STOPPED and "B2" in core.stop_reason
    core, clock, _ = opened()
    core.handle(Event("sensor", {"label": "B2", "connected": False}))
    assert core.state is State.STOPPED
    core, clock, _ = opened()
    core.handle(Event("sensor", {"sensor": "civet:CC", "connected": False}))
    assert core.state is State.PAUSED


def test_bridge_loss_stops():
    core, clock, _ = opened()
    core.handle(Event("bridge", {"connected": False}))
    assert core.state is State.STOPPED


# ---------------------------------------------------------------- check-ins
def test_checkin_window_answer_and_miss():
    core, clock, _ = opened()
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
    core, clock, _ = opened()
    clock.t = core.checkin_due - 1
    core.open_game_window(30)
    advance(core, clock, 5)
    assert core.checkin_until is None
    core.open_game_window(30)
    advance(core, clock, 27)
    assert core.checkin_until is not None          # never delayed by more than 30 s


# ---------------------------------------------------------------- bursts and tension
def test_b2_burst_and_pull_burst_pause():
    core, clock, _ = opened()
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
    assert not any(isinstance(a, Say) for a in actions)       # no in-character speech while paused
    r = core.handle(Event("chat_user", {"text": "yes I want to continue now"}))
    assert core.state is State.PAUSED and "B2 first" in r[0].text
    press(core, clock, "B2", 0.2)
    r = core.handle(Event("chat_user", {"text": "continue"}))
    assert core.state is State.PAUSED and "full sentence" in r[0].text
    core.handle(Event("chat_user", {"text": "I'm fine and I want to continue."}))
    assert core.state is State.RUNNING


def test_missed_checkin_while_paused_stops():
    core, clock, _ = opened()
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
    long = "word " * 20
    assert core.apply(parse_reply(f'tone:tease | speak "{long.strip()}"')) == []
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
    assert first.startswith("[relay] t=00:00:") and "state=RUNNING" in first and "request=DECIDE next_game" in first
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
    core, clock = make()                                       # before the session: outputs to zero
    actions = core.handle(Event("heard", {"text": "red"}))
    assert core.state is State.SETUP and isinstance(actions[0], StopAll)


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
    from relay.wire import context_line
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
