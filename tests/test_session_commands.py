"""The Master's reply grammar, with the spec's own examples."""
from pishock_bridge.session.commands import parse_reply


def test_spec_examples():
    a = parse_reply('> tone:scold | device:pulse | tts "There\'s the pull. That\'s the one."')
    assert (a.tone, a.device, a.force_tts) == ("scold", "pulse", True)
    assert a.text == "There's the pull. That's the one."
    b = parse_reply('> tone:praise | device:none | speak "Good."')
    assert (b.tone, b.device, b.text, b.force_tts) == ("praise", "none", "Good.", False)
    c = parse_reply("> next:DoublesOnly | level:hold | hint:number")
    assert (c.next_game, c.level, c.hint) == ("DoublesOnly", "hold", "number")
    d = parse_reply('> tone:flat | device:cut | stop:confirm "Are you with me?"')
    assert (d.tone, d.device, d.stop, d.text) == ("flat", "cut", "confirm", "Are you with me?")


def test_variants_and_unknowns():
    cmd = parse_reply("device:pulse:40% | level:+10 | whatever:thing | tone:angry")
    assert cmd.pulse_intensity == 40 and cmd.level == "+10"
    assert "whatever:thing" in cmd.unknown and "tone:angry" in cmd.unknown and cmd.tone is None
    multi = parse_reply('Some preamble the model wrote.\n> tone:cold\n> say "Again."')
    assert multi.tone == "cold" and multi.text == "Again."
    plain = parse_reply("Just talking, no commands.")
    assert plain.text and "no grammar" in plain.unknown
    assert parse_reply(None).empty and parse_reply("").empty
    curly = parse_reply("tone:tease | speak “Closer.”")
    assert curly.text == "Closer."


def test_session_grammar_additions():
    cmd = parse_reply('tone:scold | device:pulse:40 | level:estim=30, vibe=+10 | speak "There."')
    assert cmd.levels == {"estim": "30", "vibe": "+10"} and cmd.pulse_intensity == 40 and cmd.text == "There."
    cmd = parse_reply("game:Count | metronome:90 | countdown:5 | voice:warm")
    assert (cmd.game, cmd.metronome, cmd.countdown, cmd.voice) == ("Count", "90", 5, "warm")
    assert parse_reply("metronome:off").metronome == "off" and parse_reply("metronome:stop").metronome == "off"
    cmd = parse_reply('prepare:scold "There\'s the pull."\nprepare:praise "Good."\ntone:neutral')
    assert cmd.prepare == [("scold", "There's the pull."), ("praise", "Good.")] and cmd.text is None
    for bad in ("level:estim=lots", "metronome:900", "countdown:30", "prepare:angry \"x\"", "level:=5"):
        assert parse_reply(bad).unknown, bad
