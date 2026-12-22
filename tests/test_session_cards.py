from pathlib import Path
"""Step 2: cards, checks, judge:, ask:yesno on B2, and the microphone confirmation."""
from pishock_bridge.session.actions import AskConductor, Event, Post, Say
from pishock_bridge.session.cards import parse_check
from pishock_bridge.session.commands import parse_reply
from pishock_bridge.session.core import State
from pishock_bridge.session import wire

CLASSIC = Path(__file__).parent / "fixtures" / "templates"   # the old 30-minute template, for the rules it tests

from test_session_core import advance, frames, make, mic_on, notes, opened, opened_full, press, reply, says, truths


def asks(actions, kind=None):
    return [a for a in actions if isinstance(a, AskConductor) and (kind is None or a.kind == kind)]


def started(core, clock):
    """Until the check's clock runs (it starts once its rule has been spoken)."""
    advance(core, clock, max(0.0, core.card.run.starts_at - clock.t) + 0.2)


def hold(core, clock, label, seconds):
    out = core.handle(Event("button", {"label": label, "pressed": True}))
    out += advance(core, clock, seconds)
    return out + core.handle(Event("button", {"label": label, "pressed": False}))


# ------------------------------------------------------------ grammar
def test_the_grammar_reads_cards_checks_judge_and_yes_no_questions():
    cmd = parse_reply('card:"Hands flat on your thighs." | check:still=B2,30 | speak "Now."')
    assert (cmd.card, cmd.check, cmd.text) == ("Hands flat on your thighs.", "still=b2,30", "Now.")
    assert parse_reply('judge:miss "She moved."').judge == ("miss", "She moved.")
    cmd = parse_reply('ask:yesno "Did you keep still?"')
    assert (cmd.ask, cmd.ask_yesno) == ("Did you keep still?", True)
    assert parse_reply('judge:maybe "x"').unknown and parse_reply('card:hello').unknown


def test_checks_are_validated_and_limited():
    assert parse_check("hold=B2,20").target == 20 and parse_check("hold=B2,20").seconds == 30
    assert parse_check("count=b2,6,30").target == 6
    assert parse_check("words=hold,3,60").label == "hold"
    assert parse_check("motion=B3,30").label == "B3"
    for bad in ("still=B1,30", "motion=B2,30", "still=B2,500", "count=B2,0,30", "quiet=", "dance=B2,5", "hold=B1,5"):
        assert parse_check(bad) is None, bad


# ------------------------------------------------------------ cards with checks
def test_a_card_is_spoken_with_its_rule_waits_for_ready_and_its_check_passes():
    core, clock, _ = opened()
    actions = reply(core, 'tone:command | card:"Hands flat on your thighs." | check:still=B2,10')
    assert says(actions) == ["Hands flat on your thighs.", "Don't press B2 for 10 seconds.", "Press two when ready."]
    assert any(isinstance(a, Post) and a.text.startswith("[bridge] Card: Hands flat") for a in actions)
    assert "card=waiting-for-ready" in wire.context_line(core, "update", None)
    ready = press(core, clock, "B2")
    assert notes(core)[-1] == "card ready (B2)" and asks(ready, "update")
    out = advance(core, clock, 20)
    assert notes(core)[-1].startswith('card "Hands flat on your thighs.": pass - check still=b2,10: 10 s kept')
    assert asks(out, "card_done") and core.results[-1]["by"] == "measured"


def test_a_press_during_still_is_a_miss_at_once_and_never_a_pause():
    core, clock, _ = opened()
    reply(core, 'check:still=B2,30')
    started(core, clock)
    out = press(core, clock, "B2")
    assert core.card.result["result"] == "miss" and "B2 pressed at" in core.card.result["why"]
    assert asks(out, "card_done") and core.state is State.RUNNING


def test_ready_times_out_and_the_check_starts_anyway():
    core, clock, _ = opened()
    reply(core, 'card:"Kneel." | check:still=B2,5')
    out = advance(core, clock, core.cfg.card_ready_s + 6)
    assert "card ready (timeout)" in notes(core) and asks(out, "update")


def test_hold_passes_when_held_long_enough_and_misses_when_let_go_early():
    core, clock, _ = opened()
    reply(core, 'check:hold=B2,5')
    started(core, clock)
    hold(core, clock, "B2", 6)
    assert core.card.result["result"] == "pass" and core.state is State.RUNNING
    reply(core, 'check:hold=B2,8')
    started(core, clock)
    hold(core, clock, "B2", 2)
    assert core.card.result["result"] == "miss" and core.card.result["why"].startswith("released after 2 s of 8")
    reply(core, 'check:hold=B2,8')
    advance(core, clock, 14)
    assert core.card.result["why"] == "B2 not pressed within 10 s"


