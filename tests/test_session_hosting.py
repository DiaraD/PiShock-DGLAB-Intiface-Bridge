"""The Master hosts (2026-12-20): zap range, patterns, custom games, debt and points, rounds, the stop-pause-restart
path and live settings. Diara's decisions and the Master's answers, built as one round."""
import math
import struct
import wave

from pishock_bridge.session.actions import AskConductor, Event, Pattern, Post, Pulse, Say, SetLevel
from pishock_bridge.session.commands import parse_reply
from pishock_bridge.session.config import SessionConfig
from pishock_bridge.session.core import State
from pishock_bridge.session.games import custom_spec
from pishock_bridge.session.ledger import Ledger
from pishock_bridge.session.library import SavedGames, find_pattern
from pishock_bridge.session.template import brief, load_template

from test_hub import hub  # noqa: F401  (the hub fixture)
from test_session_core import (DG, ESTIM_B, SHOCK, VIBE, advance, frames, make_full, notes, press, reply,
                               truths)

LIBRARY = {"coyote": [("Steady", "Steady"), ("Sine", "Sine"), ("Tide", "dg:TIDE"), ("Air Waves", "dg:AIR_WAVES")],
           "opossum": [("Steady", "Steady"), ("Sine", "Sine")], "audio": {"rain": "/x/rain.wav"}, "folder": "/x"}


def hosted(ledger=None, saved=None, **overrides):
    core, clock = make_full(template=load_template("hosted"), **overrides)
    core.cfg.kinds = {DG: "coyote", ESTIM_B: "coyote", VIBE: "opossum", SHOCK: "pishock"}
    core.cfg.patterns = LIBRARY
    if ledger is not None:
        core.ledger = ledger
    if saved is not None:
        core.saved = saved
    frames(core, clock)
    core.handle(Event("chat_user", {"text": "hello, I'm ready"}))
    assert core.state is State.RUNNING
    return core, clock


def pulses(actions):
    return [a for a in actions if isinstance(a, Pulse)]


# ---------------------------------------------------------------- the Master hosts
def test_nothing_starts_by_itself_and_a_silent_master_is_noted_after_five_minutes():
    core, clock = hosted()
    advance(core, clock, 5 * 60 + 1, step=0.5)
    assert core.game is None and core.title is None and not core.results      # no default games
    assert any("no reply from you for 5 min" in n for n in notes(core))
    assert core.state is State.RUNNING


def test_the_length_is_diaras_and_zero_means_no_limit():
    core, clock = hosted()
    core.template.minutes = 0
    advance(core, clock, 45 * 60, step=2.0)
    assert core.state is State.RUNNING
    core.template.minutes = 1
    advance(core, clock, 1)
    assert core.state is State.ENDED and any("session's time is up" in n for n in notes(core))


# ---------------------------------------------------------------- zaps inside Diara's range
def test_a_zap_inside_the_range_is_the_masters_and_more_is_capped_and_said():
    core, clock = hosted()
    shock = core.cfg.output(SHOCK)
    shock.ceiling, shock.max_seconds, shock.gap_s = 100, 5.0, 10.0
    out = pulses(reply(core, "device:pulse:50:3"))
    assert [(p.output, p.intensity, p.seconds) for p in out] == [(SHOCK, 50, 3.0)]
    assert "pulse shock 50% 3s" in notes(core)
    advance(core, clock, 4)
    assert not pulses(reply(core, "device:pulse:20:1"))
    assert "pulse refused (too soon): shock gap 6 s remaining" in notes(core)
    from pishock_bridge.session.wire import context_line
    assert "pulse_wait=shock:6s" in context_line(core, "update", "INFO")
    advance(core, clock, 7)
    shock.ceiling = 60
    out = pulses(reply(core, "device:pulse:shock:90:8"))
    assert [(p.intensity, p.seconds) for p in out] == [(60, 5.0)]
    assert any("strength capped to 60 % (asked 90 %); length capped to 5 s (asked 8 s)" in n for n in notes(core))


