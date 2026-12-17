"""Scenes page: play, stop and signal scene files from the scenes folder."""
from __future__ import annotations

import json
import os
import re
import threading
import subprocess
import sys
import tkinter as tk
from tkinter import ttk, messagebox

from ...hub.scene_ai import DEFAULT_MAX_TOKENS, DEFAULT_TIME_LIMIT_S
from ...hub.scenes import (SceneError, clean_scene, delete_scene_file, list_scene_files, load_scene_file,
                           parse_scenes_text, scene_problems,
                           read_scene_text, save_scene_file, scenes_directory, validate_scene)
from ..theme import C, F, S
from ..widgets import Card, Chip, Stepper
from .base import Page, wrap_label

EXAMPLE_NOTE = ('Replace the output IDs (Control page → Copy IDs) and allow external control for those '
                'outputs before playing.')

EXAMPLES = {
    'example-warm-up': {
        'name': 'Warm-up (example)',
        'note': EXAMPLE_NOTE,
        'steps': [
            {'do': 'pattern', 'output': 'dglab:AA:BB:CC:DD:EE:FF:A', 'pattern': 'dg:TIDE'},
            {'do': 'ramp', 'output': 'dglab:AA:BB:CC:DD:EE:FF:A', 'from': 0, 'to': 40, 'seconds': 20},
            {'do': 'wait', 'min': 5, 'max': 15},
            {'do': 'set', 'output': 'dglab:AA:BB:CC:DD:EE:FF:A', 'level': 15},
            {'do': 'wait', 'seconds': 10},
            {'do': 'ramp', 'output': 'dglab:AA:BB:CC:DD:EE:FF:A', 'to': 0, 'seconds': 5}]},
    'example-pawprint-game': {
        'name': 'Press the paw (example)',
        'note': EXAMPLE_NOTE + ' Needs a connected Pawprint.',
        'steps': [
            {'do': 'light', 'color': 'green'},
            {'do': 'set', 'output': 'dglab:AA:BB:CC:DD:EE:FF:A', 'level': 20},
            {'label': 'round'},
            {'do': 'wait', 'min': 4, 'max': 12},
            {'do': 'light', 'color': 'red', 'blink': 'yellow', 'speed': 'fast'},
            {'do': 'wait_for', 'event': 'press', 'timeout': 3, 'else': 'too-slow'},
            {'do': 'light', 'color': 'green'},
            {'do': 'emit', 'name': 'caught'},
            {'do': 'goto', 'to': 'round', 'times': 5},
            {'do': 'stop'},
            {'label': 'too-slow'},
            {'do': 'light', 'color': 'purple'},
            {'do': 'pulse', 'output': 'dglab:AA:BB:CC:DD:EE:FF:A', 'intensity': 60, 'seconds': 2},
            {'do': 'goto', 'to': 'round'}]},
}


STEP_TEMPLATES = {
    'set level': '{"do": "set", "output": "OUTPUT", "level": 30}',
    'ramp': '{"do": "ramp", "output": "OUTPUT", "to": 60, "seconds": 10}',
    'pulse': '{"do": "pulse", "output": "OUTPUT", "intensity": 40, "seconds": 1}',
    'waveform': '{"do": "pattern", "output": "OUTPUT", "pattern": "dg:TIDE"}',
    'release': '{"do": "release", "output": "all"}',
    'wait': '{"do": "wait", "seconds": 5}',
    'random wait': '{"do": "wait", "min": 3, "max": 10}',
    'wait for press': '{"do": "wait_for", "event": "press", "timeout": 10, "else": "LABEL"}',
    'wait for double press': '{"do": "wait_for", "event": "double", "timeout": 10}',
    'wait for squeeze': '{"do": "wait_for", "event": "squeeze", "timeout": 30}',
    'wait for pressure': '{"do": "wait_for", "event": "pressure", "above": 20, "timeout": 30}',
    'wait for clench level': '{"do": "wait_for", "event": "level", "above": 70, "timeout": 30}',
    'calibrate Civet': '{"do": "calibrate", "sensor": "SENSOR", "else": "LABEL"}',
    'wait for signal': '{"do": "wait_for", "event": "signal", "name": "next"}',
    'follow sensor': '{"do": "follow", "sensor": "SENSOR", "output": "OUTPUT", "value": "level", '
                     '"seconds": 60, "in_min": 10, "in_max": 100, "out_min": 60, "out_max": 0}',
    'label': '{"label": "LABEL"}',
    'goto': '{"do": "goto", "to": "LABEL", "times": 3}',
    'random branch': '{"do": "random", "options": ["LABEL", "LABEL2"]}',
    'Pawprint light': '{"do": "light", "color": "green"}',
    'emit event': '{"do": "emit", "name": "something-happened"}',
    'log': '{"do": "log", "text": "note"}',
    'stop': '{"do": "stop"}',
}
NEW_SCENE = '{\n  "name": "New scene",\n  "loop": false,\n  "steps": [\n    {"do": "wait", "seconds": 1}\n  ]\n}\n'