def test_counted_presses_for_a_card_are_not_a_burst():
    core, clock, _ = opened()
    reply(core, 'check:count=B2,4,20')
    started(core, clock)
    for _ in range(4):
        press(core, clock, "B2")
        advance(core, clock, 0.3)
    assert core.state is State.RUNNING and core.card.result["result"] == "pass"
    reply(core, 'check:count=B2,4,6')
    started(core, clock)
    press(core, clock, "B2")
    advance(core, clock, 8)
    assert core.card.result["why"] == "1 of 4 presses"


def test_motion_misses_on_a_pull_and_needs_the_button_set_up():
    core, clock, _ = opened()
    reply(core, 'check:motion=B3,20')
    started(core, clock)
    press(core, clock, "B3")
    assert core.card.result["result"] == "miss" and core.state is State.RUNNING
    core2, clock2, _ = opened()
    core2.cfg.buttons.pop("B3")
    reply(core2, 'check:motion=B3,20')
    assert notes(core2)[-1] == "card refused: B3 is not set up (check:motion=b3,20)" and core2.card is None


def test_checks_that_need_the_microphone_are_refused_until_it_is_confirmed():
    core, clock, _ = opened()
    reply(core, 'card:"Not a sound." | check:quiet=20')
    assert notes(core)[-1] == "card refused: microphone not confirmed (check:quiet=20)" and core.card is None
    reply(core, 'ask:"How do you feel?"')
    assert notes(core)[-1] == "ask refused: microphone not confirmed (use ask:yesno)"
    mic_on(core)
    reply(core, 'check:quiet=20')
    started(core, clock)
    core.handle(Event("heard", {"text": "ah", "confidence": 0.9}))
    assert core.card.result["result"] == "miss" and core.card.result["why"].startswith('heard "ah"')
    reply(core, 'check:words=hold,2,20')
    started(core, clock)
    core.handle(Event("heard", {"text": "hold hold", "confidence": 0.9}))
    assert core.card.result["result"] == "pass"


def test_a_card_during_a_game_waits_for_the_game_and_game_plus_card_is_graded_by_the_game():
    core, clock, _ = opened_full()
    reply(core, "game:Count")
    assert core.game_run is not None
    reply(core, 'card:"Then kneel." | check:still=B2,10')
    assert core.card is None and core.pending_card is not None and "waits for game Count to end" in notes(core)[-1]
    advance(core, clock, core.game_run.ends_at - clock.t + 1)
    assert core.card is not None and core.card.ready_until is not None
    core2, clock2, _ = opened_full()
    advance(core2, clock2, 61)                      # into phase 1, so the game ends in the card's phase
    press(core2, clock2, "B2") if core2.checkin_until else None
    core2._end_game(silent=True)                    # the template's own game: a running one would finish first
    reply(core2, 'game:Count | card:"Count them for me."')
    assert core2.card.game == "Count" and "shown with game Count" in notes(core2)[-1]
    advance(core2, clock2, core2.pending_game[1] - clock2.t + 0.5)
    advance(core2, clock2, core2.game_run.ends_at - clock2.t + 0.5)
    assert core2.card.ended and core2.card.result["by"] == "measured"
    reply(core2, 'judge:pass "I liked it."')
    assert notes(core2)[-1].startswith("judge refused: measured result stands")


def test_checkins_wait_for_a_card_and_questions_are_refused_meanwhile():
    core, clock, _ = opened()
    reply(core, 'card:"Still." | check:still=B2,60')
    core.checkin_due = clock.t + 1
    advance(core, clock, 5)
    assert core.checkin_until is None
    reply(core, 'ask:yesno "Are you okay?"')
    assert notes(core)[-1].startswith("ask refused (a card is waiting for ready")
    advance(core, clock, core.cfg.card_defer_s)
    assert core.checkin_until is not None or truths(core)[-1] == "check-in answered" or "check-in" in truths(core)


def test_stop_withdraws_a_card():
    core, clock, _ = opened()
    reply(core, 'card:"Hold on." | check:hold=B2,10')
    press(core, clock, "B1")
    assert core.state is State.STOPPED and core.card.ended and 'card "Hold on." withdrawn (stopped)' in notes(core)


# ------------------------------------------------------------ ask:yesno
def test_yes_no_on_b2_once_yes_twice_no_and_it_counts_as_a_checkin():
    core, clock, _ = opened(scheduled_checkins=True)
    actions = reply(core, 'ask:yesno "Did you keep your hands flat the whole time?"')
    assert says(actions)[-1] == "One press yes, two presses no."
    due = core.checkin_due
    press(core, clock, "B2")
    out = advance(core, clock, 2)
    assert truths(core)[-1] == 'answer (B2): yes to "Did you keep your hands flat…"'
    assert asks(out, "truth") and core.checkin_due != due and core.truth_until is None
    reply(core, 'ask:yesno "Did you move?"')
    press(core, clock, "B2")
    advance(core, clock, 0.5)
    press(core, clock, "B2")
    advance(core, clock, 2)
    assert truths(core)[-1] == 'answer (B2): no to "Did you move?"'
    press(core, clock, "B2")                 # one more press soon after a "no": no pause
    assert core.state is State.RUNNING


