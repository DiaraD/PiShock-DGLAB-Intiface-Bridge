"""Scene player: run a written sequence of output steps and sensor waits.

A scene is JSON (a file in the "scenes" folder, or sent over the API)::

    {"name": "Warm-up", "steps": [
        {"do": "pattern", "output": "dglab:AA:BB:CC:DD:EE:01:A", "pattern": "dg:TIDE"},
        {"do": "set", "output": "dglab:AA:BB:CC:DD:EE:01:A", "level": 30},
        {"do": "wait", "seconds": 10},
        {"label": "loop"},
        {"do": "wait_for", "event": "press", "timeout": 20, "else": "punish"},
        {"do": "ramp", "output": "dglab:AA:BB:CC:DD:EE:01:A", "to": 60, "seconds": 5},
        {"do": "goto", "to": "loop", "times": 3},
        {"do": "stop"},
        {"label": "punish"},
        {"do": "pulse", "output": "pishock:123:456:vibration", "intensity": 40, "seconds": 1}
    ]}

Steps (``do``): set, ramp, pulse, pattern, release, wait, wait_for, goto,
random, light, emit, log, stop. Any step may carry a ``label``; a step with
only a label is a jump target. Levels and intensities are percent (0–100).

What people (and AIs) paste is accepted generously and checked strictly:
``parse_scenes_text`` skips ``` fences and text around the JSON, treats curly
quotes as straight ones, and takes one scene, a list, or {"scenes": [...]}.
Steps written as {"set": {"output": ..., "level": 30}} or
{"do": {"type": "set", ...}} are rewritten as {"do": "set", ...}. Every
problem is reported at once, a JSON error with the text of its line.

The player is one control source ("scene"): its levels mix with Intiface /
API / OSC (highest wins) and are released when the scene ends or is stopped.
It uses only outputs with "Allow external control" on, checked before start.
"""
from __future__ import annotations

import asyncio
import json
import random
import re
import time
from pathlib import Path

from ..models import config_directory, MAX_DURATION_MS
from .ids import OutputId, parse_sensor

SOURCE = 'scene'
STEP_TYPES = {'set', 'ramp', 'pulse', 'pattern', 'release', 'wait', 'wait_for', 'goto', 'random',
              'light', 'emit', 'log', 'stop', 'follow', 'zero', 'calibrate'}
EVENTS = {'press', 'release', 'motion', 'still', 'signal',           # Pawprint button/motion, signals
          'single', 'double', 'long', 'tilt', 'upright',              # Pawprint gestures, tilt
          'squeeze', 'relax', 'pressure', 'level'}                    # Civet
EVENT_TOPICS = {'press': 'pawprint.button', 'release': 'pawprint.button', 'motion': 'pawprint.motion',
                'still': 'pawprint.motion', 'single': 'pawprint.gesture', 'double': 'pawprint.gesture',
                'long': 'pawprint.gesture', 'tilt': 'pawprint.tilt', 'upright': 'pawprint.tilt', 'squeeze': 'civet.squeeze', 'relax': 'civet.relax',
                'pressure': 'civet.pressure', 'level': 'civet.pressure'}
LIGHT_COLORS = ('off', 'yellow', 'red', 'purple', 'blue', 'cyan', 'green', 'white')   # = dglab_pawprint.COLORS
LIGHT_SPEEDS = ('slow', 'fast')
SHORT_FORMS = {'log': 'text', 'goto': 'to', 'emit': 'name', 'release': 'output', 'wait': 'seconds',
               'pattern': 'pattern'}        # {"log": "hi"} = {"do": "log", "text": "hi"}
STEP_SHAPE = '{"do": "set", "output": "<output id>", "level": 30}'
MAX_STEPS = 2000
MAX_SCENE_BYTES = 512_000
NAME_RE = re.compile(r'^[\w\- .()]{1,80}$')


def scenes_directory() -> Path:
    return config_directory() / 'scenes'


class SceneError(ValueError):
    pass


