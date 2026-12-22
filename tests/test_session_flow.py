"""Diara's third test (2026-12-19): title cards, no check-ins, no B2 burst, B2 loss pauses, the Master's
reaction comes before the next game, the microphone said out loud, a dry-run Master that reacts."""
import asyncio

from pishock_bridge.session.actions import AskConductor, Event, Post, Say
from pishock_bridge.session.conductor import ScriptedConductor
from pishock_bridge.session.core import State
from pishock_bridge.session import wire

from test_session_core import advance, frames, make, notes, opened, opened_full, press, reply, says, truths


def test_no_checkins_ever_and_a_missed_answer_stops_nothing():
    core, clock, _ = opened()
    assert core.checkin_due is None and "next_checkin" not in wire.context_line(core, "update", None)
    advance(core, clock, 600)
    assert core.state is State.RUNNING and "check-in" not in truths(core)
    reply(core, 'ask:yesno "Ready?"')
    out = advance(core, clock, core.cfg.truth_window_s + 1)
    assert truths(core)[-1] == 'no answer to "Ready?" in 15 s' and core.state is State.RUNNING
    assert any(isinstance(a, AskConductor) and a.kind == "truth" for a in out)


def test_b2_never_pauses_however_fast_it_is_pressed():
    core, clock, _ = opened()
    for _ in range(8):
        press(core, clock, "B2", hold=0.05)
    assert core.state is State.RUNNING


def test_every_game_shows_its_rules_and_waits_for_b2_ready():
    core, clock, _ = opened_full(title_cards=True)
    actions = reply(core, "game:Count")
    spoken = says(actions)
    assert spoken[0].startswith("Next: Count. Press B2 exactly 12 times") and spoken[1] == "Press two when ready."
    assert core.game_run is None and core.title["name"] == "Count"
    assert "waiting_for_ready=Count" in wire.context_line(core, "update", None)
    advance(core, clock, 90)                                       # no clock runs, nobody is thrown in
    assert core.game_run is None
    reply(core, 'ask:yesno "Ready?"')
    assert notes(core)[-1] == "ask refused (game Count is waiting for B2 ready)"
    press(core, clock, "B2")
    assert core.game_run is not None and core.game_run.presses == []    # "ready" is not a game press
    assert "game Count started (Master, ready on B2)" in notes(core)
    press(core, clock, "B2")
    assert len(core.game_run.presses) == 1


def test_the_default_game_waits_for_the_masters_reaction_to_an_answer():
    core, clock, _ = opened_full()
    advance(core, clock, 61)                                       # phase 1 has games
    if core.game_run is not None:
        advance(core, clock, core.game_run.ends_at - clock.t + 0.5)
    for kind_id in list(core.decisions):
        core.decisions.pop(kind_id)
    reply(core, 'ask:yesno "Are you having fun?"')
    press(core, clock, "B2")
    press(core, clock, "B2")
    advance(core, clock, 2)
    assert truths(core)[-1] == 'answer (B2): no to "Are you having fun?"'
    advance(core, clock, 7)
    assert core.game_run is None                                   # the Master's reaction comes first
    reply(core, 'stop:confirm')
    assert core.state is State.PAUSED


def test_b2_lost_pauses_and_b1_lost_pauses_too():
    core, clock, _ = opened()
    core.handle(Event("sensor", {"label": "B2", "connected": False}))
    assert core.state is State.PAUSED and "PAUSE: B2 disconnected" in notes(core)
    core, clock, _ = opened()
    clock.t += 3.5
    core.handle(Event("frame", {"label": "B1"}))
    core.tick()
    assert core.state is State.PAUSED                              # a B2 blip (the 12:13 stop) now pauses
    core.handle(Event("sensor", {"label": "B1", "connected": False}))
    assert core.state is State.PAUSED                              # still paused, not stopped


def test_a_quick_b1_drop_pauses_and_nothing_resumes_until_b1_is_back():
    # Diara, 2026-12-20: "B1 quick disconnect go into pause not stop mode, otherwise it breaks all games".
    core, clock, _ = opened()
    core.handle(Event("sensor", {"label": "B1", "connected": False}))
    assert core.state is State.PAUSED and "PAUSE: B1 disconnected" in notes(core)
    hold_b2_without_readings(core, clock, 2.5)
    assert core.state is State.PAUSED and "resume refused: B1 is not connected" in notes(core)
    core.handle(Event("chat_user", {"text": "I am fine, continue"}))
    assert core.state is State.PAUSED
    core.handle(Event("sensor", {"label": "B1", "connected": True}))
    core.handle(Event("frame", {"label": "B1"}))
    core.handle(Event("frame", {"label": "B2"}))
    hold_b2_without_readings(core, clock, 2.5)
    assert core.state is State.RUNNING
    press(core, clock, "B1")
    assert core.state is State.STOPPED                             # a B1 press still stops at once


def test_the_microphone_state_is_said_out_loud():
    core, clock = make()
    frames(core, clock)
    actions = core.handle(Event("heard", {"text": "ready", "confidence": 0.9}))
    assert says(actions) == ["Microphone OK. Press two to begin."]
    core2, clock2 = make()
    frames(core2, clock2)
    actions = core2.handle(Event("chat_user", {"text": "hello"}))
    assert "Microphone not confirmed. Answers on button two." in says(actions)


