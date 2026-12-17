"""Let an AI write scenes: from a plain description to checked scene files.

Two ways in:
* **Describe it** (Scenes page): the bridge sends the description to a model
  on your Open WebUI server, checks the reply, sends any problems back for a
  corrected version (up to three tries) and opens the result in the editor.
* **Copy instructions for any AI**: the same brief (scene format, your output
  and sensor IDs, the rules) as text for Claude, ChatGPT or any other chat;
  paste the JSON it returns into the editor.

The brief is built from the bridge's live device list, so the AI uses real
IDs. A model may return one scene, a list of scenes, or {"scenes": [...]},
which makes repetitive work ("five warm-ups, each a bit different") one request.
"""
from __future__ import annotations

import json
import re

from .ids import OutputId
from .scenes import SceneError, parse_scenes_text, scene_problems

STEP_REFERENCE = """\
A scene is one JSON object:
{"name": "Warm-up", "loop": false, "steps": [ step, step, ... ]}

EVERY STEP IS ONE FLAT OBJECT WITH "do" NAMING THE ACTION, and its settings beside it:
  right: {"do": "set", "output": "OUT", "level": 30}
  wrong: {"set": {"output": "OUT", "level": 30}}
Levels and intensities are percent (0-100); times are seconds. Any step may also have
"label": "name". A step with ONLY a label, {"label": "loop"}, is a jump target and needs no "do".
OUT stands for an output ID and SENSOR for a sensor ID from the lists below.

One example of every step:
{"do": "set", "output": "OUT", "level": 30}                  hold a level until changed
{"do": "ramp", "output": "OUT", "to": 60, "seconds": 20}     smooth change ("from": 10 optional)
{"do": "pulse", "output": "OUT", "intensity": 40, "seconds": 1}
    PiShock: one command (max 15 s); DG-LAB: that level for that long. The key is "intensity".
{"do": "pattern", "output": "OUT", "pattern": "dg:TIDE"}     DG-LAB waveform; "pattern": null
    (or leaving "pattern" out) = the waveform saved for that output
{"do": "release", "output": "OUT"}                           drop this scene's level ("output": "all" = every one)
{"do": "wait", "seconds": 10}                                or {"do": "wait", "min": 5, "max": 15} (random)
{"do": "wait_for", "event": "press", "timeout": 20, "else": "too_slow"}
    Pawprint events: press, release, single, double, long, motion, still, tilt, upright
    Civet events: squeeze, relax, and level with "above" or "below" (% of the calibrated clench):
      {"do": "wait_for", "event": "level", "above": 60, "sensor": "SENSOR", "timeout": 30}
    "signal" with "name": sent by another program. "sensor" is optional (default: any).
    On timeout it jumps to the "else" label; without "else" it just continues.
{"do": "follow", "sensor": "SENSOR", "output": "OUT", "value": "level", "seconds": 60,
 "in_min": 0, "in_max": 100, "out_min": 0, "out_max": 50}
    maps a live sensor value onto an output for that long. Civet: "value": "level" (0-100).
    Pawprint: "value": "tilt" (0-100), or leave "value" out for acceleration (0-255).
{"do": "goto", "to": "loop", "times": 3}                     jump to a label; with "times", repeat that
    often, then fall through
{"do": "random", "options": ["a", "b"]}                      or "options": [{"label": "a", "weight": 3}, ...]
{"do": "light", "color": "red", "blink": "yellow", "speed": "fast"}
    Pawprint light. Colours (checked): off yellow red purple blue cyan green white.
    "blink" and "speed" (slow, fast) are optional; "sensor" too (default: every Pawprint).
{"do": "calibrate", "sensor": "SENSOR"} and {"do": "zero", "sensor": "SENSOR"}   Civet only
{"do": "emit", "name": "done"}   {"do": "log", "text": "round 2"}   {"do": "stop"}

A complete scene:
{"name": "Paw game", "steps": [
  {"do": "light", "color": "green"},
  {"label": "round"},
  {"do": "wait", "min": 3, "max": 8},
  {"do": "light", "color": "red"},
  {"do": "wait_for", "event": "press", "timeout": 3, "else": "slow"},
  {"do": "light", "color": "green"},
  {"do": "goto", "to": "round", "times": 9},
  {"do": "stop"},
  {"label": "slow"},
  {"do": "pulse", "output": "OUT", "intensity": 20, "seconds": 1},
  {"do": "goto", "to": "round", "times": 9}
]}
"""

RULES = """\
Rules:
- Use only the output and sensor IDs listed below, exactly as written.
- Use only outputs marked "allowed"; others will be refused when the scene starts.
- Keep shock pulses short and low unless the request says otherwise; never exceed what is asked.
- Every "goto"/"else"/"random" target must be a label that exists.
- Answer with the JSON only, no explanations: one scene as the object itself; several scenes as
  {"scenes": [ scene, scene, ... ]}, each with its own descriptive "name". A ```json fence around it
  is fine. The bridge's editor and "Write it" both accept these forms.
"""