def _number(step, key, low, high, default=None, index=0):
    value = step.get(key, default)
    if value is None:
        raise SceneError(f'Step {index + 1}: "{key}" is required')
    try:
        value = float(value)
    except (TypeError, ValueError):
        raise SceneError(f'Step {index + 1}: "{key}" must be a number') from None
    if not low <= value <= high:
        raise SceneError(f'Step {index + 1}: "{key}" must be {low:g}–{high:g}')
    return value


def normalize_step(step):
    """The standard shape {"do": "set", ...} from the other shapes models write:
    {"set": {...}}, {"do": {"type": "set", ...}}, {"type": "set", ...}, {"log": "text"}, {"stop": true}.
    Anything else is returned unchanged (and checked as it is)."""
    if not isinstance(step, dict):
        return step
    extra = {k: step[k] for k in ('label', 'note') if k in step}
    kind = step.get('do')
    if isinstance(kind, dict):                               # {"do": {"type": "set", ...}}
        inner = dict(kind)
        name = inner.pop('type', None) or inner.pop('do', None) or inner.pop('action', None)
        if name in STEP_TYPES:
            return {'do': name, **{k: v for k, v in step.items() if k != 'do'}, **inner}
        return step
    if kind is not None:
        return step
    for alias in ('type', 'action'):                          # {"type": "set", ...}
        if step.get(alias) in STEP_TYPES:
            return {'do': step[alias], **{k: v for k, v in step.items() if k != alias}}
    keyed = [k for k in step if k in STEP_TYPES]
    others = set(step) - set(keyed) - {'label', 'note'}
    if len(keyed) != 1 or others:
        return step
    name = keyed[0]
    value = step[name]
    if isinstance(value, dict):                               # {"set": {"output": ..., "level": 30}}
        return {'do': name, **extra, **value}
    if value in (True, None, {}) or (isinstance(value, list) and not value):
        return {'do': name, **extra}                          # {"stop": true}
    if name in SHORT_FORMS and isinstance(value, (str, int, float)):
        return {'do': name, **extra, SHORT_FORMS[name]: value}  # {"log": "hi"}, {"wait": 5}
    return step


def scene_problems(scene) -> tuple[dict, list[str]]:
    """(normalised result, every problem found). The result is valid only when the list is empty."""
    if not isinstance(scene, dict):
        return {}, ['A scene must be a JSON object, {"name": "...", "steps": [ ... ]}']
    if 'steps' not in scene and isinstance(scene.get('scenes'), list):
        return {}, [f'This holds {len(scene["scenes"])} scenes ({{"scenes": [...]}}); open them one by one']
    name = str(scene.get('name', 'Untitled'))[:80]
    steps = scene.get('steps')
    if not isinstance(steps, list) or not steps:
        keys = ', '.join(sorted(map(str, scene))) or 'nothing'
        return {}, [f'A scene needs a non-empty "steps" list (this has: {keys})']
    if len(steps) > MAX_STEPS:
        return {}, [f'At most {MAX_STEPS} steps']
    steps = [normalize_step(step) for step in steps]
    errors: list[str] = []
    labels = {}
    for index, step in enumerate(steps):
        if not isinstance(step, dict):
            errors.append(f'Step {index + 1} must be an object like {STEP_SHAPE}')
            continue
        if 'label' in step:
            label = str(step['label'])
            if label in labels:
                errors.append(f'Label "{label}" is used twice')
            labels[label] = index
    outputs, sensors = set(), set()
    for index, step in enumerate(steps):
        if not isinstance(step, dict):
            continue
        try:
            _check_step(index, step, labels, outputs, sensors)
        except SceneError as exc:
            errors.append(str(exc))
    result = {'name': name, 'steps': steps, 'labels': labels, 'outputs': outputs, 'sensors': sensors,
              'loop': bool(scene.get('loop', False)),
              'reshaped': sum(1 for a, b in zip(scene['steps'], steps) if a is not b)}
    return result, errors


def validate_scene(scene) -> dict:
    """Check structure and values; returns a normalised copy (steps in the standard shape).
    Raises SceneError naming every problem."""
    result, errors = scene_problems(scene)
    if len(errors) == 1:
        raise SceneError(errors[0])
    if errors:
        shown = errors[:15] + ([f'… and {len(errors) - 15} more'] if len(errors) > 15 else [])
        raise SceneError(f'{len(errors)} problems:\n' + '\n'.join(f'- {e}' for e in shown))
    return result