def test_three_presses_are_unclear_asked_once_more_then_reported():
    core, clock, _ = opened()
    reply(core, 'ask:yesno "Did you move?"')
    for _ in range(3):
        press(core, clock, "B2")
        advance(core, clock, 0.3)
    out = advance(core, clock, 2)
    assert core.state is State.RUNNING and says(out) == ["Unclear. One press yes, two presses no."]
    assert truths(core)[-1] == 'answer unclear to "Did you move?": asked again' and core.truth_until is not None
    for _ in range(4):
        press(core, clock, "B2")
        advance(core, clock, 0.3)
    out = advance(core, clock, 2)
    assert truths(core)[-1] == 'answer unclear to "Did you move?"' and asks(out, "truth")
    assert core.state is State.RUNNING and core.truth_until is None


def test_a_spoken_or_typed_yes_no_answers_too_and_b1_still_stops():
    core, clock, _ = opened()
    reply(core, 'ask:yesno "Ready?"')
    core.handle(Event("heard", {"text": "yes I am", "confidence": 0.9}))
    assert truths(core)[-1] == 'answer (spoken): yes to "Ready?"'
    reply(core, 'ask:yesno "Ready?"')
    core.handle(Event("chat_user", {"text": "no"}))
    assert truths(core)[-1] == 'answer (typed): no to "Ready?"'
    reply(core, 'ask:yesno "Ready?"')
    press(core, clock, "B1")
    assert core.state is State.STOPPED


def test_no_answer_to_a_yes_no_question_becomes_a_checkin():
    core, clock, _ = opened(scheduled_checkins=True)
    reply(core, 'ask:yesno "Ready?"')
    advance(core, clock, core.cfg.truth_window_s + 1)
    assert truths(core)[-2:] == ['no answer to "Ready?" in 15 s: check-in instead', "check-in"]


# ------------------------------------------------------------ judge:
def test_judge_scores_an_unmeasured_card_from_the_answer_and_never_twice():
    core, clock, _ = opened()
    reply(core, 'card:"Keep your knees apart."')
    press(core, clock, "B2")                        # ready
    advance(core, clock, 10)
    reply(core, 'ask:yesno "Did you keep them apart?"')
    press(core, clock, "B2")
    press(core, clock, "B2")
    advance(core, clock, 2)
    reply(core, 'judge:miss "You said you closed them."')
    assert notes(core)[-1] == ('judged miss: card "Keep your knees apart." "You said you closed them." '
                               "(from Diara's answer)")
    assert core.results[-1]["basis"] == "from Diara's answer" and core.card.ended
    reply(core, 'judge:pass "Changed my mind."')
    assert notes(core)[-1] == 'judge refused: card "Keep your knees apart." is already scored'


def test_judge_never_reaches_into_an_earlier_phase():
    core, clock, _ = opened()
    reply(core, 'card:"Hands up."')
    press(core, clock, "B2")
    core.phase_id = "P2"                            # a new phase since
    reply(core, 'judge:miss "late"')
    assert notes(core)[-1] == "judge ignored: nothing to judge in this phase"


def test_judge_on_an_answer_without_a_card_and_while_waiting_for_ready():
    core, clock, _ = opened()
    reply(core, 'ask:yesno "Did you do it?"')
    press(core, clock, "B2")
    advance(core, clock, 2)
    reply(core, 'judge:pass "good"')
    assert notes(core)[-1] == 'judged pass: answer \'yes\' to "Did you do it?" "good" (from Diara\'s answer)'
    reply(core, 'card:"Wait."')
    reply(core, 'judge:pass "x"')
    assert notes(core)[-1] == "judge refused: the card is still waiting for B2 ready"


# ------------------------------------------------------------ the microphone
def test_the_microphone_is_confirmed_by_clear_speech_and_lost_when_readings_stop():
    core, clock = make()
    frames(core, clock)
    assert "mic=unconfirmed" in wire.context_line(core, "update", None)
    core.handle(Event("level", {"db": -50}))
    core.handle(Event("heard", {"text": "mumble", "confidence": 0.1}))
    assert not core.mic_confirmed and core.heard_last["how"] == "too unsure: not used"
    core.handle(Event("heard", {"text": "ready", "confidence": 0.9}))
    assert core.mic_confirmed and notes(core)[-1] == 'microphone confirmed (heard "ready")'
    assert core.heard_last["how"] == "not used (waiting to open)" and core.state is State.SETUP
    assert "mic=confirmed" in wire.context_line(core, "update", None)
    advance(core, clock, core.cfg.mic_silent_s + 1)
    assert not core.mic_confirmed and notes(core)[-1].startswith("microphone not confirmed any more")


def test_the_brief_carries_the_reach_rule_and_the_microphone_rule():
    from pishock_bridge.session.template import brief, load_template
    core, _ = make()
    text = brief(load_template("thirty-minutes", CLASSIC), core.cfg)
    assert "B1 stays in the participant's hand or within reach" in text
    assert "mic=unconfirmed" in text and "ask:yesno" in text and "judge:pass" in text and "check:still" in text