class ScenesPage(Page):
    def build(self):
        app = self.app
        now = Card(self.body, 'Now playing')
        now.pack(fill='x')
        self.chip = Chip(now.actions)
        self.chip.pack(side='left', padx=(0, S(8)))
        ttk.Button(now.actions, text='Stop', style='Danger.TButton', command=app.stop_scene).pack(side='left')
        self.now = wrap_label(now.body, '', style='Card.TLabel', fill='x')
        row = tk.Frame(now.body, bg=C.surface)
        row.pack(fill='x', pady=(S(8), 0))
        tk.Label(row, text='Send signal', bg=C.surface, fg=C.muted, font=F.base).pack(side='left')
        self.signal = tk.StringVar()
        entry = ttk.Entry(row, textvariable=self.signal, width=16)
        entry.pack(side='left', padx=(S(8), 0))
        entry.bind('<Return>', lambda e: self.send_signal())
        ttk.Button(row, text='Send', style='Small.TButton', command=self.send_signal).pack(side='left', padx=(S(6), 0))
        wrap_label(now.body, 'A scene step {"do": "wait_for", "event": "signal", "name": "…"} continues when '
                             'a signal with that name arrives (from here, the API or OSC).',
                   style='Faint.Card.TLabel', fill='x', pady=(S(6), 0))
        self.gap()

        library = Card(self.body, 'Scene files', 'JSON files in the scenes folder. Scenes only drive outputs '
                                                 'with external control allowed (Control page).')
        library.pack(fill='x')
        for text, command in (('Refresh', self.refresh), ('Open folder', self.open_folder),
                              ('Add examples', self.add_examples)):
            ttk.Button(library.actions, text=text, style='Ghost.TButton', command=command).pack(side='left')
        self.list = tk.Frame(library.body, bg=C.surface)
        self.list.pack(fill='x')
        self.gap()
        self._build_ai()
        self.gap()
        self._build_editor()
        self.gap()

        help_card = Card(self.body, 'Writing scenes')
        help_card.pack(fill='x')
        for line in (
                'set {output, level 0–100} · ramp {output, to, seconds, from?} · pulse {output, intensity, seconds}',
                'pattern {output, pattern} (DG-LAB waveform, null = back to saved) · release {output | "all"}',
                'wait {seconds} or {min, max} · wait_for {event: press | release | single | double | long | '
                'motion | still | squeeze | relax | pressure (above/below kPa) | signal, timeout?, else: label}',
                'follow {sensor, output, value?, seconds, in_min, in_max, out_min, out_max} maps a live sensor '
                'onto an output · calibrate {sensor} / zero {sensor} (Civet)',
                'label · goto {to, times?} · random {options: [labels]} · light {color, blink?} · emit {name} · '
                'log {text} · stop',
                'Top level: {"name": …, "loop": false, "steps": […]}. Full reference: docs/SCENES.md.'):
            wrap_label(help_card.body, line, style='Small.Card.TLabel', fill='x', pady=S(2))

        app.on('scene', lambda *args: self.refresh_status())
        self.refresh()

    def on_show(self):
        self.refresh()

    def refresh(self):
        for child in self.list.winfo_children():
            child.destroy()
        names = list_scene_files()
        if not names:
            tk.Label(self.list, text='No scenes yet — “Add examples” puts two starter files in the folder.',
                     bg=C.surface, fg=C.muted, font=F.base, anchor='w').pack(fill='x')
        for name in names:
            row = tk.Frame(self.list, bg=C.surface)
            row.pack(fill='x', pady=S(3))
            try:
                scene = validate_scene(load_scene_file(name))
                detail, colour = f'{scene["name"]} · {len(scene["steps"])} steps', C.muted
            except SceneError as exc:
                detail, colour = str(exc), C.danger
            ttk.Button(row, text='▶ Play', style='Small.TButton',
                       command=lambda n=name: self.app.play_scene_file(n)).pack(side='left')
            for text, command in (('Delete', self.delete), ('Duplicate', self.duplicate), ('Edit', self.edit)):
                ttk.Button(row, text=text, style='Small.TButton', command=lambda n=name, c=command: c(n)).pack(
                    side='right', padx=(S(4), 0))
            tk.Label(row, text=name, bg=C.surface, fg=C.text, font=F.bold, anchor='w').pack(
                side='left', padx=(S(10), 0))
            tk.Label(row, text=detail, bg=C.surface, fg=colour, font=F.small, anchor='w').pack(
                side='left', padx=(S(10), 0))
        self.refresh_status()

    # ---------------------------------------------------------------- editor
    def _build_editor(self):
        editor = Card(self.body, 'Editor', 'Write or change a scene. It is checked as you type; Save keeps it '
                                           'in the scenes folder.')
        editor.pack(fill='x')
        self.editor_card = editor
        top = tk.Frame(editor.body, bg=C.surface)
        top.pack(fill='x')
        tk.Label(top, text='File', bg=C.surface, fg=C.muted, font=F.base).pack(side='left')
        self.file_name = tk.StringVar(value='')
        ttk.Entry(top, textvariable=self.file_name, width=24).pack(side='left', padx=(S(8), S(12)))
        ttk.Button(top, text='New', style='Small.TButton', command=self.new).pack(side='left')
        ttk.Button(top, text='Paste AI answer', style='Small.TButton', command=self.paste_answer).pack(
            side='left', padx=(S(6), 0))
        for text, command in (('Save & play', self.save_and_play), ('Save', self.save)):
            ttk.Button(top, text=text, style='Accent.TButton' if text == 'Save' else 'TButton',
                       command=command).pack(side='right', padx=(S(6), 0))
        inserts = tk.Frame(editor.body, bg=C.surface)
        inserts.pack(fill='x', pady=(S(8), S(6)))
        tk.Label(inserts, text='Insert step', bg=C.surface, fg=C.muted, font=F.small).pack(side='left')
        self.step_choice = tk.StringVar(value='')
        steps = ttk.Combobox(inserts, textvariable=self.step_choice, values=list(STEP_TEMPLATES),
                             state='readonly', width=20)
        steps.pack(side='left', padx=(S(6), S(14)))
        steps.bind('<<ComboboxSelected>>', lambda e: self.insert_step())
        tk.Label(inserts, text='Insert ID', bg=C.surface, fg=C.muted, font=F.small).pack(side='left')
        self.id_choice = tk.StringVar(value='')
        self.ids = ttk.Combobox(inserts, textvariable=self.id_choice, values=[], state='readonly', width=34)
        self.ids.pack(side='left', padx=(S(6), 0))
        self.ids.bind('<<ComboboxSelected>>', lambda e: self.insert_id())
        self.text = tk.Text(editor.body, height=16, bg=C.surface2, fg=C.text, insertbackground=C.text,
                            font=F.mono, relief='flat', highlightthickness=1, highlightbackground=C.border,
                            wrap='none', undo=True)
        self.text.pack(fill='x')
        self.text.bind('<KeyRelease>', lambda e: self._schedule_check())
        self.check = wrap_label(editor.body, '', style='Small.Card.TLabel', fill='x', pady=(S(6), 0))
        fixes = tk.Frame(editor.body, bg=C.surface)
        fixes.pack(fill='x', pady=(S(4), 0))
        self.copy_error_button = ttk.Button(fixes, text='Copy for the AI', style='Small.TButton',
                                            command=self.copy_error, state='disabled')
        self.copy_error_button.pack(side='left')
        self.split_button = ttk.Button(fixes, text='Split', style='Small.TButton', command=self.split,
                                       state='disabled')
        self.split_button.pack(side='left', padx=(S(6), 0))
        tk.Label(fixes, text='Copy for the AI: the problem and the lines it is on, ready to paste back into the '
                             'chat that wrote the scene.', bg=C.surface, fg=C.faint, font=F.small,
                 anchor='w').pack(side='left', padx=(S(8), 0))
        self._problem = ''
        self._pasted_scenes: list[dict] = []
        tk.Label(editor.body, text='In plain words', bg=C.surface, fg=C.faint, font=F.small, anchor='w').pack(
            fill='x', pady=(S(8), 0))
        self.steps_view = tk.Label(editor.body, text='', bg=C.surface, fg=C.text, font=F.small, justify='left',
                                   anchor='w')
        self.steps_view.pack(fill='x')
        self.steps_view.bind('<Configure>', lambda e: self.steps_view.configure(
            wraplength=max(S(200), e.width - S(4))))
        self._check_job = None
        self.new()

    # ---------------------------------------------------------------- AI
    def _build_ai(self):
        card = Card(self.body, 'Write with AI', 'Describe what you want in your own words, e.g. “five different '
                                                '10-minute warm-ups on channel A with random pauses” or “a game: '
                                                'press the paw within 3 s of the light turning red, 10 rounds”.')
        card.pack(fill='x')
        self.ai_text = tk.Text(card.body, height=4, bg=C.surface2, fg=C.text, insertbackground=C.text,
                               font=F.base, relief='flat', highlightthickness=1, highlightbackground=C.border,
                               wrap='word')
        self.ai_text.pack(fill='x')
        row = tk.Frame(card.body, bg=C.surface)
        row.pack(fill='x', pady=(S(8), 0))
        tk.Label(row, text='Model', bg=C.surface, fg=C.muted, font=F.small).pack(side='left')
        session = self.app.settings.session or {}
        self.ai_model = tk.StringVar(value=(self.app.settings.scene_ai or {}).get('model_id')
                                     or session.get('master_model_id', ''))
        ttk.Entry(row, textvariable=self.ai_model, width=24).pack(side='left', padx=(S(6), S(12)))
        self.ai_button = ttk.Button(row, text='Write it', style='Accent.TButton', command=self.ai_write)
        self.ai_button.pack(side='left')
        self.ai_stop_button = ttk.Button(row, text='Stop', command=self.ai_stop, state='disabled')
        self.ai_stop_button.pack(side='left', padx=(S(8), 0))
        ttk.Button(row, text='Copy instructions for any AI', style='Ghost.TButton',
                   command=self.ai_copy).pack(side='left', padx=(S(8), 0))
        limits = tk.Frame(card.body, bg=C.surface)
        limits.pack(fill='x', pady=(S(8), 0))
        saved = self.app.settings.scene_ai or {}
        tk.Label(limits, text='Answer at most', bg=C.surface, fg=C.muted, font=F.small).pack(side='left')
        self.ai_max_tokens = tk.StringVar(value=str(saved.get('max_tokens', DEFAULT_MAX_TOKENS)))
        Stepper(limits, self.ai_max_tokens, 256, 32768, 512, unit='tokens', width=6,
                onchange=lambda *_a: self._save_ai_limits()).pack(side='left', padx=(S(6), S(14)))
        tk.Label(limits, text='Stop after', bg=C.surface, fg=C.muted, font=F.small).pack(side='left')
        self.ai_timeout = tk.StringVar(value=str(saved.get('timeout_s', DEFAULT_TIME_LIMIT_S)))
        Stepper(limits, self.ai_timeout, 15, 900, 15, unit='s', width=4,
                onchange=lambda *_a: self._save_ai_limits()).pack(side='left', padx=(S(6), 0))
        self._ai_cancel: threading.Event | None = None
        self.ai_status = wrap_label(card.body, 'Uses the Open WebUI server from Settings → Session. The model '
                                                'can differ from the session Master: one good at exact JSON '
                                                'works best. The model stops at the token limit (thinking counts); '
                                                'at the time limit or Stop the bridge hangs up and Open WebUI stops '
                                                'the model, so nothing keeps running on your graphics card. Or copy '
                                                'the instructions into Claude or ChatGPT and paste its answer into '
                                                'the editor.', style='Faint.Card.TLabel',
                                    fill='x', pady=(S(6), 0))
        self.ai_results = tk.Frame(card.body, bg=C.surface)
        self.ai_results.pack(fill='x')
        self.ai_scenes: list[dict] = []
        self.app.on('scene-ai', self._ai_event)

    def ai_copy(self):
        from ...hub.scene_ai import instructions
        text = instructions(self.app.hub)
        wish = self.ai_text.get('1.0', 'end').strip()
        if wish:
            text += '\n\nWhat I want:\n' + wish
        self.app.copy_text(text, 'Scene instructions for an AI')
        self.ai_status.configure(text='Copied. Paste it into any AI chat, then paste the JSON it answers into '
                                      'the editor below (several scenes: paste them one at a time, or use “Write it”).',
                                 foreground=C.muted)

    def _ai_limits(self) -> tuple[int, int]:
        try:
            tokens = int(float(self.ai_max_tokens.get()))
            seconds = int(float(self.ai_timeout.get()))
        except ValueError:
            return DEFAULT_MAX_TOKENS, DEFAULT_TIME_LIMIT_S
        return min(max(tokens, 256), 32768), min(max(seconds, 15), 900)

    def _save_ai_limits(self):
        tokens, seconds = self._ai_limits()
        saved = self.app.settings.scene_ai or {}
        if (saved.get('max_tokens'), saved.get('timeout_s')) != (tokens, seconds):
            self.app.settings.scene_ai = {**saved, 'max_tokens': tokens, 'timeout_s': seconds}
            self.app.persist(push=False)

    def ai_stop(self):
        if self._ai_cancel is not None:
            self._ai_cancel.set()
            self.ai_status.configure(text='Stopping…', foreground=C.muted)

    def ai_write(self):
        import time
        from ...hub.scene_ai import SceneAIError, instructions, openwebui_complete, write_scenes
        if self._ai_cancel is not None:
            return                                      # one request at a time
        description = self.ai_text.get('1.0', 'end').strip()
        session = self.app.settings.session or {}
        url, model, key = session.get('openwebui_url', ''), self.ai_model.get().strip(), self.app.session_key()
        if not description:
            self.ai_status.configure(text='Describe the scene first.', foreground=C.danger)
            return
        if not (url and key and model):
            self.ai_status.configure(text='Set up Open WebUI first (Settings → Session: address and API key) and '
                                          'type a model name, or use “Copy instructions for any AI”.',
                                     foreground=C.danger)
            return
        if model != (self.app.settings.scene_ai or {}).get('model_id'):
            self.app.settings.scene_ai = {**(self.app.settings.scene_ai or {}), 'model_id': model}
            self.app.persist(push=False)
        self._save_ai_limits()
        max_tokens, time_limit = self._ai_limits()
        self.ai_button.configure(state='disabled')
        self.ai_stop_button.configure(state='normal')
        cancel = self._ai_cancel = threading.Event()
        events, hub = self.app.ui_events, self.app.hub
        brief_size = len(instructions(hub)) + len(description)
        hub.log(f'Write with AI: asking "{model}" ({brief_size:,} characters of instructions and description; '
                f'answer at most {max_tokens} tokens; everything stops after {time_limit} s)', source='scene')
        ends_at = time.monotonic() + time_limit

        def progress(text):
            events.put(('scene-ai', ('progress', text)))

        def call(messages):
            left = ends_at - time.monotonic()
            if left < 5:
                raise SceneAIError(f'The time limit of {time_limit} s is used up')

            def receiving(seconds, tokens, thinking):
                progress(f'Receiving… {tokens} tokens so far{" (thinking)" if thinking else ""} · '
                         f'{max(0, ends_at - time.monotonic()):.0f} s left')
            return openwebui_complete(url, key, model, messages, timeout=left, max_tokens=max_tokens,
                                      cancel=cancel, on_progress=receiving)

        def work():
            started = time.monotonic()
            try:
                scenes = write_scenes(hub, description, call, progress=progress)
                hub.log(f'Write with AI: {len(scenes)} scene(s) in {time.monotonic() - started:.0f} s', source='scene')
                events.put(('scene-ai', ('done', scenes)))
            except SceneAIError as exc:
                hub.log(f'Write with AI: {exc}', source='scene', level='warn')
                events.put(('scene-ai', ('error', str(exc))))
            except Exception as exc:   # never leave the button disabled
                events.put(('scene-ai', ('error', f'Unexpected error: {exc}')))
        threading.Thread(target=work, daemon=True, name='SceneAI').start()

    def _ai_event(self, payload):
        kind, data = payload
        if kind == 'progress':
            if self._ai_cancel is None or not self._ai_cancel.is_set():
                self.ai_status.configure(text=data, foreground=C.muted)
            return
        self._ai_cancel = None
        self.ai_button.configure(state='normal')
        self.ai_stop_button.configure(state='disabled')
        if kind == 'error':
            self.ai_status.configure(text=f'✕ {data}', foreground=C.danger)
            return
        self.show_ai_scenes(data)

    def show_ai_scenes(self, scenes: list[dict], pasted: bool = False):
        """Several scenes (written by Write it, or pasted): a row each, with its check, Open and Save all."""
        self.ai_scenes = scenes
        for child in self.ai_results.winfo_children():
            child.destroy()
        if len(scenes) == 1 and not pasted:
            self.ai_status.configure(text='✓ Written and checked. It is in the editor below: look it over, then Save.',
                                     foreground=C.success)
            self.open_ai_scene(0)
            return
        broken = 0
        for i, scene in enumerate(scenes):
            _checked, errors = scene_problems(scene)
            broken += bool(errors)
            row = tk.Frame(self.ai_results, bg=C.surface)
            row.pack(fill='x', pady=S(2))
            ttk.Button(row, text='Open', style='Small.TButton',
                       command=lambda i=i: self.open_ai_scene(i)).pack(side='left')
            mark = f'✕ {len(errors)} problem{"s" if len(errors) != 1 else ""}' if errors else '✓'
            tk.Label(row, text=f'{mark} · {scene.get("name", "Untitled")} · {len(scene.get("steps", []) or [])} steps',
                     bg=C.surface, fg=C.danger if errors else C.text, font=F.base, anchor='w').pack(
                side='left', padx=(S(8), 0))
        what = 'found in the pasted text' if pasted else 'written and checked'
        hint = (f' {broken} of them have problems: Open one to see them and copy them for the AI.' if broken
                else ' Open one to look it over, or save them all.')
        self.ai_status.configure(text=f'{"⚠" if broken else "✓"} {len(scenes)} scenes {what}.{hint}',
                                 foreground=C.warning if broken else C.success)
        ttk.Button(self.ai_results, text=f'Save all {len(scenes) - broken}' + (' that pass' if broken else ''),
                   style='Accent.TButton', command=self.save_ai_scenes,
                   state='normal' if len(scenes) > broken else 'disabled').pack(anchor='w', pady=(S(6), 0))

    def _file_name_for(self, scene: dict, taken: set[str]) -> str:
        base = re.sub(r'[^\w\- .()]', '', str(scene.get('name', 'ai-scene'))).strip(' .')[:70] or 'ai-scene'
        name, n = base, 2
        while name in taken:
            name, n = f'{base} ({n})', n + 1
        taken.add(name)
        return name

    def open_ai_scene(self, index: int):
        scene = self.ai_scenes[index]
        self._load(self._file_name_for(scene, set(list_scene_files())), json.dumps(scene, indent=2, ensure_ascii=False))

    def save_ai_scenes(self):
        taken = set(list_scene_files())
        saved = []
        for scene in self.ai_scenes:
            if scene_problems(scene)[1]:
                continue                                 # open it to see and fix its problems
            name = self._file_name_for(scene, taken)
            try:
                save_scene_file(name, json.dumps(scene, indent=2, ensure_ascii=False))
                saved.append(name)
            except (SceneError, OSError) as exc:
                self.app.set_error(f'{name}: {exc}')
        self.app.log(f'Saved {len(saved)} AI-written scenes: {", ".join(saved)}', source='scene')
        self.ai_status.configure(text=f'✓ Saved {len(saved)} scenes to the scenes folder.', foreground=C.success)
        self.refresh()

    def _id_choices(self) -> list[str]:
        hub = self.app.hub
        return [o.public for o in hub.all_outputs()] + [sensor['id'] for sensor in hub.describe_sensors()]

    def _schedule_check(self):
        if self._check_job is not None:
            try:
                self.app.root.after_cancel(self._check_job)
            except tk.TclError:
                pass
        self._check_job = self.app.root.after(400, self.validate)

    def _report(self, text: str, colour, problem: str = ''):
        self.check.configure(text=text, foreground=colour)
        self._problem = problem
        self.copy_error_button.configure(state='normal' if problem else 'disabled')

    def validate(self) -> dict | None:
        """Check the editor text; show the result. Returns the scene when it is valid."""
        self._check_job = None
        self._pasted_scenes = []
        self.split_button.configure(state='disabled', text='Split')
        try:
            scenes, notes = parse_scenes_text(self.text.get('1.0', 'end'))
        except SceneError as exc:
            self._report(f'✕ {exc}', C.danger, str(exc))
            self.steps_view.configure(text='')
            return None
        if len(scenes) != 1:
            self._pasted_scenes = scenes
            self.split_button.configure(state='normal', text=f'Split into {len(scenes)} scenes')
            self._report(f'This holds {len(scenes)} scenes. Split opens each on its own (or saves them all).',
                         C.warning)
            self.steps_view.configure(text='')
            return None
        scene = scenes[0]
        checked, errors = scene_problems(scene)
        if errors:
            text = errors[0] if len(errors) == 1 else f'{len(errors)} problems:\n' + '\n'.join(
                f'- {e}' for e in errors[:15])
            self._report(f'✕ {text}', C.danger, text)
            self._show_steps(scene)
            return None
        self._show_steps(scene)
        problems = []
        settings = self.app.settings
        known = set(self.app.hub.all_outputs())
        for output in sorted(checked['outputs'], key=lambda o: o.public):
            if output not in known:
                problems.append(f'{output.public} is not one of your outputs')
            elif not settings.external_allowed(output.settings_key):
                problems.append(f'{output.public} needs “Allow external control”')
        for address in sorted(checked['sensors']):
            if address not in self.app.ble_manager.devices:
                problems.append(f'sensor {address} is not paired')
        tidy = notes + ([f'{checked["reshaped"]} steps written in another shape'] if checked['reshaped'] else [])
        tidy_text = f' ({"; ".join(tidy)}; Save writes it as clean JSON)' if tidy else ''
        if problems:
            self._report('⚠ Valid, but it will not start yet: ' + '; '.join(problems) + tidy_text, C.warning,
                         'Valid, but it will not start: ' + '; '.join(problems))
        else:
            self._report(f'✓ {checked["name"]} · {len(checked["steps"])} steps · ready to play{tidy_text}',
                         C.success)
        return scene

    def copy_error(self):
        """The problem as a message for the AI that wrote the scene (paste it back into that chat)."""
        if not self._problem:
            return
        self.app.copy_text('The bridge\'s scene editor did not accept the scene:\n\n' + self._problem
                           + '\n\nFix it and answer with the corrected scene JSON only. Each step is one flat '
                             'object with "do", e.g. {"do": "set", "output": "<output id>", "level": 30}.',
                           'Scene problem for the AI')

    def paste_answer(self):
        """Read an AI's answer from the clipboard: one scene opens cleaned up, several as a list."""
        try:
            text = self.app.root.clipboard_get()
        except tk.TclError:
            self._report('✕ The clipboard holds no text: copy the AI\'s answer first.', C.danger)
            return
        try:
            scenes, _notes = parse_scenes_text(text)
        except SceneError:
            scenes = None
        if scenes and len(scenes) > 1:
            self.ai_scenes = [clean_scene(s) for s in scenes]
            self.show_ai_scenes(self.ai_scenes, pasted=True)
            return
        if scenes:
            self._load(self._file_name_for(scenes[0], set(list_scene_files())),
                       json.dumps(clean_scene(scenes[0]), indent=2, ensure_ascii=False))
            return
        self.text.delete('1.0', 'end')                  # as pasted, so the error's line numbers match
        self.text.insert('1.0', text)
        self.validate()

    def split(self):
        if self._pasted_scenes:
            self.ai_scenes = [clean_scene(s) for s in self._pasted_scenes]
            self.show_ai_scenes(self.ai_scenes, pasted=True)

    def _show_steps(self, scene: dict | None):
        from ...hub.scene_ai import describe_steps
        if not scene or not isinstance(scene.get('steps'), list):
            self.steps_view.configure(text='')
            return
        names = {o['id']: o['name'] for o in self.app.hub.describe_outputs()}
        lines = describe_steps(scene, names)
        more = len(lines) - 60
        self.steps_view.configure(text='\n'.join(lines[:60]) + (f'\n… and {more} more steps' if more > 0 else ''))

    def _load(self, name: str, text: str):
        self.file_name.set(name)
        self.text.delete('1.0', 'end')
        self.text.insert('1.0', text)
        self.ids.configure(values=self._id_choices())
        self.validate()

    def new(self):
        existing = set(list_scene_files())
        name = next(f'new-scene-{n}' for n in range(1, 1000) if f'new-scene-{n}' not in existing)
        self._load(name, NEW_SCENE)

    def edit(self, name: str):
        try:
            self._load(name, read_scene_text(name))
        except (SceneError, OSError) as exc:
            self.app.set_error(f'Could not open {name}: {exc}')

    def duplicate(self, name: str):
        try:
            text = read_scene_text(name)
        except (SceneError, OSError) as exc:
            self.app.set_error(f'Could not open {name}: {exc}')
            return
        existing = set(list_scene_files())
        copy = next(f'{name} copy{"" if n == 1 else f" {n}"}' for n in range(1, 1000)
                    if f'{name} copy{"" if n == 1 else f" {n}"}' not in existing)
        self._load(copy, text)

    def delete(self, name: str):
        if not messagebox.askyesno('Delete scene', f'Delete the scene file “{name}”?'):
            return
        try:
            delete_scene_file(name)
            self.app.log(f'Scene file "{name}" deleted', source='scene')
        except (SceneError, OSError) as exc:
            self.app.set_error(f'Could not delete {name}: {exc}')
        self.refresh()

    def save(self) -> bool:
        name = self.file_name.get().strip()
        try:
            path = save_scene_file(name, self.text.get('1.0', 'end').rstrip() + '\n')
        except (SceneError, OSError) as exc:
            self.app.set_error(f'Scene not saved: {exc}')
            self.validate()
            return False
        self.app.clear_error()
        self.app.log(f'Scene saved: {path.name}', source='scene')
        self.refresh()
        self.validate()
        return True

    def save_and_play(self):
        if self.save():
            self.app.play_scene_file(self.file_name.get().strip())

    def insert_step(self):
        template = STEP_TEMPLATES.get(self.step_choice.get())
        if template:
            self.text.insert('insert', template + ',\n')
            self._schedule_check()
        self.step_choice.set('')

    def insert_id(self):
        value = self.id_choice.get()
        if value:
            self.text.insert('insert', value)
            self._schedule_check()
        self.id_choice.set('')

    def refresh_status(self):
        status = self.app.scene_status()
        if status.get('playing'):
            self.chip.set('Playing', 'ok')
            self.now.configure(text=f'{status["name"]} — step {status["step"]} of {status["steps"]}'
                                    f' ({status.get("doing") or "…"})')
        else:
            self.chip.set('Stopped', 'off')
            self.now.configure(text='Nothing is playing.')

    def send_signal(self):
        name = self.signal.get().strip()
        if name:
            self.app.signal_scene(name)
            self.app.log(f'Signal "{name}" sent to the scene', source='scene')

    def open_folder(self):
        folder = scenes_directory()
        try:
            folder.mkdir(parents=True, exist_ok=True)
            if sys.platform == 'win32':
                os.startfile(str(folder))
            elif sys.platform == 'darwin':
                subprocess.Popen(['open', str(folder)])
            else:
                subprocess.Popen(['xdg-open', str(folder)])
        except Exception:
            messagebox.showinfo('Scenes folder', f'Open this folder manually:\n{folder}')

    def add_examples(self):
        folder = scenes_directory()
        folder.mkdir(parents=True, exist_ok=True)
        added = []
        for name, scene in EXAMPLES.items():
            path = folder / f'{name}.json'
            if not path.exists():
                path.write_text(json.dumps(scene, indent=2), encoding='utf-8')
                added.append(name)
        self.app.log(f'Example scenes added: {", ".join(added)}' if added else 'Example scenes already exist',
                     source='scene')
        self.refresh()