def _check_step(index, step, labels, outputs, sensors) -> None:
    """One step's checks (raises SceneError)."""
    kind = step.get('do')
    if kind is None:
        if set(step) - {'label', 'note'}:
            keys = ', '.join(f'"{k}"' for k in step)
            raise SceneError(f'Step {index + 1} has no "do" (it has {keys}). Write each step as '
                             f'{STEP_SHAPE}; a step with only a "label" is a jump target')
        return
    if kind not in STEP_TYPES:
        raise SceneError(f'Step {index + 1}: unknown "do": {kind!r} (steps: {", ".join(sorted(STEP_TYPES))})')
    if kind in ('set', 'ramp', 'pulse', 'pattern', 'follow') or (kind == 'release' and step.get('output', 'all') != 'all'):
        try:
            outputs.add(OutputId.parse(step.get('output')))
        except ValueError as exc:
            raise SceneError(f'Step {index + 1}: {exc}') from None
    if kind == 'set':
        _number(step, 'level', 0, 100, index=index)
    elif kind == 'ramp':
        _number(step, 'to', 0, 100, index=index)
        _number(step, 'seconds', 0.1, 3600, index=index)
        if 'from' in step:
            _number(step, 'from', 0, 100, index=index)
    elif kind == 'pulse':
        _number(step, 'intensity', 0, 100, step.get('level'), index=index)
        _number(step, 'seconds', 0.05, MAX_DURATION_MS / 1000, index=index)
    elif kind == 'pattern':
        if step.get('pattern') is not None and not isinstance(step.get('pattern'), str):
            raise SceneError(f'Step {index + 1}: "pattern" must be a name or null')
    elif kind == 'wait':
        if 'min' in step or 'max' in step:
            low = _number(step, 'min', 0, 86400, index=index)
            if _number(step, 'max', 0, 86400, index=index) < low:
                raise SceneError(f'Step {index + 1}: "max" is below "min"')
        else:
            _number(step, 'seconds', 0, 86400, index=index)
    elif kind == 'wait_for':
        if step.get('event') not in EVENTS:
            raise SceneError(f'Step {index + 1}: "event" must be one of {", ".join(sorted(EVENTS))}')
        if step.get('event') == 'signal' and not step.get('name'):
            raise SceneError(f'Step {index + 1}: a signal wait needs a "name"')
        if step.get('event') in ('pressure', 'level'):
            if 'above' not in step and 'below' not in step:
                raise SceneError(f'Step {index + 1}: a {step["event"]} wait needs "above" or "below" '
                                 f'({"kPa" if step["event"] == "pressure" else "% of your calibrated clench"})')
            for key in ('above', 'below'):
                if key in step:
                    _number(step, key, -100, 400, index=index)
        if 'timeout' in step:
            _number(step, 'timeout', 0, 86400, index=index)
        if step.get('sensor', 'any') != 'any':
            try:
                sensors.add(parse_sensor(step['sensor']))
            except ValueError as exc:
                raise SceneError(f'Step {index + 1}: {exc}') from None
    elif kind == 'follow':
        try:
            sensors.add(parse_sensor(step.get('sensor')))
        except ValueError as exc:
            raise SceneError(f'Step {index + 1}: {exc}') from None
        _number(step, 'seconds', 0.1, 86400, index=index)
        low = _number(step, 'in_min', -100, 400, 0, index=index)
        if _number(step, 'in_max', -100, 400, 40, index=index) == low:
            raise SceneError(f'Step {index + 1}: "in_min" and "in_max" must differ')
        _number(step, 'out_min', 0, 100, 0, index=index)
        _number(step, 'out_max', 0, 100, 100, index=index)
    elif kind in ('zero', 'calibrate'):
        try:
            address = parse_sensor(step.get('sensor'))
        except ValueError as exc:
            raise SceneError(f'Step {index + 1}: {exc}') from None
        sensors.add(address)
    elif kind == 'light':
        if step.get('color') not in LIGHT_COLORS:
            raise SceneError(f'Step {index + 1}: "color" must be one of {", ".join(LIGHT_COLORS)}')
        if step.get('blink') is not None and step['blink'] not in LIGHT_COLORS:
            raise SceneError(f'Step {index + 1}: "blink" must be one of {", ".join(LIGHT_COLORS)}')
        if step.get('speed') is not None and step['speed'] not in LIGHT_SPEEDS:
            raise SceneError(f'Step {index + 1}: "speed" must be slow or fast')
        if step.get('sensor', 'all') != 'all':
            try:
                sensors.add(parse_sensor(step['sensor']))
            except ValueError as exc:
                raise SceneError(f'Step {index + 1}: {exc}') from None
    elif kind == 'random':
        options = step.get('options')
        if not isinstance(options, list) or not options:
            raise SceneError(f'Step {index + 1}: "options" must list labels')
        for option in options:
            label = option.get('label') if isinstance(option, dict) else option
            if label not in labels:
                raise SceneError(f'Step {index + 1}: unknown label "{label}"')
    if kind == 'goto':
        target = step.get('to', step.get('target'))
        if target is None:
            raise SceneError(f'Step {index + 1}: "goto" needs "to": "<label>"')
        if target not in labels:
            raise SceneError(f'Step {index + 1}: unknown label "{target}"')
        if 'times' in step:
            _number(step, 'times', 1, 100000, index=index)
    for jump in ('else',):
        if jump in step and step[jump] not in labels:
            raise SceneError(f'Step {index + 1}: unknown label "{step[jump]}"')


