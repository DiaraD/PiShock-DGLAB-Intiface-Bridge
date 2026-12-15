"""Scenes page: play, stop and signal scene files from the scenes folder."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tkinter as tk
from tkinter import ttk, messagebox

from ...hub.scenes import SceneError, list_scene_files, load_scene_file, scenes_directory, validate_scene
from ..theme import C, F, S
from ..widgets import Card, Chip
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

        help_card = Card(self.body, 'Writing scenes')
        help_card.pack(fill='x')
        for line in (
                'set {output, level 0–100} · ramp {output, to, seconds, from?} · pulse {output, intensity, seconds}',
                'pattern {output, pattern} (DG-LAB waveform, null = back to saved) · release {output | "all"}',
                'wait {seconds} or {min, max} · wait_for {event: press | release | motion | still | signal, '
                'timeout?, else: label}',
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
            tk.Label(row, text=name, bg=C.surface, fg=C.text, font=F.bold, anchor='w').pack(
                side='left', padx=(S(10), 0))
            tk.Label(row, text=detail, bg=C.surface, fg=colour, font=F.small, anchor='w').pack(
                side='left', padx=(S(10), 0))
        self.refresh_status()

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