class SceneAIError(RuntimeError):
    pass


def device_lines(hub) -> list[str]:
    lines = ['Outputs:']
    outputs = hub.describe_outputs()
    for o in outputs:
        lines.append(f'- {o["id"]}  ({o["name"]}, {o["kind"]}, {"allowed" if o["allowed"] else "NOT allowed"})')
    if not outputs:
        lines.append('- (none)')
    lines.append('Sensors:')
    sensors = hub.describe_sensors()
    for s in sensors:
        lines.append(f'- {s["id"]}  ({s["name"]}, {s["kind"]})')
    if not sensors:
        lines.append('- (none)')
    return lines


def instructions(hub) -> str:
    """The full brief: format, rules and this bridge's devices."""
    try:
        from ..dglab_patterns import BASIC_PATTERNS
        patterns = ', '.join(list(BASIC_PATTERNS)[:12]) + ', and official ones such as "dg:TIDE"'
    except Exception:
        patterns = '"Steady", "Pulse", "dg:TIDE"'
    return '\n'.join(['You write scenes for a device bridge (DG-LAB e-stim/vibration, PiShock, sensors).', '',
                      STEP_REFERENCE, f'Waveform names for "pattern": {patterns}.', '', RULES,
                      *device_lines(hub)])


def extract(text: str) -> list[dict]:
    """Scenes from a model's reply: a JSON object, a list, {"scenes": [...]}, with or without ``` fences
    and words around them (the same reader as the editor's)."""
    if isinstance(text, str) and text.strip():
        try:
            scenes, _notes = parse_scenes_text(text)
            return scenes
        except SceneError as exc:
            if 'JSON error' in str(exc):
                raise SceneAIError(f'The reply is not valid JSON: {exc}') from None
    if not isinstance(text, str) or not text.strip():
        raise SceneAIError('The reply was empty')
    candidates = re.findall(r'```(?:json)?\s*(.*?)```', text, flags=re.S) or [text]
    for chunk in candidates:
        chunk = chunk.strip()
        start = min((i for i in (chunk.find('{'), chunk.find('[')) if i >= 0), default=-1)
        if start < 0:
            continue
        try:
            data, _end = json.JSONDecoder().raw_decode(chunk[start:])
        except ValueError:
            continue
        if isinstance(data, dict) and isinstance(data.get('scenes'), list):
            data = data['scenes']
        scenes = data if isinstance(data, list) else [data]
        if scenes and all(isinstance(s, dict) for s in scenes):
            return scenes
    raise SceneAIError('The reply did not contain scene JSON')


def problems(hub, scene: dict) -> list[str]:
    """Everything that would stop this scene from being saved or started."""
    checked, errors = scene_problems(scene)
    if errors:
        return errors
    out = []
    known = {o['id']: o for o in hub.describe_outputs()}
    for output in sorted(checked['outputs'], key=lambda o: o.public):
        if output.public not in known:
            out.append(f'{output.public} is not one of the listed outputs')
        elif not known[output.public]['allowed']:
            out.append(f'{output.public} is not allowed (use only outputs marked allowed)')
    sensors = {s['id'].split(':', 1)[1] for s in hub.describe_sensors()}
    for address in sorted(checked['sensors']):
        if address not in sensors:
            out.append(f'sensor {address} is not one of the listed sensors')
    return out


DEFAULT_MAX_TOKENS = 4096      # the whole answer, thinking included; a few scenes fit easily
DEFAULT_TIME_LIMIT_S = 120     # for the whole "Write it", fixes included


def openwebui_complete(url: str, key: str, model: str, messages: list[dict], timeout: float = DEFAULT_TIME_LIMIT_S,
                       max_tokens: int = DEFAULT_MAX_TOKENS, cancel=None, on_progress=None) -> str:
    """One answer from Open WebUI, streamed and limited (see model_call): the model stops at
    ``max_tokens``; at ``timeout`` or ``cancel`` the bridge hangs up and Open WebUI stops it."""
    from ..model_call import ModelCallError, ModelStopped, stream_chat
    try:
        result = stream_chat(url, key, model, messages, max_tokens=max_tokens, time_limit_s=timeout,
                             cancel=cancel, on_progress=on_progress)
    except ModelStopped as exc:
        raise SceneAIError(f'The model was stopped: {exc}. Nothing keeps running on your server.') from None
    except ModelCallError as exc:
        raise SceneAIError(str(exc)) from None
    if result.finish_reason == 'length':
        raise SceneAIError(f'The model used up its limit of {max_tokens} tokens before finishing'
                           + (' (most of it thinking)' if result.thinking else '')
                           + '. Ask for fewer or shorter scenes, raise "at most … tokens", or use a model '
                             'without thinking.')
    return result.text