def load_scene_file(name: str) -> dict:
    if not NAME_RE.fullmatch(name) or name.startswith('.'):
        raise SceneError('Invalid scene name')
    path = scenes_directory() / (name if name.endswith('.json') else f'{name}.json')
    if not path.is_file():
        raise SceneError(f'No scene named "{name}" in {scenes_directory()}')
    if path.stat().st_size > MAX_SCENE_BYTES:
        raise SceneError('Scene file is too large')
    try:
        scenes, _notes = parse_scenes_text(path.read_text(encoding='utf-8'))
    except OSError as exc:
        raise SceneError(f'Could not read {path.name}: {exc}') from None
    except SceneError as exc:
        raise SceneError(f'{path.name}: {exc}') from None
    if len(scenes) != 1:
        raise SceneError(f'{path.name} holds {len(scenes)} scenes; open it on the Scenes page and Split it')
    data = scenes[0]
    data.setdefault('name', path.stem)
    return data


def _scene_path(name: str) -> Path:
    name = name[:-5] if name.endswith('.json') else name
    if not NAME_RE.fullmatch(name) or name.startswith('.') or name.strip() != name:
        raise SceneError('Use letters, digits, spaces, - _ . ( ) for the file name (max 80)')
    return scenes_directory() / f'{name}.json'


CURLY = str.maketrans({'“': '"', '”': '"', '„': '"', '″': '"'})


def _json_error(text: str, exc: json.JSONDecodeError) -> SceneError:
    """'JSON error on line 17, column 5: Expecting ',' delimiter' and the lines around it, with a marker."""
    lines = text.split('\n')
    shown = []
    for number in range(max(1, exc.lineno - 1), min(len(lines), exc.lineno + 1) + 1):
        content = lines[number - 1].rstrip()
        shown.append(f'{"→" if number == exc.lineno else " "} {number:>4} | {content[:160]}')
        if number == exc.lineno:
            shown.append(' ' * (9 + max(0, exc.colno - 1)) + '^')
    return SceneError(f'JSON error on line {exc.lineno}, column {exc.colno}: {exc.msg}\n' + '\n'.join(shown))


