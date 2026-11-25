"""Waveforms page: per-device, per-channel envelope editors (A and B side by side)."""
from __future__ import annotations

import json
import tkinter as tk
from pathlib import Path
from tkinter import ttk, filedialog, messagebox

from ...dglab_audio import import_audio_file
from ...dglab_output import OPOSSUM, COYOTE3
from ...dglab_patterns import (ChannelProfile, PATTERNS, INTERPOLATIONS, move_custom_point,
                               add_custom_point, remove_custom_point, make_editable, replace_pattern)
from ...dglab_virtual import VIRTUAL_MODELS, dg_virtual_address
from ..theme import C, F, S
from ..widgets import Card, Chip, Dot, Switch, DraggableValue, Tooltip, Collapsible
from ..waveform import WaveformEditor
from .base import Page, responsive, wrap_label, link
from .dashboard import SESSION_TEXT

FIELD_BOUNDS = {'amplitude': (0, 100, 1), 'period': (.2, 10, .1), 'frequency': (10, 240, 1), 'strength': (0, 200, 1)}
FIELD_HELP = {
    'amplitude': 'Peak of the 25 ms envelope (0–100 %). Scales the whole curve.',
    'period': 'Length of one pattern repeat in seconds (0.2–10). Audio clips use their own length.',
    'frequency': 'Coyote 3.0 pulse frequency code written into every frame (10–240), as defined by the '
                 'DG-LAB V3 protocol. Independent of the envelope shape.',
    'strength': 'Coyote channel strength used at Intiface 100 % (device units 0–200). Lower Intiface levels '
                'scale linearly. The controller\'s own soft limit still applies.',
    'interpolation': 'How the curve moves between points: Step holds each value, Linear ramps, Sine eases.',
}


