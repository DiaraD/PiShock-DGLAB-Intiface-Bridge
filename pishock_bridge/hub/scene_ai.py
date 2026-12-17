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
import urllib.error
import urllib.request

from .ids import OutputId
from .scenes import SceneError, validate_scene

STEP_REFERENCE = """\
A scene is JSON: {"name": "...", "loop": false, "steps": [ ... ]}.
Levels and intensities are percent (0-100). Times are seconds. Any step may
have a "label"; a step with only {"label": "x"} is a jump target.

Steps ("do"):
- set      {"output", "level"}                      hold a level until changed
- ramp     {"output", "to", "seconds", "from"?}     smooth change
- pulse    {"output", "intensity", "seconds"}       PiShock: one command (max 15 s); DG-LAB: level for that long
- pattern  {"output", "pattern"}                    DG-LAB waveform name; null = the saved one
- release  {"output"} or {"output": "all"}          drop this scene's level
- wait     {"seconds"} or {"min", "max"}            fixed or random wait
- wait_for {"event", "timeout"?, "else"?, "sensor"?, "name"?, "above"?, "below"?}
    Pawprint events: press, release, single, double, long, motion, still, tilt, upright
    Civet events: squeeze, relax, level (above/below: % of the calibrated clench)
    signal (with "name"): sent by another program
    On timeout it jumps to the "else" label, or continues.
- follow   {"sensor", "output", "value"?, "seconds", "in_min", "in_max", "out_min", "out_max"}
    maps a live sensor value onto an output; Civet: "value": "level" (0-100);
    Pawprint: acceleration 0-255 (default) or "value": "tilt" (0-100)
- goto     {"to", "times"?}                         jump to a label (repeat "times" then fall through)
- random   {"options": ["label", ...]} or [{"label", "weight"}]
- light    {"color", "blink"?, "speed"?, "sensor"?}  Pawprint light: off yellow red purple blue cyan green white
- calibrate / zero {"sensor"}                       Civet only
- emit     {"name"} · log {"text"} · stop
"""

RULES = """\
Rules:
- Use only the output and sensor IDs listed below, exactly as written.
- Use only outputs marked "allowed"; others will be refused when the scene starts.
- Keep shock pulses short and low unless the request says otherwise; never exceed what is asked.
- Every "goto"/"else"/"random" target must be a label that exists.
- Answer with JSON only, no explanations. For several scenes answer {"scenes": [ ... ]},
  each with its own descriptive "name".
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
    """Scenes from a model's reply: a JSON object, a list, {"scenes": [...]}, with or without ``` fences."""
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
    try:
        checked = validate_scene(scene)
    except SceneError as exc:
        return [str(exc)]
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


def openwebui_complete(url: str, key: str, model: str, messages: list[dict], timeout: float = 180) -> str:
    """One non-streamed completion from Open WebUI (OpenAI-style /api/chat/completions)."""
    body = json.dumps({'model': model, 'messages': messages, 'stream': False}).encode('utf-8')
    request = urllib.request.Request(url.rstrip('/') + '/api/chat/completions', data=body, method='POST',
                                     headers={'Authorization': f'Bearer {key}', 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read() or b'{}')
    except urllib.error.HTTPError as exc:
        raise SceneAIError(f'Open WebUI answered HTTP {exc.code}: {exc.read()[:200].decode("utf-8", "replace")}') \
            from None
    except urllib.error.URLError as exc:
        raise SceneAIError(f'Could not reach Open WebUI at {url}: {exc.reason}') from None
    except (TimeoutError, OSError, ValueError) as exc:
        raise SceneAIError(f'Open WebUI did not answer properly: {exc}') from None
    try:
        return data['choices'][0]['message']['content']
    except (KeyError, IndexError, TypeError):
        raise SceneAIError('Unexpected answer from Open WebUI (no choices[0].message.content)') from None


def write_scenes(hub, description: str, complete, attempts: int = 3, progress=lambda text: None) -> list[dict]:
    """Ask the model, check, send problems back; returns scenes that pass every check.

    ``complete(messages) -> str`` performs one model call (Open WebUI in the app, a fake in tests).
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

    lines = []
    for i, step in enumerate(scene.get('steps', []), start=1):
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