def _json_values(text: str) -> tuple[list, list[str]]:
    """Every JSON object/list in pasted text: ``` fences and words around it are skipped."""
    notes: list[str] = []
    decoder = json.JSONDecoder()
    values, position = [], 0
    while True:
        starts = [i for i in (text.find('{', position), text.find('[', position)) if i >= 0]
        if not starts:
            break
        start = min(starts)
        try:
            value, end = decoder.raw_decode(text, start)
        except json.JSONDecodeError as exc:
            if values:              # what follows a complete scene isn't JSON: ignore it
                notes.append(f'text after line {text[:position].count(chr(10)) + 1} was ignored')
                break
            raise
        values.append(value)
        position = end
    if not values:
        raise SceneError('No JSON found: a scene starts with { and looks like {"name": "...", "steps": [ ... ]}')
    first = min(i for i in (text.find('{'), text.find('[')) if i >= 0)
    if text[:first].strip().strip('`').strip().lower() not in ('', 'json'):
        notes.append('text before the JSON was ignored')
    return values, notes


def parse_scenes_text(text: str) -> tuple[list[dict], list[str]]:
    """Pasted text → the scenes in it, unchecked, and notes on what was cleaned up.
    Accepts one scene, a list of scenes, {"scenes": [...]}, several JSON blocks, ``` fences and
    text around them, and curly quotes. Raises SceneError (a JSON error shows its line)."""
    if not isinstance(text, str) or not text.strip():
        raise SceneError('Nothing to read: paste a scene, {"name": "...", "steps": [ ... ]}')
    try:
        values, notes = _json_values(text)
    except json.JSONDecodeError as exc:
        straight = text.translate(CURLY)
        if straight == text:
            raise _json_error(text, exc) from None
        try:
            values, notes = _json_values(straight)
        except json.JSONDecodeError:
            raise _json_error(text, exc) from None
        notes.append('curly quotes “ ” were read as straight ones')
    scenes: list = []
    for value in values:
        if isinstance(value, dict) and 'steps' not in value and isinstance(value.get('scenes'), list):
            scenes += value['scenes']
        elif isinstance(value, list) and value and all(isinstance(v, dict) and 'steps' in v for v in value):
            scenes += value
        else:
            scenes.append(value)
    if any(not isinstance(s, dict) for s in scenes):
        raise SceneError('A scene must be a JSON object, {"name": "...", "steps": [ ... ]}')
    return scenes, notes


def clean_scene(scene: dict) -> dict:
    """The scene as it is saved: steps in the standard shape, other keys kept."""
    result, _errors = scene_problems(scene)
    return {**scene, 'steps': result.get('steps', scene.get('steps'))}


def parse_scene_text(text: str) -> dict:
    """Pasted text holding one scene → that scene (checked). Raises SceneError naming every problem."""
    scenes, _notes = parse_scenes_text(text)
    if len(scenes) != 1:
        raise SceneError(f'This holds {len(scenes)} scenes; open them one at a time (Split)')
    validate_scene(scenes[0])
    return scenes[0]


def save_scene_file(name: str, text: str, overwrite: bool = True) -> Path:
    """Validate and write a scene file (UTF-8). Text that needed cleaning up (fences, words around the
    JSON, curly quotes, steps in another shape) is saved as clean, standard JSON; else as given."""
    path = _scene_path(name)
    scenes, notes = parse_scenes_text(text)
    if len(scenes) != 1:
        raise SceneError(f'This holds {len(scenes)} scenes; open them one at a time (Split)')
    checked = validate_scene(scenes[0])
    if notes or checked['reshaped']:
        text = json.dumps(clean_scene(scenes[0]), indent=2, ensure_ascii=False)
    if len(text.encode('utf-8')) > MAX_SCENE_BYTES:
        raise SceneError('Scene file is too large')
    if path.exists() and not overwrite:
        raise SceneError(f'"{path.stem}" already exists')
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix('.tmp')
    temp.write_text(text if text.endswith('\n') else text + '\n', encoding='utf-8')
    temp.replace(path)
    return path


def delete_scene_file(name: str) -> None:
    path = _scene_path(name)
    if path.exists():
        path.unlink()


def read_scene_text(name: str) -> str:
    path = _scene_path(name)
    if not path.is_file():
        raise SceneError(f'No scene named "{name}"')
    return path.read_text(encoding='utf-8')


def list_scene_files() -> list[str]:
    folder = scenes_directory()
    if not folder.is_dir():
        return []
    return sorted(p.stem for p in folder.glob('*.json') if p.is_file())