def test_a_gap_of_zero_allows_zaps_back_to_back_and_the_powerbox_can_be_a_pulse_output():
    core, clock = hosted()
    core.cfg.output(SHOCK).gap_s = 0
    assert pulses(reply(core, "device:pulse:10:1")) and pulses(reply(core, "device:pulse:10:1"))
    estim = core.cfg.output(ESTIM_B)
    estim.role, estim.ceiling, estim.max_seconds, estim.gap_s = "pulse", 40, 2.0, 0
    out = pulses(reply(core, "device:pulse:estim-b:30:1.5"))
    assert [(p.output, p.intensity, p.seconds) for p in out] == [(ESTIM_B, 30, 1.5)]
    assert not pulses(reply(core, "device:pulse:nothing:30:1")) and any(
        "no pulse output called 'nothing'" in n for n in notes(core))


def test_the_pulse_grammar():
    cmd = parse_reply("device:pulse:50:3 | device:pulse:shock:40:2.5s")
    assert (cmd.pulse_target, cmd.pulse_intensity, cmd.pulse_seconds) == ("shock", 40, 2.5) and not cmd.unknown
    cmd = parse_reply("device:pulse:40")
    assert (cmd.pulse_target, cmd.pulse_intensity, cmd.pulse_seconds) == (None, 40, None)


# ---------------------------------------------------------------- patterns
def test_a_pattern_is_confirmed_and_an_unknown_name_is_refused_not_kept_silently():
    core, clock = hosted()
    out = [a for a in reply(core, 'pattern:estim="Air Waves"') if isinstance(a, Pattern)]
    assert {(a.output, a.key) for a in out} == {(DG, "dg:AIR_WAVES"), (ESTIM_B, "dg:AIR_WAVES")}
    assert "pattern estim-a: Air Waves" in notes(core) and "pattern estim-b: Air Waves" in notes(core)
    assert not [a for a in reply(core, "pattern:estim-a=Tid") if isinstance(a, Pattern)]
    assert "pattern refused: 'Tid' is not in the library for estim-a (still Air Waves)" in notes(core)
    out = [a for a in reply(core, "pattern:estim-a=wav:rain,vibe=sine") if isinstance(a, Pattern)]
    assert {(a.output, a.key, a.audio) for a in out} == {(DG, None, "/x/rain.wav"), (VIBE, "Sine", None)}
    out = [a for a in reply(core, "pattern:estim-a=off") if isinstance(a, Pattern)]
    assert out[0].key is None and out[0].audio is None and "pattern estim-a: back to the saved one" in notes(core)
    assert not [a for a in reply(core, "pattern:shock=Tide") if isinstance(a, Pattern)]


def test_pattern_names_ignore_case_spaces_and_dashes():
    assert find_pattern(LIBRARY, "coyote", "air-waves")[1] == "dg:AIR_WAVES"
    assert find_pattern(LIBRARY, "coyote", "TIDE")[1] == "dg:TIDE"
    assert find_pattern(LIBRARY, "coyote", "rain")[2] == "/x/rain.wav"
    assert find_pattern(LIBRARY, "opossum", "Tide") is None


# ---------------------------------------------------------------- stop -> pause -> the game again
def test_a_pause_restarts_the_game_with_a_fresh_clock_and_the_attempt_does_not_count():
    core, clock = hosted(title_cards=True)
    reply(core, "game:Count")
    assert core.title["name"] == "Count"
    press(core, clock, "B2")                                   # ready: the clock starts
    assert core.game == "Count"
    press(core, clock, "B2")
    press(core, clock, "B1")
    clock.t += 0.3
    core.handle(Event("button", {"label": "B1", "pressed": True}))   # B1 twice: pause
    assert core.state is State.PAUSED and core.game is None and not core.results
    press(core, clock, "B2", hold=2.5)
    assert core.state is State.RUNNING and core.title["name"] == "Count"     # its title card again
    assert "Count restarted after the pause" in notes(core)


def test_after_a_stop_the_typed_sentence_leads_into_a_pause_then_b2_held_goes_on():
    core, clock = hosted(title_cards=True)
    reply(core, "game:Metronome")
    press(core, clock, "B1")
    assert core.state is State.STOPPED
    out = core.handle(Event("chat_user", {"text": "okay I'm good, continue"}))
    assert core.state is State.PAUSED and core.title is None
    assert any(isinstance(a, Post) and "get back into position" in a.text for a in out)
    core.handle(Event("heard", {"text": "continue", "confidence": 0.9}))
    assert core.state is State.PAUSED                          # "continue" alone isn't enough: B2 too
    press(core, clock, "B2")
    assert core.state is State.RUNNING and core.title["name"] == "Metronome"


