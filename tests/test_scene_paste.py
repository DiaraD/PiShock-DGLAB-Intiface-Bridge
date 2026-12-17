"""Scenes as people and AIs paste them (report of 2026-12-18): other step shapes, fences, prose, curly quotes,
several scenes, JSON errors that show their line, every problem at once, and a spec whose examples pass."""
import json
import re

import pytest

from pishock_bridge.hub.scene_ai import STEP_REFERENCE, extract
from pishock_bridge.hub.scenes import (SceneError, clean_scene, load_scene_file, normalize_step, parse_scene_text,
                                       parse_scenes_text, save_scene_file, scene_problems, validate_scene)

OUT = 'dglab:AA:BB:CC:DD:EE:01:A'
SENSOR = 'civet:AA:BB:CC:DD:EE:03'
GOOD = {"name": "Warm-up", "steps": [{"do": "set", "output": OUT, "level": 30}, {"do": "wait", "seconds": 5},
                                     {"do": "stop"}]}


def test_the_shapes_models_write_become_the_standard_one():
    assert normalize_step({"set": {"output": OUT, "level": 30}}) == {"do": "set", "output": OUT, "level": 30}
    assert normalize_step({"label": "a", "wait": {"seconds": 2}}) == {"do": "wait", "label": "a", "seconds": 2}
    assert normalize_step({"do": {"type": "ramp", "output": OUT, "to": 5, "seconds": 3}}) == \
        {"do": "ramp", "output": OUT, "to": 5, "seconds": 3}
    assert normalize_step({"type": "log", "text": "x"}) == {"do": "log", "text": "x"}
    assert normalize_step({"log": "round 2"}) == {"do": "log", "text": "round 2"}
    assert normalize_step({"goto": "loop"}) == {"do": "goto", "to": "loop"}
    assert normalize_step({"wait": 5}) == {"do": "wait", "seconds": 5}
    assert normalize_step({"stop": True}) == {"do": "stop"}
    assert normalize_step({"label": "loop"}) == {"label": "loop"}                 # a jump target stays one
    odd = {"set": {"output": OUT}, "ramp": {}}                                     # two actions: left alone
    assert normalize_step(odd) is odd


def test_the_player_gets_the_standard_shape():
    keyed = {"name": "Keyed", "steps": [{"set": {"output": OUT, "level": 30}}, {"label": "end"},
                                        {"log": "done"}, {"stop": True}]}
    checked = validate_scene(keyed)
    assert checked["steps"][0] == {"do": "set", "output": OUT, "level": 30} and checked["reshaped"] == 3
    assert [s.get("do") for s in checked["steps"]] == ["set", None, "log", "stop"]


def test_no_do_says_which_shape_it_wants_and_every_problem_is_listed():
    with pytest.raises(SceneError) as caught:
        validate_scene({"steps": [{"set": {"output": OUT, "level": 30}, "note2": 1}]})
    assert 'has no "do" (it has "set", "note2")' in str(caught.value)
    assert '{"do": "set", "output": "<output id>", "level": 30}' in str(caught.value)
    _checked, errors = scene_problems({"steps": [
        {"do": "set", "output": OUT, "level": 300}, {"do": "light", "color": "pink"},
        {"do": "goto", "to": "nowhere"}, {"do": "dance"}]})
    assert len(errors) == 4
    assert '"level" must be 0–100' in errors[0] and '"color" must be one of off, yellow' in errors[1]
    assert 'unknown label "nowhere"' in errors[2] and "unknown \"do\": 'dance' (steps:" in errors[3]
    with pytest.raises(SceneError, match="^4 problems:\n- Step 1"):
        validate_scene({"steps": [{"do": "set", "output": OUT, "level": 300}, {"do": "light", "color": "pink"},
                                  {"do": "goto", "to": "nowhere"}, {"do": "dance"}]})


def test_light_colours_and_speed_are_checked():
    ok = {"steps": [{"do": "light", "color": "red", "blink": "yellow", "speed": "fast"}]}
    validate_scene(ok)
    for bad in ({"color": "red", "blink": "pink"}, {"color": "red", "speed": "quick"}, {}):
        with pytest.raises(SceneError):
            validate_scene({"steps": [{"do": "light", **bad}]})
    from pishock_bridge.dglab_pawprint import COLORS
    from pishock_bridge.hub.scenes import LIGHT_COLORS
    assert tuple(COLORS) == LIGHT_COLORS