class ScenePlayer:
    """Plays one scene at a time on the external-control event loop."""
    def __init__(self, hub):
        self.hub = hub
        self.task: asyncio.Task | None = None
        self.scene: dict | None = None
        self.step_index = 0
        self.owner: str | None = None   # API source that started it (for stop-on-disconnect)
        self.held: dict[str, int] = {}  # output -> percent held by this scene
        self.signals: asyncio.Queue | None = None
        self._refresh: asyncio.Task | None = None
        self._active = False

    @property
    def playing(self) -> bool:
        """True from start until the scene's levels have been released."""
        return self._active

    def status(self) -> dict:
        if not self.playing:
            return {'playing': False}
        step = self.scene['steps'][self.step_index] if self.step_index < len(self.scene['steps']) else {}
        return {'playing': True, 'name': self.scene['name'], 'step': self.step_index + 1,
                'steps': len(self.scene['steps']), 'doing': step.get('do') or step.get('label')}

    def _publish(self, topic, data):
        self.hub.bus.publish(topic, data)

    def check_permissions(self, scene: dict):
        known = set(self.hub.all_outputs())
        for output in scene['outputs']:
            if output not in known:
                raise SceneError(f'Scene uses an unknown output: {output.public}')
            if not self.hub.settings.external_allowed(output.settings_key):
                raise SceneError(f'Scene uses {output.public}, which does not allow external control')
        for address in scene['sensors']:
            if address not in self.hub.ble_manager.devices:
                raise SceneError(f'Scene uses an unknown sensor: pawprint:{address}')

    async def play(self, raw_scene: dict, owner: str | None = None) -> dict:
        scene = validate_scene(raw_scene)
        self.check_permissions(scene)
        await self.stop('replaced')
        self.scene, self.owner, self.step_index = scene, owner, 0
        self.signals = asyncio.Queue()
        self.held.clear()
        self._active = True
        self.task = asyncio.create_task(self._run())
        self._refresh = asyncio.create_task(self._refresh_vibration())
        self._publish('scene.state', {'playing': True, 'name': scene['name']})
        self.hub.log(f'Scene "{scene["name"]}" started ({len(scene["steps"])} steps)', source='scene')
        return self.status()

    async def stop(self, reason: str = 'stopped'):
        task, refresh = self.task, self._refresh
        self.task = self._refresh = None
        for t in (refresh, task):
            if t is not None and not t.done():
                t.cancel()
                await asyncio.gather(t, return_exceptions=True)
        if task is not None:
            await self._cleanup(reason)

    async def _cleanup(self, reason: str):
        self.hub.release(SOURCE)
        self.hub.clear_patterns(SOURCE)
        self.held.clear()
        self._active = False   # only now: levels are released before anyone sees "stopped"
        name = self.scene['name'] if self.scene else ''
        self._publish('scene.state', {'playing': False, 'name': name, 'reason': reason})
        self.hub.log(f'Scene "{name}" {reason}; its levels were released (no PiShock STOP is sent)',
                     source='scene')

    def signal(self, name: str):
        if self.signals is not None:
            self.signals.put_nowait(('signal', {'name': str(name)}))

    async def _refresh_vibration(self):
        """PiShock vibration repeats only while fresh input arrives: keep held levels fresh."""
        try:
            while True:
                await asyncio.sleep(0.5)
                for output, percent in list(self.held.items()):
                    if output.startswith('pishock:') and output.endswith(':vibration') and percent > 0:
                        try:
                            self.hub.set_level(output, SOURCE, percent)
                        except Exception:
                            pass
        except asyncio.CancelledError:
            pass

    def _set(self, output: str, percent: float):
        result = self.hub.set_level(output, SOURCE, percent)
        self.held[OutputId.parse(output).public] = result['level']

    async def _run(self):
        scene = self.scene
        steps, labels = scene['steps'], scene['labels']
        counters: dict[int, int] = {}
        reason = 'finished'
        try:
            index = 0
            while True:
                if index >= len(steps):
                    if scene['loop']:
                        index = 0
                        continue
                    break
                self.step_index = index
                step = steps[index]
                kind = step.get('do')
                self._publish('scene.step', {'name': scene['name'], 'step': index + 1, 'do': kind,
                                             'label': step.get('label')})
                next_index = index + 1
                if kind == 'set':
                    self._set(step['output'], float(step['level']))
                elif kind == 'ramp':
                    output = OutputId.parse(step['output']).public
                    start = float(step.get('from', self.held.get(output, 0)))
                    end, seconds = float(step['to']), float(step['seconds'])
                    t0 = time.monotonic()
                    while True:
                        progress = min(1.0, (time.monotonic() - t0) / seconds)
                        self._set(output, start + (end - start) * progress)
                        if progress >= 1.0:
                            break
                        await asyncio.sleep(0.1)
                elif kind == 'pulse':
                    await self._pulse(step)
                elif kind == 'pattern':
                    self.hub.set_pattern(step['output'], SOURCE, step.get('pattern'), step.get('amplitude'))
                elif kind == 'release':
                    target = step.get('output', 'all')
                    if target == 'all':
                        self.hub.release(SOURCE)
                        self.held.clear()
                    else:
                        self.hub.release(SOURCE, target)
                        self.held.pop(OutputId.parse(target).public, None)
                elif kind == 'wait':
                    seconds = (random.uniform(float(step['min']), float(step['max']))
                               if 'min' in step else float(step['seconds']))
                    await asyncio.sleep(seconds)
                elif kind == 'wait_for':
                    matched = await self._wait_for(step)
                    if not matched and 'else' in step:
                        next_index = labels[step['else']]
                elif kind == 'goto':
                    target = step.get('to', step.get('target'))
                    if 'times' in step:
                        count = counters.get(index, 0)
                        if count < int(float(step['times'])):
                            counters[index] = count + 1
                            next_index = labels[target]
                        else:
                            counters[index] = 0
                    else:
                        next_index = labels[target]
                elif kind == 'random':
                    options = step['options']
                    names = [o.get('label') if isinstance(o, dict) else o for o in options]
                    weights = [float(o.get('weight', 1)) if isinstance(o, dict) else 1.0 for o in options]
                    next_index = labels[random.choices(names, weights=weights)[0]]
                elif kind == 'follow':
                    await self._follow(step)
                elif kind == 'zero':
                    try:
                        self.hub.sensor_zero(step['sensor'])
                    except (ConnectionError, LookupError) as exc:
                        self.hub.log(f'Scene zero: {exc}', source='scene', level='warn')
                elif kind == 'calibrate':
                    if not await self._calibrate(step) and 'else' in step:
                        next_index = labels[step['else']]
                elif kind == 'light':
                    targets = ([s['id'] for s in self.hub.describe_sensors()
                                if s['connected'] and s['id'].startswith('pawprint:')]
                               if step.get('sensor', 'all') == 'all' else [step['sensor']])
                    for sensor in targets:
                        try:
                            self.hub.sensor_light(sensor, step.get('color', 'off'), step.get('blink'),
                                                  step.get('speed', 'slow'))
                        except (ConnectionError, LookupError) as exc:
                            self.hub.log(f'Scene light: {exc}', source='scene', level='warn')
                elif kind == 'emit':
                    self._publish('scene.event', {'name': str(step.get('name', '')), 'scene': scene['name'],
                                                  'data': step.get('data')})
                elif kind == 'log':
                    self.hub.log(f'Scene: {str(step.get("text", ""))[:300]}', source='scene')
                elif kind == 'stop':
                    break
                index = next_index
                await asyncio.sleep(0)  # yield between instant steps (and goto loops)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            reason = f'stopped with an error at step {self.step_index + 1}: {exc}'
            self._publish('scene.error', {'name': scene['name'], 'step': self.step_index + 1, 'error': str(exc)})
        if self.task is asyncio.current_task():
            self.task = None
            if self._refresh is not None:
                self._refresh.cancel()
                self._refresh = None
            await self._cleanup(reason)

    async def _pulse(self, step):
        output = OutputId.parse(step['output'])
        self.hub.check_output(output.public)
        intensity = float(step.get('intensity', step.get('level')))
        seconds = float(step['seconds'])
        if output.family == 'pishock':
            sent, text = await asyncio.wait_for(
                asyncio.wrap_future(self.hub.pishock_pulse(output, intensity, seconds)), timeout=6)
            if not sent:
                self.hub.log(f'Scene pulse on {output.public} not sent: {text}', source='scene', level='warn')
            if step.get('wait', True):
                await asyncio.sleep(seconds)
        else:
            previous = self.held.get(output.public, 0)
            self._set(output.public, intensity)
            await asyncio.sleep(seconds)
            self._set(output.public, previous)

    async def _calibrate(self, step) -> bool:
        """Run the Civet's guided calibration; prompts go out as civet.calibrate events (API/OSC)."""
        q, sink = self.hub.bus.subscribe_async(asyncio.get_running_loop())
        try:
            self.hub.civet_start(parse_sensor(step['sensor']), 'calibrate')
            while True:
                topic, data = await asyncio.wait_for(q.get(), timeout=60)
                if topic == 'civet.calibrate' and data.get('sensor', '').upper() == str(step['sensor']).upper():
                    if data.get('phase') == 'done':
                        return True
                    if data.get('phase') == 'failed':
                        return False
        except (asyncio.TimeoutError, ValueError, LookupError, ConnectionError) as exc:
            self.hub.log(f'Scene calibrate: {exc}', source='scene', level='warn')
            return False
        finally:
            self.hub.bus.unsubscribe(sink)

    async def _follow(self, step):
        """Map a live sensor value onto an output for a while (10 updates/s)."""
        output = OutputId.parse(step['output']).public
        in_min, in_max = float(step.get('in_min', 0)), float(step.get('in_max', 40))
        out_min, out_max = float(step.get('out_min', 0)), float(step.get('out_max', 100))
        end = time.monotonic() + float(step['seconds'])
        missing = step.get('missing', 'hold')
        while time.monotonic() < end:
            value = self.hub.sensor_value(step['sensor'], step.get('value'))
            if value is None:
                if missing == 'zero':
                    self._set(output, 0)
            else:
                share = max(0.0, min(1.0, (float(value) - in_min) / (in_max - in_min)))
                self._set(output, out_min + share * (out_max - out_min))
            await asyncio.sleep(0.1)

    async def _wait_for(self, step) -> bool:
        """Wait for a sensor event or API signal; False on timeout."""
        event = step['event']
        sensor = step.get('sensor', 'any')
        timeout = float(step['timeout']) if 'timeout' in step else None
        while not self.signals.empty():  # only signals sent while waiting count
            self.signals.get_nowait()
        q, sink = self.hub.bus.subscribe_async(asyncio.get_running_loop())
        topics = EVENT_TOPICS
        deadline = None if timeout is None else time.monotonic() + timeout
        try:
            while True:
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    return False
                getters = [asyncio.ensure_future(q.get()), asyncio.ensure_future(self.signals.get())]
                done, pending = await asyncio.wait(getters, timeout=remaining, return_when=asyncio.FIRST_COMPLETED)
                for task in pending:
                    task.cancel()
                if not done:
                    return False
                for task in done:
                    topic, data = task.result()
                    if event == 'signal':
                        if topic == 'signal' and data.get('name') == step['name']:
                            return True
                        continue
                    if topic != topics[event]:
                        continue
                    if sensor != 'any' and data.get('sensor', '').upper() != str(sensor).upper():
                        continue
                    if event == 'press' and data.get('pressed') is True:
                        return True
                    if event == 'release' and data.get('pressed') is False:
                        return True
                    if event == 'motion' and data.get('moving') is True:
                        return True
                    if event == 'still' and data.get('moving') is False:
                        return True
                    if event in ('single', 'double', 'long') and data.get('gesture') == event:
                        return True
                    if event in ('tilt', 'upright') and data.get('tilted') is (event == 'tilt'):
                        return True
                    if event in ('squeeze', 'relax'):
                        return True
                    if event in ('pressure', 'level'):
                        value = data.get('kpa' if event == 'pressure' else 'level')
                        if value is not None and (('above' in step and float(value) >= float(step['above'])) or
                                                  ('below' in step and float(value) <= float(step['below']))):
                            return True
        finally:
            self.hub.bus.unsubscribe(sink)