# ---------------------------------------------------------------- custom games
def test_the_master_invents_a_game_in_one_reply_and_it_is_graded_like_any_other():
    core, clock = hosted()
    reply(core, 'game:new name="Twelve" rules="12 presses, any pace" measure=count target=12 seconds=30 save=no')
    assert core.game == "Twelve"
    for _ in range(12):
        press(core, clock, "B2")
    advance(core, clock, 31)
    assert core.results[-1]["game"] == "Twelve" and core.results[-1]["grade"] == "pass"
    assert any(n.startswith("result: Twelve PASS") for n in notes(core))


def test_a_bad_game_is_refused_with_the_reason():
    core, clock = hosted()
    reply(core, 'game:new name="Long" rules="' + "x" * 201 + '" measure=count target=5')
    assert any("rules too long for the title card (201 characters, at most 200)" in n for n in notes(core))
    reply(core, 'game:new name="Odd" rules="do it" measure=juggle')
    assert any("game:new refused: measure must be one of" in n for n in notes(core))
    reply(core, 'game:new name="Count" rules="do it" measure=count target=3')
    assert any("Count is already a game in the library" in n for n in notes(core))
    assert core.game is None


def test_hold_and_judge_games():
    spec, why = custom_spec({"name": "H", "rules": "hold", "measure": "hold", "target": "5", "seconds": "20"})
    assert spec is not None and spec.grade == "hold"
    core, clock = hosted()
    reply(core, 'game:new name="Hold Five" rules="Hold B2 for 5 s." measure=hold target=5 seconds=20 save=no')
    core.handle(Event("button", {"label": "B2", "pressed": True}))
    advance(core, clock, 6)
    core.handle(Event("button", {"label": "B2", "pressed": False}))
    advance(core, clock, 15)
    assert core.results[-1]["grade"] == "pass" and core.results[-1]["longest_hold_s"] >= 5
    reply(core, 'game:new name="Pose" rules="Kneel, hands behind your back." measure=judge seconds=10 save=no')
    advance(core, clock, 11)
    assert any("Pose ended: not measured, score it with judge:pass|miss" in n for n in notes(core))
    reply(core, 'judge:pass "held the pose"')
    assert core.results[-1]["grade"] == "pass" and 'judged pass: game Pose "held the pose"' in notes(core)


def test_save_ask_asks_after_the_game_and_a_yes_keeps_it_for_the_next_session(tmp_path):
    saved = SavedGames(tmp_path / "games.json")
    core, clock = hosted(saved=saved)
    reply(core, 'game:new name="Twelve" rules="12 presses, any pace" measure=count target=12 seconds=10')
    advance(core, clock, 11)
    assert core.truth_question == "Keep the game Twelve for later sessions?" and core.truth_yesno
    press(core, clock, "B2")
    advance(core, clock, core.cfg.yesno_gap_s + 0.1)
    assert "game Twelve kept for later sessions (Diara said yes)" in notes(core)
    again = SavedGames(tmp_path / "games.json")
    assert again.games["Twelve"]["rules"] == "12 presses, any pace"
    core2, clock2 = hosted(saved=again)
    reply(core2, "game:Twelve")
    assert core2.game == "Twelve"
    text = brief(load_template("hosted"), core2.cfg, saved=again)
    assert "Games you kept from earlier sessions" in text and "Twelve (count" in text


def test_save_yes_keeps_it_at_once(tmp_path):
    saved = SavedGames(tmp_path / "games.json")
    core, clock = hosted(saved=saved)
    reply(core, 'game:new name="Quick" rules="5 presses" measure=count target=5 seconds=10 save=yes')
    assert "Quick" in SavedGames(tmp_path / "games.json").games and "game Quick kept for later sessions" in notes(core)