class ChannelEditor:
    def __init__(self, page, parent, address: str, device, channel: str):
        self.page, self.app = page, page.app
        self.address, self.device, self.channel = address, device, channel
        app = self.app
        profile = app.profile(address, channel)
        self.audio = (profile.audio_data, profile.audio_name)
        model = VIRTUAL_MODELS[device.kind][channel][1]
        self.card = Card(parent, f'Channel {channel}',
                         f'Intiface: Lovense {model} · {dg_virtual_address(address, channel)}')
        self.chip = Chip(self.card.actions)
        self.chip.pack(side='left', padx=(0, S(10)))
        self.exposed = tk.BooleanVar(value=app.settings.dglab_enabled.get(address, {}).get(channel, False))
        Switch(self.card.actions, self.exposed,
               command=lambda: app.set_dg_exposed(address, channel, self.exposed.get())).pack(side='left')
        ttk.Label(self.card.actions, text='Expose', style='Card.TLabel').pack(side='left', padx=(S(6), 0))
        body = self.card.body

        status = ttk.Frame(body, style='Card.TFrame')
        status.pack(fill='x', pady=(0, S(8)))
        self.status_dot = Dot(status)
        self.status_dot.pack(side='left', padx=(0, S(7)))
        self.status = ttk.Label(status, text='', style='Small.Card.TLabel')
        self.status.pack(side='left', fill='x', expand=True)
        self.status.bind('<Configure>', lambda e: self.status.configure(wraplength=max(S(150), e.width)))

        self.graph = WaveformEditor(body, height=150, on_edit=self.graph_edit)
        self.graph.pack(fill='x')
        self.caption = ttk.Label(body, text='', style='Faint.Card.TLabel')
        self.caption.pack(anchor='w', pady=(S(4), S(8)))

        self.vars = {'pattern': tk.StringVar(value=profile.pattern),
                     'interpolation': tk.StringVar(value=profile.interpolation),
                     'amplitude': tk.StringVar(value=str(profile.amplitude)),
                     'period': tk.StringVar(value=f'{profile.period:g}'),
                     'frequency': tk.StringVar(value=str(profile.frequency)),
                     'strength': tk.StringVar(value=str(profile.strength)),
                     'custom': tk.StringVar(value=profile.custom)}
        grid = ttk.Frame(body, style='Card.TFrame')
        grid.pack(fill='x')
        for col in (0, 1):
            grid.columnconfigure(col, weight=1, uniform='f')

        def cell(row, col, label, help_text=None):
            box = ttk.Frame(grid, style='Card.TFrame')
            box.grid(row=row, column=col, sticky='w', pady=S(4), padx=(0, S(10)))
            name = ttk.Label(box, text=label, style='Small.Card.TLabel')
            name.pack(anchor='w')
            if help_text:
                Tooltip(name, help_text)
            return box

        box = cell(0, 0, 'Pattern')
        self.pattern_combo = ttk.Combobox(box, textvariable=self.vars['pattern'], state='readonly', width=13)
        self.pattern_combo.pack(anchor='w')
        self.pattern_combo.bind('<<ComboboxSelected>>', lambda e: self.select_pattern())
        box = cell(0, 1, 'Between points', FIELD_HELP['interpolation'])
        combo = ttk.Combobox(box, textvariable=self.vars['interpolation'], values=INTERPOLATIONS,
                             state='readonly', width=10)
        combo.pack(anchor='w')
        combo.bind('<<ComboboxSelected>>', lambda e: self.select_interpolation())
        fields = [('amplitude', 'Amplitude', '%'), ('period', 'Cycle', 's')]
        if device.kind == COYOTE3:
            fields += [('frequency', 'Pulse frequency', ''), ('strength', 'Strength at 100 %', '')]
        for index, (key, label, unit) in enumerate(fields):
            box = cell(1 + index // 2, index % 2, label, FIELD_HELP[key])
            low, high, step = FIELD_BOUNDS[key]
            DraggableValue(box, self.vars[key], low, high, step, onchange=self.changed, width=6,
                           unit=unit).pack(anchor='w')

        actions = ttk.Frame(body, style='Card.TFrame')
        actions.pack(fill='x', pady=(S(10), 0))
        for text, command in (('Import audio…', self.import_audio), ('Import JSON…', self.import_json),
                              ('Export JSON…', self.export_json)):
            ttk.Button(actions, text=text, style='Small.TButton', command=command).pack(side='left', padx=(0, S(6)))
        raw = Collapsible(body, 'Edit points as text')
        raw.pack(fill='x', pady=(S(10), 0))
        entry = ttk.Entry(raw.body, textvariable=self.vars['custom'])
        entry.pack(fill='x')
        entry.bind('<KeyRelease>', lambda e: self.changed())
        wrap_label(raw.body, '2–32 comma-separated values from 0 to 100, evenly spaced over one cycle. '
                             'Editing here switches the pattern to Custom.', style='Faint.Card.TLabel', fill='x',
                   pady=(S(4), 0))
        self.raw_entry = entry
        self.load(profile)
        self.refresh_live()

    # ------------------------------------------------------------------ model
    def parse(self) -> ChannelProfile:
        v = self.vars
        profile = ChannelProfile(
            pattern=v['pattern'].get(), amplitude=int(float(v['amplitude'].get().replace(',', '.'))),
            period=float(v['period'].get().replace(',', '.')), frequency=int(float(v['frequency'].get())),
            strength=int(float(v['strength'].get())), custom=v['custom'].get().strip(),
            interpolation=v['interpolation'].get(), audio_data=self.audio[0], audio_name=self.audio[1])
        profile.validate()
        return profile

    def load(self, profile: ChannelProfile):
        self.audio = (profile.audio_data, profile.audio_name)
        for key in ('pattern', 'interpolation', 'custom'):
            if self.vars[key].get() != str(getattr(profile, key)):
                self.vars[key].set(str(getattr(profile, key)))
        for key in ('amplitude', 'frequency', 'strength'):
            if self.vars[key].get() != str(getattr(profile, key)):
                self.vars[key].set(str(getattr(profile, key)))
        if self.vars['period'].get() != f'{profile.period:g}':
            self.vars['period'].set(f'{profile.period:g}')
        self.pattern_combo.configure(values=[p for p in PATTERNS if p != 'Audio Clip' or self.audio[0]])
        self.redraw(profile)

    def redraw(self, profile: ChannelProfile):
        self.graph.set_profile(profile)
        if profile.pattern == 'Audio Clip':
            self.caption.configure(text=f'Audio: {profile.audio_name} · {profile.duration_seconds():g}s in 25 ms '
                                        'slots · loops while the Intiface level is above 0 · not editable as points')
        else:
            self.caption.configure(text='Drag the orange dots to shape the curve · double-click adds a point · '
                                        'right-click removes one. Presets become Custom when edited.')

    def changed(self):
        try:
            profile = self.parse()
        except (ValueError, TypeError):
            return  # half-typed value: keep it local until it is valid
        self.redraw(profile)
        self.app.stage_profile(self.address, self.channel, profile, source=self)

    def select_pattern(self):
        try:
            current = self.parse()
        except (ValueError, TypeError):
            current = self.app.profile(self.address, self.channel)
        try:
            profile = replace_pattern(current, self.vars['pattern'].get())
        except ValueError as exc:
            self.app.set_error(str(exc))
            self.vars['pattern'].set(current.pattern)
            return
        self.vars['interpolation'].set(profile.interpolation)
        self.changed()

    def select_interpolation(self):
        if self.vars['pattern'].get() == 'Audio Clip':
            return
        if self.vars['pattern'].get() != 'Custom':
            try:
                profile = make_editable(self.parse())
            except (TypeError, ValueError):
                return
            interpolation = self.vars['interpolation'].get()
            self.vars['custom'].set(profile.custom)
            self.vars['pattern'].set('Custom')
            self.vars['interpolation'].set(interpolation)
        self.changed()

    def graph_edit(self, action, index, value):
        if self.vars['pattern'].get() == 'Audio Clip' or action == 'up':
            return
        try:
            profile = self.parse()
        except (TypeError, ValueError):
            return
        if profile.pattern != 'Custom':
            profile = make_editable(profile)
            self.vars['custom'].set(profile.custom)
            self.vars['interpolation'].set(profile.interpolation)
            self.vars['pattern'].set('Custom')
        values = profile.custom_values()
        try:
            if action in ('down', 'move'):
                values = move_custom_point(values, min(index, len(values) - 1), value)
            elif action == 'insert':
                values = add_custom_point(values, index, value)
            elif action == 'remove':
                values = remove_custom_point(values, min(index, len(values) - 1))
        except (ValueError, IndexError):
            return
        self.vars['custom'].set(','.join(str(v) for v in values))
        self.changed()

    # ------------------------------------------------------------------ files
    def import_audio(self):
        filename = filedialog.askopenfilename(parent=self.app.root, title='Import audio as an intensity envelope',
                                              filetypes=[('Audio', '*.mp3 *.wav *.flac *.ogg'), ('All files', '*.*')])
        if not filename:
            return
        try:
            base = self.parse()
        except (ValueError, TypeError):
            base = self.app.profile(self.address, self.channel)
        try:
            profile = import_audio_file(filename, base)
        except Exception as exc:
            messagebox.showerror('Audio import failed', str(exc))
            return
        self.load(profile)
        self.app.log(f'{self.device.label} channel {self.channel}: imported {profile.audio_name} '
                     f'({profile.duration_seconds():g}s, {len(profile.audio_values())} samples)', source='dglab')
        self.app.stage_profile(self.address, self.channel, profile, source=self, immediate=True)

    def import_json(self):
        filename = filedialog.askopenfilename(parent=self.app.root, title='Import DG-LAB envelope',
                                              filetypes=[('Bridge envelope', '*.json')])
        if not filename:
            return
        try:
            payload = json.loads(Path(filename).read_text(encoding='utf-8'))
            if payload.get('format') != 'pishock-dglab-envelope-v1':
                raise ValueError('Only the bridge\'s own JSON envelope format is supported')
            profile = ChannelProfile.parse(payload['profile'])
        except (ValueError, KeyError, TypeError, OSError, AttributeError) as exc:
            messagebox.showerror('Import failed', str(exc))
            return
        self.load(profile)
        self.app.stage_profile(self.address, self.channel, profile, source=self, immediate=True)

    def export_json(self):
        try:
            profile = self.parse()
        except (ValueError, TypeError) as exc:
            messagebox.showerror('Invalid pattern', str(exc))
            return
        filename = filedialog.asksaveasfilename(parent=self.app.root, title='Export DG-LAB envelope',
                                                defaultextension='.json', filetypes=[('Bridge envelope', '*.json')])
        if filename:
            try:
                Path(filename).write_text(json.dumps({'format': 'pishock-dglab-envelope-v1',
                                                      'profile': profile.serialize()}, indent=2), encoding='utf-8')
            except OSError as exc:
                messagebox.showerror('Export failed', str(exc))

    # ------------------------------------------------------------------ live
    def refresh_live(self):
        app = self.app
        self.exposed.set(app.settings.dglab_enabled.get(self.address, {}).get(self.channel, False))
        text, kind = app.channel_status(self.address, self.channel)
        self.status.configure(text=text)
        self.status_dot.set(kind)
        if not self.exposed.get():
            self.chip.set('Hidden', 'off')
        else:
            label, ikind = SESSION_TEXT.get(app.dg_intiface.get((self.address, self.channel), ''), ('Not linked', 'off'))
            self.chip.set(label, ikind)

    def refresh_playhead(self):
        frame = self.app.dg_frame.get(self.address)
        level = frame[self.channel]['level'] if frame else 0
        self.graph.set_playhead(self.app.playhead(self.address, self.channel), level)


class WaveformsPage(Page):
    def build(self):
        app = self.app
        self.editors: dict[str, ChannelEditor] = {}
        self.selector = ttk.Frame(self.body)
        self.selector.pack(fill='x', pady=(0, S(12)))
        self.content = ttk.Frame(self.body)
        self.content.pack(fill='x')
        wrap_label(self.body, 'The graph shows the 25 ms intensity envelope written to the controller — not the '
                              'electrical carrier. Changes apply automatically after a short pause. “Streaming” means '
                              'Bluetooth writes succeed; it does not measure what the hardware outputs.',
                   style='Sub.TLabel', fill='x', pady=(S(12), 0))
        app.on('dg-devices', self.rebuild)
        app.on('dg-live', self.refresh_live)
        app.on('dg-exposure', lambda a, c: self.refresh_live())
        app.on('dg-profile', self.on_profile)
        app.on('playhead', self.refresh_playheads)
        self.rebuild()

    def rebuild(self):
        app = self.app
        for child in self.selector.winfo_children() + self.content.winfo_children():
            child.destroy()
        self.editors.clear()
        devices = {a: d for a, d in app.ble_manager.devices.items() if d.kind in (OPOSSUM, COYOTE3)}
        if not devices:
            card = Card(self.content, 'No controller to edit yet',
                        'Pair an Opossum or Coyote 3.0 controller; each of its two channels gets its own waveform.')
            card.pack(fill='x')
            link(card.body, 'Go to DG-LAB devices →', lambda: app.show_page('dglab')).pack(anchor='w')
            return
        if app.dg_selected not in devices:
            app.dg_selected = next(iter(devices))
        if len(devices) > 1:
            for address, device in devices.items():
                selected = address == app.dg_selected
                tab = tk.Label(self.selector, text=device.label, font=F.bold if selected else F.base,
                               bg=C.surface if selected else C.bg, fg=C.text if selected else C.muted,
                               padx=S(14), pady=S(6), cursor='hand2', highlightthickness=1,
                               highlightbackground=C.accent if selected else C.border)
                tab.pack(side='left', padx=(0, S(6)))
                tab.bind('<Button-1>', lambda e, a=address: self.select(a))
        device = devices[app.dg_selected]
        head = ttk.Frame(self.selector)
        head.pack(side='right')
        ttk.Label(head, text=f'{device.label} · {device.kind}', style='Sub.TLabel').pack(side='right')
        host = ttk.Frame(self.content)
        host.pack(fill='x')
        cards = []
        for channel in ('A', 'B'):
            editor = ChannelEditor(self, host, app.dg_selected, device, channel)
            self.editors[channel] = editor
            cards.append(editor.card)
        responsive(host, cards, 900, pad=7)

    def select(self, address):
        self.app.dg_selected = address
        self.rebuild()

    def on_profile(self, address, channel, source):
        editor = self.editors.get(channel)
        if editor and editor.address == address and source is not editor:
            editor.load(self.app.profile(address, channel))

    def refresh_live(self):
        for editor in self.editors.values():
            editor.refresh_live()

    def refresh_playheads(self):
        if not self.frame.winfo_ismapped():
            return
        for editor in self.editors.values():
            editor.refresh_playhead()