def write_scenes(hub, description: str, complete, attempts: int = 3, progress=lambda text: None) -> list[dict]:
    """Ask the model, check, send problems back; returns scenes that pass every check.

    ``complete(messages) -> str`` performs one model call (Open WebUI in the app, a fake in tests). A call
    that fails (time limit, Stop, token limit, server error) ends it at once: only answers that arrived
    but had problems are sent back for a fix.
    """
    description = (description or '').strip()
    if not description:
        raise SceneAIError('Describe the scene first')
    messages = [{'role': 'system', 'content': instructions(hub)}, {'role': 'user', 'content': description}]
    last = ''
    for attempt in range(1, attempts + 1):
        progress(f'Asking the model (try {attempt} of {attempts})…')
        reply = complete(messages)
        try:
            scenes = extract(reply)
            issues = [f'Scene {i + 1} ("{s.get("name", "?")}"): {p}' for i, s in enumerate(scenes)
                      for p in problems(hub, s)]
        except SceneAIError as exc:
            issues = [str(exc)]
        if not issues:
            return scenes
        last = '; '.join(issues[:6])
        progress(f'The model\'s answer had problems ({last}); asking for a fix…')
        messages += [{'role': 'assistant', 'content': reply if isinstance(reply, str) else ''},
                     {'role': 'user', 'content': 'These problems must be fixed:\n- ' + '\n- '.join(issues[:12])
                      + '\nAnswer with the corrected JSON only.'}]
    raise SceneAIError(f'No valid scene after {attempts} tries. Last problems: {last}')


# ---------------------------------------------------------------- plain-language step list
def describe_steps(scene: dict, names: dict[str, str] | None = None) -> list[str]:
    """One readable line per step, e.g. '3. Coyote / channel A → 30 % over 10 s'."""
    names = names or {}

    def out(text):
        try:
            public = OutputId.parse(text).public
        except ValueError:
            return str(text)
        return names.get(public, public)

    from .scenes import normalize_step
    lines = []
    for i, step in enumerate((normalize_step(st) for st in scene.get('steps', [])), start=1):
        kind = step.get('do')
        label = f' [{step["label"]}]' if step.get('label') else ''
        if kind is None:
            text = f'— label “{step.get("label", "")}” —'
        elif kind == 'set':
            text = f'{out(step.get("output"))} → {step.get("level")} %'
        elif kind == 'ramp':
            start = f'from {step["from"]} % ' if 'from' in step else ''
            text = f'{out(step.get("output"))} {start}→ {step.get("to")} % over {step.get("seconds")} s'
        elif kind == 'pulse':
            text = f'Pulse {out(step.get("output"))} {step.get("intensity", step.get("level"))} % for {step.get("seconds")} s'
        elif kind == 'pattern':
            text = f'{out(step.get("output"))} waveform: {step.get("pattern") or "saved one"}'
        elif kind == 'release':
            text = 'Release everything' if step.get('output', 'all') == 'all' else f'Release {out(step["output"])}'
        elif kind == 'wait':
            text = (f'Wait {step["min"]}–{step["max"]} s (random)' if 'min' in step
                    else f'Wait {step.get("seconds")} s')
        elif kind == 'wait_for':
            what = step.get('event')
            if what == 'signal':
                what = f'signal “{step.get("name")}”'
            if 'above' in step:
                what += f' above {step["above"]}'
            if 'below' in step:
                what += f' below {step["below"]}'
            text = f'Wait for {what}' + (f' (max {step["timeout"]} s' + (f', else → {step["else"]})'
                                                                         if 'else' in step else ')')
                                         if 'timeout' in step else '')
        elif kind == 'follow':
            text = (f'{out(step.get("output"))} follows {step.get("sensor")} {step.get("value", "")} for '
                    f'{step.get("seconds")} s ({step.get("out_min", 0)}–{step.get("out_max", 100)} %)')
        elif kind == 'goto':
            text = f'Go to “{step.get("to")}”' + (f' ({step["times"]}×)' if 'times' in step else '')
        elif kind == 'random':
            options = [o.get('label') if isinstance(o, dict) else o for o in step.get('options', [])]
            text = 'Randomly go to ' + ' / '.join(f'“{o}”' for o in options)
        elif kind == 'light':
            text = f'Light {step.get("color")}' + (f'/{step["blink"]} blinking' if step.get('blink') else '')
        elif kind == 'emit':
            text = f'Announce “{step.get("name")}”'
        elif kind == 'log':
            text = f'Log: {step.get("text", "")}'
        elif kind in ('calibrate', 'zero'):
            text = f'{kind.title()} {step.get("sensor")}'
        elif kind == 'stop':
            text = 'Stop'
        else:
            text = str(kind)
        lines.append(f'{i}.{label} {text}')
    return lines
