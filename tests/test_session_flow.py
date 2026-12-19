"""Diara's third test (2026-12-19): title cards, no check-ins, no B2 burst, B2 loss pauses, the Master's
reaction comes before the next game, the microphone said out loud, a dry-run Master that reacts."""
import asyncio

from pishock_bridge.session.actions import AskConductor, Event, Say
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
    assert truths(core)[-1] == 'no answer to "Ready?" in 30 s' and core.state is State.RUNNING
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


def test_b2_lost_pauses_and_b1_lost_stops():
    core, clock, _ = opened()
    core.handle(Event("sensor", {"label": "B2", "connected": False}))
    assert core.state is State.PAUSED and "PAUSE: B2 disconnected" in notes(core)
    core, clock, _ = opened()
    clock.t += 3.5
    core.handle(Event("frame", {"label": "B1"}))
    core.tick()
    assert core.state is State.PAUSED                              # a B2 blip (the 12:13 stop) now pauses
    core.handle(Event("sensor", {"label": "B1", "connected": False}))
    assert core.state is State.STOPPED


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