# ---------------------------------------------------------------- debt, points, rounds
def test_debt_with_reasons_clamps_at_zero_and_announces_the_threshold_but_never_opens_punishment(tmp_path):
    ledger = Ledger.load(tmp_path / "ledger.json")
    core, clock = hosted(ledger=ledger)
    reply(core, 'debt:+2 "missed the count"')
    assert 'debt +2 "missed the count": now 2 of 5' in notes(core)
    reply(core, 'debt:-5 "forgiven"')
    assert "debt can't go below 0: clamped to 0 (asked -5 from 2)" in notes(core) and ledger.debt == 0
    reply(core, "round:punishment")
    assert "punishment refused: debt 0 is under the threshold 5" in notes(core) and core.round is None
    out = reply(core, 'debt:+5 "five misses"')
    assert any(isinstance(a, Post) and "Debt is at 5. That is the threshold Diara set." in a.text for a in out)
    assert core.round is None                                   # the Master opens it, not the bridge
    reply(core, "round:punishment")
    assert core.round == "punishment"
    reply(core, 'device:pulse:15:1 | debt:-3 "paid: a zap"')
    out = reply(core, 'debt:-2 "paid: a scold"')
    assert core.round is None and "punishment over: the debt is paid" in notes(core)
    reloaded = Ledger.load(tmp_path / "ledger.json")            # carries over between sessions, with reasons
    assert reloaded.debt == 0 and "+5 five misses" in " ".join(reloaded.reasons("debt"))


def test_the_points_threshold_opens_a_praise_round_with_a_wish_list_from_the_limits():
    core, clock = hosted()
    core.apply(parse_reply("level:vibe-a=20"))
    reply(core, 'points:+10 "a perfect run"')
    out = advance(core, clock, 0.2)
    assert core.round == "praise" and core.ledger.points == 0      # the round spends the points
    assert core.truth_wish[0] == "more estim-a" and core.truth_wish[-1] == "no wish"
    assert "less vibe-a" in core.truth_wish and "a rest: everything off for a minute" in core.truth_wish
    assert any(isinstance(a, Say) and a.text == "Praise round. Make a wish." for a in out)
    index = core.truth_wish.index("more vibe-a") + 1
    for _ in range(index):
        press(core, clock, "B2")
    out = advance(core, clock, core.cfg.yesno_gap_s + 0.1)
    assert truths(core)[-1] == f'wish (B2): {index} "more vibe-a"' and core.round is None
    assert any(isinstance(a, AskConductor) and "DECIDE wish" in a.line for a in out)


def test_a_praise_round_at_the_masters_call_spends_nothing_and_takes_a_spoken_or_typed_number():
    core, clock = hosted()
    core.ledger.points = 3
    reply(core, "round:praise")
    assert core.round == "praise" and core.ledger.points == 3
    core.handle(Event("chat_user", {"text": "two please"}))
    assert truths(core)[-1].startswith("wish (typed): 2 ")
    reply(core, "round:praise")
    core.handle(Event("heard", {"text": "number one", "confidence": 0.9}))
    assert truths(core)[-1].startswith("wish (spoken): 1 ")
    reply(core, "round:praise")
    advance(core, clock, 2 * core.cfg.truth_window_s + 1)
    assert truths(core)[-1] == "no wish chosen in time" and core.round is None


def test_a_praise_round_waits_for_the_running_game():
    core, clock = hosted()
    reply(core, "game:Count")
    reply(core, "round:praise")
    assert core.round is None and core.praise_pending
    advance(core, clock, 61)
    advance(core, clock, 0.2)
    assert core.round == "praise"


def test_the_ledger_is_in_the_brief_and_the_context_line():
    from pishock_bridge.session.wire import context_line
    ledger = Ledger(debt=3, points=7)
    ledger.entries = [{"when": "2026-12-19 20:00", "kind": "debt", "delta": 3, "total": 3, "reason": "late"}]
    core, clock = hosted(ledger=ledger)
    text = brief(load_template("hosted"), core.cfg, ledger=ledger)
    assert "Debt 3 of 5 (the threshold Diara set), good-boy points 7 of 10" in text
    assert "+3 late (2026-12-19 20:00)" in text
    assert "debt=3/5 points=7/10" in context_line(core, "update", "INFO")
    core.handle(Event("ledger_reset", {}))
    assert core.ledger.debt == 0 and "Diara reset the debt and the points to 0" in notes(core)


# ---------------------------------------------------------------- Diara changes things mid-game
def test_settings_changed_during_the_session_apply_at_once():
    core, clock = hosted()
    reply(core, "level:estim-a=40")
    fresh = SessionConfig.from_settings({
        "outputs": [{"id": DG, "name": "estim-a", "role": "level", "ceiling": 25},
                    {"id": SHOCK, "name": "shock", "role": "pulse", "ceiling": 80, "max_seconds": 4, "gap_s": 0}],
        "debt_threshold": 3})
    out = core.handle(Event("settings", {"cfg": fresh}))
    assert [(a.output, a.level) for a in out if isinstance(a, SetLevel)] == [(DG, 25)]
    assert core.levels[DG] == 25 and core.cfg.debt_threshold == 3
    note = next(n for n in notes(core) if n.startswith("Diara changed the settings"))
    assert "estim-a max 40 % -> 25 %" in note and "shock gap 10 s -> 0 s" in note
    assert pulses(reply(core, "device:pulse:80:4")) and pulses(reply(core, "device:pulse:80:4"))