def test_the_dry_run_master_praises_a_pass_zaps_a_miss_and_stops_on_a_no():
    async def scenario():
        c = ScriptedConductor(latency_s=0)
        first = await c.decide("[bridge] request=DECIDE next game_done\nlog: result: Count PASS (presses 12)")
        assert "card:" in first                                    # the first game is followed by a card
        second = await c.decide("[bridge] request=DECIDE next game_done\nlog: result: Count MISS (presses 3)")
        assert "device:pulse" in second and "scold" in second
        third = await c.decide("[bridge] request=DECIDE next game_done\nlog: result: Count PASS (presses 12)")
        assert "card:" in third                                    # the hold card
        fourth = await c.decide("[bridge] request=DECIDE next game_done\nlog: result: Zero PASS")
        assert "praise" in fourth or "tease" in fourth
        done = await c.decide("[bridge] request=DECIDE next card_done\nlog: card \"x\": miss - check still")
        assert "device:pulse" in done
        no = await c.decide("[bridge] request=DECIDE truth truth\ntruth: answer (B2): no to \"Fun?\"")
        assert "stop:confirm" in no
    asyncio.run(scenario())


def hold_b2_without_readings(core, clock, seconds):
    """Hold B2 the way a real PawPrint does: no readings from it while held, B1 keeps sending."""
    core.handle(Event("button", {"label": "B2", "pressed": True}))
    out = []
    end = clock.t + seconds
    while clock.t < end:
        clock.t += 0.5
        core.handle(Event("frame", {"label": "B1"}))
        out += core.tick()
    out += core.handle(Event("button", {"label": "B2", "pressed": False}))
    core.handle(Event("frame", {"label": "B1"}))
    out += core.tick()
    return out


def test_a_long_b2_hold_never_pauses_when_it_is_let_go():
    # Diara's log 16:48:25: B2 held 12.8 s, paused 60 ms after the release ("B2 readings stopped").
    core, clock, _ = opened()
    hold_b2_without_readings(core, clock, 12.8)
    assert core.state is State.RUNNING


def test_after_a_pause_hold_b2_two_seconds_or_say_continue_with_b2():
    core, clock, _ = opened()
    press(core, clock, "B1")
    clock.t += 0.3
    core.handle(Event("button", {"label": "B1", "pressed": True}))          # B1 twice: pause
    assert core.state is State.PAUSED
    hold_b2_without_readings(core, clock, 2.5)
    assert core.state is State.RUNNING and "resumed after the pause (B2 held 2.5 s)" in notes(core)

    core, clock, _ = opened()
    core.handle(Event("sensor", {"label": "B2", "connected": False}))       # B2 dropped: pause
    core.handle(Event("sensor", {"label": "B2", "connected": True}))
    advance(core, clock, core.cfg.reconnect_settle_s + 0.5)   # presses right after a reconnect are ignored
    press(core, clock, "B2")
    core.handle(Event("heard", {"text": "I am okay continue", "confidence": 0.7}))
    assert core.state is State.RUNNING and 'resumed after the pause (B2, then "continue" said)' in notes(core)

    core, clock, _ = opened()
    core.handle(Event("sensor", {"label": "B2", "connected": False}))
    core.handle(Event("heard", {"text": "continue", "confidence": 0.8}))
    assert core.state is State.PAUSED and core.heard_last["how"] == "continue: now press B2"
    core.handle(Event("sensor", {"label": "B2", "connected": True}))
    advance(core, clock, core.cfg.reconnect_settle_s + 0.5)
    press(core, clock, "B2")
    assert core.state is State.RUNNING


def test_after_a_stop_only_a_typed_sentence_resumes():
    core, clock, _ = opened()
    press(core, clock, "B1")
    clock.t += 2
    hold_b2_without_readings(core, clock, 3)
    core.handle(Event("heard", {"text": "continue", "confidence": 0.9}))
    assert core.state is State.STOPPED
    core.handle(Event("chat_user", {"text": "I am fine, continue please"}))
    assert core.state is State.PAUSED                             # a stop leads into a pause (Diara, 2026-12-20)
    hold_b2_without_readings(core, clock, 2.5)
    assert core.state is State.RUNNING


def test_three_words_with_continue_resume_and_one_word_is_refused_with_the_rule():
    # Diara: "everything good continue" was refused (4 words needed). Now 3.
    core, clock, _ = opened()
    press(core, clock, "B1")
    out = core.handle(Event("chat_user", {"text": "continue"}))
    assert core.state is State.STOPPED
    assert any(isinstance(a, Post) and "at least 3 words" in a.text and '"continue"' in a.text for a in out)
    core.handle(Event("chat_user", {"text": "everything good continue"}))
    assert core.state is State.PAUSED
    hold_b2_without_readings(core, clock, 2.5)
    assert core.state is State.RUNNING


def test_the_stop_message_names_the_3_word_rule_and_pause_presses_are_not_check_ins():
    # Diara's run 2026-12-20: the stop message still asked for "a full sentence", and B2 presses during a pause
    # reached the Master as "check-in answered in 52.0s" although there are no check-ins.
    core, clock, _ = opened()
    out = press(core, clock, "B1")
    stop = next(a.text for a in out if isinstance(a, Post) and "OUT OF CHARACTER" in a.text)
    assert "at least 3 words" in stop and "full sentence" not in stop
    clock.t += 0.3
    core.handle(Event("button", {"label": "B1", "pressed": True}))          # B1 twice: pause
    assert core.state is State.PAUSED
    clock.t += 1
    press(core, clock, "B2")
    core.handle(Event("heard", {"text": "continue", "confidence": 0.8}))
    assert core.state is State.RUNNING
    assert not any("check-in" in t for t in truths(core))
    assert "B2 pressed during the pause" in notes(core)