def test_fences_words_around_and_curly_quotes():
    pasted = 'Here is your scene:\n\n```json\n' + json.dumps(GOOD, indent=2) + '\n```\n\nEnjoy! {not json}'
    scenes, notes = parse_scenes_text(pasted)
    assert scenes == [GOOD] and "text before the JSON was ignored" in notes
    curly = json.dumps(GOOD).replace('"', '“', 1).replace('"', '”', 1)
    scenes, notes = parse_scenes_text(curly)
    assert scenes == [GOOD] and any("curly quotes" in n for n in notes)
    assert parse_scene_text("```json\n" + json.dumps(GOOD) + "\n```")["name"] == "Warm-up"


def test_several_scenes_in_every_form():
    two = [dict(GOOD, name="A"), dict(GOOD, name="B")]
    assert [s["name"] for s in parse_scenes_text(json.dumps({"scenes": two}))[0]] == ["A", "B"]
    assert [s["name"] for s in parse_scenes_text(json.dumps(two))[0]] == ["A", "B"]
    blocks = "First:\n```json\n" + json.dumps(two[0]) + "\n```\nSecond:\n```json\n" + json.dumps(two[1]) + "\n```"
    assert [s["name"] for s in parse_scenes_text(blocks)[0]] == ["A", "B"]
    with pytest.raises(SceneError, match="holds 2 scenes"):
        parse_scene_text(json.dumps({"scenes": two}))
    assert [s["name"] for s in extract(blocks)] == ["A", "B"]                   # Write it reads the same way


def test_a_json_error_shows_its_line_and_where():
    text = '{\n  "name": "x",\n  "steps": [\n    {"do": "wait" "seconds": 5}\n  ]\n}'
    with pytest.raises(SceneError) as caught:
        parse_scenes_text(text)
    message = str(caught.value)
    assert message.startswith("JSON error on line 4, column 19: Expecting ',' delimiter")
    assert '→    4 |     {"do": "wait" "seconds": 5}' in message and "    3 |   \"steps\": [" in message
    marker = message.split("\n")[3]
    assert marker.index("^") == 9 + 18                                         # under column 19
    with pytest.raises(SceneError, match="No JSON found"):
        parse_scenes_text("I could not write that scene.")


def test_saving_pasted_text_writes_clean_standard_json(tmp_path, monkeypatch):
    monkeypatch.setattr('pishock_bridge.hub.scenes.config_directory', lambda: tmp_path)
    keyed = {"name": "Keyed", "steps": [{"set": {"output": OUT, "level": 30}}, {"stop": True}]}
    path = save_scene_file("keyed", "Sure!\n```json\n" + json.dumps(keyed) + "\n```")
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["steps"] == [{"do": "set", "output": OUT, "level": 30}, {"do": "stop"}]
    assert load_scene_file("keyed")["name"] == "Keyed"
    tidy = json.dumps(GOOD, indent=4)
    assert save_scene_file("tidy", tidy).read_text(encoding="utf-8") == tidy + "\n"   # clean text kept as typed
    assert clean_scene(keyed)["steps"][0]["do"] == "set"


def test_every_example_in_the_spec_passes_the_real_checker():
    """The spec and the player must not drift apart again: each one-line example, and the whole scene."""
    text = STEP_REFERENCE.replace('"OUT"', f'"{OUT}"').replace('"SENSOR"', f'"{SENSOR}"')
    decoder = json.JSONDecoder()
    found, position = [], 0
    while (start := text.find("{", position)) >= 0:
        try:
            value, position = decoder.raw_decode(text, start)
            found.append(value)
        except ValueError:
            position = start + 1
    steps = [v for v in found if isinstance(v, dict) and "do" in v]
    scenes = [v for v in found if isinstance(v, dict) and "steps" in v]
    kinds = {s["do"] for s in steps}
    from pishock_bridge.hub.scenes import STEP_TYPES
    assert kinds >= STEP_TYPES, f"no example for {STEP_TYPES - kinds}"
    labels = [{"label": name} for name in ("too_slow", "loop", "a", "b")]
    for step in steps:
        validate_scene({"steps": [step] + labels})
    assert scenes and all(validate_scene(scene) for scene in scenes)
    wrong = re.search(r"wrong: (\{.*\})", STEP_REFERENCE).group(1).replace('"OUT"', f'"{OUT}"')
    assert validate_scene({"steps": [json.loads(wrong)]})["steps"][0]["do"] == "set"   # even that is read