# ---------------------------------------------------------------- the hub
def test_a_session_pattern_follows_the_waveforms_page_and_ends_with_the_session(hub):
    from test_hub import DG_A, OPOSSUM_ADDR
    hub.session_pattern(DG_A, "Sine")                         # no "Allow external control" needed
    profile = hub.active_profile(OPOSSUM_ADDR, "A")
    assert profile.pattern == "Sine"
    from pishock_bridge.dglab_patterns import ChannelProfile
    saved = ChannelProfile(amplitude=55)
    hub.settings.dglab_patterns.setdefault(OPOSSUM_ADDR, {})["A"] = saved.serialize()
    assert hub.active_profile(OPOSSUM_ADDR, "A").amplitude == 55          # the page's change applies at once
    assert hub.active_profile(OPOSSUM_ADDR, "A").pattern == "Sine"
    hub.clear_patterns("session")
    assert hub.active_profile(OPOSSUM_ADDR, "A").pattern == saved.pattern


def test_a_session_pattern_from_an_audio_file(hub, tmp_path):
    from test_hub import DG_A, OPOSSUM_ADDR
    path = tmp_path / "rain.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"".join(struct.pack("<h", int(8000 * math.sin(i / 5) * (i % 400) / 400))
                               for i in range(8000)))
    hub.session_pattern(DG_A, None, str(path))
    assert hub.active_profile(OPOSSUM_ADDR, "A").pattern == "Audio Clip"
    library = hub.session_pattern_library(str(tmp_path))
    assert library["audio"] == {"rain": str(path)} and ("Steady", "Steady") in library["opossum"]


def test_a_powerbox_zap_holds_the_level_for_its_length_then_lets_go(hub):
    import time as _time
    from test_hub import DG_A, OPOSSUM_ADDR, wait_until
    hub.dg_status[OPOSSUM_ADDR] = "Connected"
    hub.session_pulse(DG_A, 40, 0.3)
    assert hub.ble_manager.managers[OPOSSUM_ADDR].level("A") == 8
    assert wait_until(lambda: hub.ble_manager.managers[OPOSSUM_ADDR].level("A") == 0, timeout=3)
    hub.session_pulse(DG_A, 40, 5)
    hub.release("session-pulse")                              # a stop lets go at once
    assert hub.ble_manager.managers[OPOSSUM_ADDR].level("A") == 0
    _time.sleep(0.05)


# ---------------------------------------------------------------- what the brief carries (the Master's checklist)
def test_the_brief_lists_report_fields_names_and_needs_and_a_change_sends_limits_now():
    core, clock = hosted()
    text = brief(load_template("hosted"), core.cfg)
    assert "Metronome (60 s, grade on_beat): " in text and "Reports: beats, on_beat, off_beat, share, delay_ms." in text
    assert "Reports: longest_gap_s." in text and "Reports: error_s" in text
    assert "pulls: pulls, target (pass: pulls within tolerance of target; needs B3/B4)" in text
    assert "quiet: loud_s (pass: at most target seconds of sound, default 2; needs mic=confirmed)" in text
    assert "Use only these names. A group is the part before the dash (estim = every estim-..." in text
    assert "Levels go from 0 up to the ceiling; an output is either level or pulse." in text
    # a listening game without a confirmed microphone is refused, built-in ones too
    reply(core, "game:Quiet")
    assert core.game is None and "game Quiet refused: microphone not confirmed (it listens)" in notes(core)
    # Diara changes a limit: the next message carries the full current table, once
    fresh = SessionConfig.from_settings({"outputs": [{"id": DG, "name": "estim-a", "role": "level", "ceiling": 20}],
                                         "debt_threshold": 4})
    core.handle(Event("settings", {"cfg": fresh}))
    first = core.ask("update", "INFO update")[0].line
    assert "Limits now (Diara changed them; these replace the brief's):" in first
    assert "estim-a: level, ceiling 20 %" in first and "Debt threshold 4" in first
    assert "Limits now" not in core.ask("update", "INFO update")[0].line
