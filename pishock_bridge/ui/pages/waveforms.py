"""Waveforms page, laid out like the DG-LAB app: channel dials, A/B tabs, a
library of waveform tiles, and an editor for the selected channel."""
from __future__ import annotations

import json
import time
import tkinter as tk
from dataclasses import replace
from pathlib import Path
from tkinter import ttk, filedialog, messagebox

from ...dglab_audio import import_audio_file
from ...dglab_output import OPOSSUM, COYOTE3, COYOTES
from ...dglab_patterns import (ChannelProfile, BASIC_PATTERNS, OFFICIAL, MAX_STEPS, official_for,
                               make_editable, replace_pattern, resize_steps, pattern_label)
from ...dglab_virtual import VIRTUAL_MODELS, dg_virtual_address
from ..theme import C, F, S
from ..widgets import Card, Chip, Switch, Stepper, RoundButton, Segmented, Collapsible, Tooltip
from ..waveform import PatternTile, WavePreview, StepEditor
from .base import Page, responsive, wrap_label, link, SESSION_TEXT, FAMILY, channel_options

HELP = {
    'amplitude': 'Scales the whole waveform (0–100 %). The Intiface level is applied separately as the channel strength.',
    'period': 'Length of one loop for basic shapes and Custom (0.2–10 s). DG-LAB waveforms play at their own speed.',
    'frequency': 'Coyote 3.0 frequency code written into every 25 ms slot (10–240), as defined by the DG-LAB V3 '
                 'protocol. DG-LAB waveforms and Custom steps with their own frequencies override it.',
    'strength': 'Coyote channel strength at Intiface 100 % (device units 0–200). Lower levels scale linearly. '
                'The controller\'s own soft limit still applies.',
}


class ChannelDial(tk.Frame):
    """DG-LAB style ring: live strength in the middle, −/+ for the maximum."""
    def __init__(self, page, parent, address, device, channel):
        super().__init__(parent, bg=C.surface)
        self.page, self.app = page, page.app
        self.address, self.device, self.channel = address, device, channel
        self.coyote = device.kind in COYOTES
        self.canvas = tk.Canvas(self, width=S(200), height=S(168), bg=C.surface, highlightthickness=0, bd=0,
                                cursor='hand2')
        self.canvas.pack()
        self.canvas.bind('<Button-1>', lambda e: page.select_channel(channel))
        row = tk.Frame(self, bg=C.surface)
        row.pack(pady=(S(2), S(6)))
        self.minus = RoundButton(row, '−', lambda: self.adjust(-1), size=36)
        self.minus.pack(side='left', padx=S(10))
        tk.Label(row, text='Strength at 100 %' if self.coyote else 'Amplitude', bg=C.surface, fg=C.faint,
                 font=F.tiny).pack(side='left')
        self.plus = RoundButton(row, '+', lambda: self.adjust(1), size=36)
        self.plus.pack(side='left', padx=S(10))
        line = tk.Frame(self, bg=C.surface)
        line.pack()
        self.exposed = tk.BooleanVar(value=self.app.settings.dglab_enabled.get(address, {}).get(channel, False))
        Switch(line, self.exposed, command=lambda: self.app.set_dg_exposed(address, channel, self.exposed.get())
               ).pack(side='left')
        tk.Label(line, text='Expose', bg=C.surface, fg=C.text, font=F.small).pack(side='left', padx=(S(6), S(10)))
        self.chip = Chip(line)
        self.chip.pack(side='left')
        self.status = tk.Label(self, text='', bg=C.surface, fg=C.muted, font=F.tiny, wraplength=S(240),
                               justify='center')
        self.status.pack(pady=(S(6), 0))
        self.refresh()

    def adjust(self, direction: int):
        profile = self.app.profile(self.address, self.channel)
        if self.coyote:
            new = replace(profile, strength=max(0, min(200, profile.strength + direction)))
        else:
            new = replace(profile, amplitude=max(0, min(100, profile.amplitude + 5 * direction)))
        if new != profile:
            self.app.stage_profile(self.address, self.channel, new, source=self)
            self.draw()

    def draw(self):
        c = self.canvas
        c.delete('all')
        app = self.app
        profile = app.profile(self.address, self.channel)
        frame = app.dg_frame.get(self.address)
        fresh = frame and time.monotonic() - app.dg_frame_time.get(self.address, 0) <= 2
        level = frame[self.channel]['level'] if fresh else 0
        selected = self.page.channel == self.channel
        cx, cy, r = S(100), S(86), S(66)
        width = S(9)
        c.create_arc(cx - r, cy - r, cx + r, cy + r, start=-60, extent=300, style='arc',
                     outline=C.surface3, width=width)
        if level:
            c.create_arc(cx - r, cy - r, cx + r, cy + r, start=240, extent=-300 * level / 100, style='arc',
                         outline=C.accent, width=width)
        if self.coyote:
            big = round(level / 100 * profile.strength)
            sub = f'{self.channel} · max {profile.strength}'
        else:
            big = level
            sub = f'{self.channel} · amp {profile.amplitude}%'
        c.create_text(cx, cy - S(6), text=str(big), fill=C.accent if big else C.muted, font=F.display)
        c.create_text(cx, cy + S(28), text=sub, fill=C.text, font=F.small)
        c.create_text(cx, cy + S(46), text=f'input {level}%', fill=C.faint, font=F.tiny)
        if selected:
            c.create_text(cx, S(8), text='▼ editing', fill=C.accent, font=F.tiny)

    def refresh(self):
        app = self.app
        self.exposed.set(app.settings.dglab_enabled.get(self.address, {}).get(self.channel, False))
        text, kind = app.channel_status(self.address, self.channel)
        self.status.configure(text=text, fg=C.state(kind) if kind in ('error', 'warn') else C.muted)
        if not self.exposed.get():
            self.chip.set('Hidden', 'off')
        else:
            label, ikind = SESSION_TEXT.get(app.dg_intiface.get((self.address, self.channel), ''), ('Not linked', 'off'))
            self.chip.set(label, ikind)
        self.draw()


class WaveformsPage(Page):
    def build(self):
        app = self.app
        self.channel = getattr(app, 'dg_channel', 'A')
        self.dials: dict[str, ChannelDial] = {}
        self.tiles: dict[str, PatternTile] = {}
        self.editor_family = None
        self.selector = ttk.Frame(self.body)
        self.selector.pack(fill='x', pady=(0, S(12)))
        self.content = ttk.Frame(self.body)
        self.content.pack(fill='x')
        app.on('dg-devices', self.rebuild)
        app.on('dg-live', self.refresh_live)
        app.on('dg-exposure', lambda a, c: self.refresh_live())
        app.on('dg-profile', self.on_profile)
        app.on('playhead', self.refresh_playheads)
        app.on('models', lambda: self.rebuild())
        self.rebuild()

    # ------------------------------------------------------------------ structure
    def devices(self):
        return {a: d for a, d in self.app.ble_manager.devices.items() if d.kind in FAMILY}

    def rebuild(self):
        app = self.app
        for child in self.selector.winfo_children() + self.content.winfo_children():
            child.destroy()
        self.dials.clear()
        self.tiles.clear()
        self.editor_family = None
        devices = self.devices()
        if not devices:
            card = Card(self.content, 'No controller to edit yet',
                        'Pair an Opossum or Coyote 3.0; each of its two channels gets its own waveform.')
            card.pack(fill='x')
            link(card.body, 'Go to DG-LAB devices →', lambda: app.show_page('dglab')).pack(anchor='w')
            return
        if app.dg_selected not in devices:
            app.dg_selected = next(iter(devices))
        self.address = app.dg_selected
        self.device = devices[self.address]
        if len(devices) > 1:
            Segmented(self.selector, [(a, d.label) for a, d in devices.items()], self.address,
                      self.select_device).pack(side='left')
        ttk.Label(self.selector, text=f'{self.device.label} · {self.device.kind}', style='Sub.TLabel').pack(side='right')

        dials = Card(self.content)
        dials.pack(fill='x')
        host = tk.Frame(dials.body, bg=C.surface)
        host.pack(fill='x')
        items = []
        for channel in ('A', 'B'):
            dial = ChannelDial(self, host, self.address, self.device, channel)
            self.dials[channel] = dial
            items.append(dial)
        responsive(host, items, 560, pad=8)

        self.tabs = Segmented(self.content, [('A', 'Channel A'), ('B', 'Channel B')], self.channel,
                              self.select_channel, big=True)
        self.tabs.pack(fill='x', pady=(S(14), S(10)))

        self.library = Card(self.content, 'Waveforms')
        self.library.pack(fill='x')
        self.editor_card = Card(self.content, 'Editor')
        self.gap(self.content, 14)
        self.editor_card.pack(fill='x')
        self.build_library()
        self.build_editor()
        wrap_label(self.content, 'Graphs show the 25 ms intensity slots written to the controller (and, for Coyote, '
                                 'the frequency codes) — not the electrical signal. Changes apply automatically after '
                                 'a short pause. “Streaming” means Bluetooth writes succeed, not what the hardware did.',
                   style='Sub.TLabel', fill='x', pady=(S(12), 0))

    def select_device(self, address):
        self.app.dg_selected = address
        self.rebuild()

    def select_channel(self, channel):
        if channel == self.channel:
            return
        self.channel = channel
        self.app.dg_channel = channel
        self.tabs.select(channel, notify=False)
        for dial in self.dials.values():
            dial.draw()
        self.refresh_tiles()
        self.build_editor()

    def profile(self) -> ChannelProfile:
        return self.app.profile(self.address, self.channel)

    # ------------------------------------------------------------------ library
    def section(self, parent, text):
        row = tk.Frame(parent, bg=C.surface)
        row.pack(fill='x', pady=(S(10), S(6)))
        tk.Frame(row, bg=C.border, height=1).pack(side='left', fill='x', expand=True)
        tk.Label(row, text=text, bg=C.surface, fg=C.text, font=F.small, padx=S(12)).pack(side='left')
        tk.Frame(row, bg=C.border, height=1).pack(side='left', fill='x', expand=True)

    def tile_grid(self, parent, specs):
        """Responsive grid of PatternTiles built from (key, name, subtitle, command, kwargs)."""
        grid = tk.Frame(parent, bg=C.surface)
        grid.pack(fill='x')
        tiles = []
        for key, name, subtitle, command, kwargs in specs:
            tile = PatternTile(grid, key, name, subtitle, command, **kwargs)
            tiles.append(tile)
            if not key.startswith('#'):
                self.tiles[key] = tile
        state = {'cols': None}

        def layout(_event=None):
            width = grid.winfo_width()
            cols = max(3, int((width if width > 1 else S(900)) // S(PatternTile.W + 6)))
            if cols == state['cols']:
                return
            state['cols'] = cols
            for index, tile in enumerate(tiles):
                tile.grid(row=index // cols, column=index % cols, padx=S(3), pady=S(3))
            for col in range(cols):
                grid.columnconfigure(col, weight=1, uniform='tiles')

        grid.bind('<Configure>', layout, add='+')
        layout()
        return grid

    def build_library(self):
        body = self.library.body
        for child in body.winfo_children():
            child.destroy()
        self.tiles.clear()
        profile = self.profile()
        family = FAMILY[self.device.kind]
        official = official_for(family)
        if official:
            self.section(body, 'DG-LAB classics' if family == 'coyote' else 'DG-LAB Opossum waveforms')
            self.tile_grid(body, [(w.key, w.name, w.name_cn, self.choose,
                                   {'profile': ChannelProfile(pattern=w.key)}) for w in official])
        self.section(body, 'Basic shapes')
        self.tile_grid(body, [(name, name, '', self.choose,
                               {'profile': replace_pattern(ChannelProfile(), name)}) for name in BASIC_PATTERNS])
        self.section(body, 'My waveforms')
        specs = [('Custom', 'Custom', f'{len(profile.custom_values())} steps', self.choose,
                  {'profile': replace(profile, pattern='Custom', amplitude=100)})]
        if profile.audio_data:
            specs.append(('Audio Clip', 'Audio clip', profile.audio_name[:14], self.choose,
                          {'profile': replace(profile, pattern='Audio Clip', amplitude=100)}))
        specs += [('#audio', 'Import audio', 'MP3 · WAV', self.action, {'symbol': '♪'}),
                  ('#import', 'Import JSON', '', self.action, {'symbol': '⇩'}),
                  ('#export', 'Export JSON', '', self.action, {'symbol': '⇧'})]
        self.tile_grid(body, specs)
        self.refresh_tiles()

    def refresh_tiles(self):
        current = self.profile().pattern
        for key, tile in self.tiles.items():
            tile.set_selected(key == current)

    def choose(self, key):
        try:
            profile = replace_pattern(self.profile(), key)
        except ValueError as exc:
            self.app.set_error(f'Waveform not applied: {exc}')
            return
        self.app.stage_profile(self.address, self.channel, profile, source=self, immediate=True)
        self.refresh_tiles()
        self.build_editor()

    def action(self, key):
        {'#audio': self.import_audio, '#import': self.import_json, '#export': self.export_json}[key]()

    # ------------------------------------------------------------------ editor
    def build_editor(self):
        profile = self.profile()
        card = self.editor_card
        for child in card.body.winfo_children() + card.actions.winfo_children():
            child.destroy()
        coyote = self.device.kind in COYOTES
        wave = OFFICIAL.get(profile.pattern)
        name = (f'{wave.name}  {wave.name_cn}' if wave else
                'Audio clip' if profile.pattern == 'Audio Clip' else profile.pattern)
        card.title_label.configure(text=f'Channel {self.channel} · {name}')
        self.editor_family = 'custom' if profile.pattern == 'Custom' else 'other'
        body = card.body
        self.vars = {'amplitude': tk.StringVar(value=str(profile.amplitude)),
                     'period': tk.StringVar(value=f'{profile.period:g}'),
                     'frequency': tk.StringVar(value=str(profile.frequency)),
                     'strength': tk.StringVar(value=str(profile.strength)),
                     'steps': tk.StringVar(value=str(len(profile.custom_values()))),
                     'custom': tk.StringVar(value=profile.custom),
                     'custom_freq': tk.StringVar(value=profile.custom_freq)}
        self.preview = WavePreview(body, height=130)
        self.preview.pack(fill='x')
        self.preview.set_profile(profile, show_freq=coyote and profile.has_own_frequencies())
        self.caption = ttk.Label(body, text='', style='Faint.Card.TLabel')
        self.caption.pack(anchor='w', pady=(S(4), S(10)))

        controls = tk.Frame(body, bg=C.surface)
        controls.pack(fill='x')
        self.steppers = {}

        def control(key, label, low, high, step, unit='', fmt=None):
            box = tk.Frame(controls, bg=C.surface)
            box.pack(side='left', padx=(0, S(22)), pady=S(4))
            name_label = tk.Label(box, text=label, bg=C.surface, fg=C.muted, font=F.small)
            name_label.pack(anchor='w')
            Tooltip(name_label, HELP.get(key, ''))
            stepper = Stepper(box, self.vars[key], low, high, step, onchange=lambda k=key: self.field_changed(k),
                              unit=unit, fmt=fmt)
            stepper.pack(anchor='w', pady=(S(2), 0))
            self.steppers[key] = stepper
            return stepper

        control('amplitude', 'Amplitude', 0, 100, 5, '%')
        if profile.pattern in BASIC_PATTERNS or profile.pattern == 'Custom':
            control('period', 'Loop length', 0.2, 10, 0.1, 's')
        if coyote:
            freq = control('frequency', 'Frequency', 10, 240, 1)
            if profile.has_own_frequencies():
                freq.set_enabled(False)
            control('strength', 'Strength at 100 %', 0, 200, 1)

        if profile.pattern == 'Custom':
            self.build_step_editor(body, profile, coyote)
        elif profile.pattern != 'Audio Clip':
            row = tk.Frame(body, bg=C.surface)
            row.pack(fill='x', pady=(S(12), 0))
            ttk.Button(row, text='✎  Customize this waveform', command=self.customize).pack(side='left')
            tk.Label(row, text='Copies it into editable steps (keeps its timing'
                     + (' and frequencies' if coyote and wave else '') + ').', bg=C.surface, fg=C.faint,
                     font=F.small).pack(side='left', padx=S(10))
        self.update_caption(profile)

    def build_step_editor(self, body, profile, coyote):
        bar = tk.Frame(body, bg=C.surface)
        bar.pack(fill='x', pady=(S(14), S(6)))
        tk.Label(bar, text='Steps', bg=C.surface, fg=C.muted, font=F.small).pack(side='left', padx=(0, S(6)))
        Stepper(bar, self.vars['steps'], 2, MAX_STEPS, 1, onchange=self.steps_changed, width=4).pack(side='left')
        tk.Label(bar, text='Between steps', bg=C.surface, fg=C.muted, font=F.small).pack(side='left', padx=(S(18), S(6)))
        self.interp = Segmented(bar, [('Step', 'Hold'), ('Linear', 'Ramp'), ('Sine', 'Smooth')],
                                profile.interpolation, self.interp_changed, bg=C.surface)
        self.interp.pack(side='left')
        for text, command in (('Clear', self.clear_steps),) + ((('Reset frequencies', self.reset_freqs),)
                                                                if coyote else ()):
            ttk.Button(bar, text=text, style='Small.TButton', command=command).pack(side='right', padx=(S(6), 0))
        self.steps = StepEditor(body, height=200 if coyote else 170, on_change=self.steps_painted)
        self.steps.pack(fill='x')
        self.steps.set_steps(profile.custom_values(), profile.custom_freq_values(), coyote, profile.frequency,
                             profile.interpolation)
        tk.Label(body, text='Click or drag across the bars to paint · right-drag paints zero'
                 + (' · the lower lane sets each step\'s frequency' if coyote else ''),
                 bg=C.surface, fg=C.faint, font=F.tiny).pack(anchor='w', pady=(S(4), 0))
        raw = Collapsible(body, 'Edit steps as text')
        raw.pack(fill='x', pady=(S(10), 0))
        for key, label in (('custom', 'Intensities (0–100)'),) + ((('custom_freq', 'Frequencies (10–240, optional)'),)
                                                                   if coyote else ()):
            ttk.Label(raw.body, text=label, style='Small.Card.TLabel').pack(anchor='w', pady=(S(4), 0))
            entry = ttk.Entry(raw.body, textvariable=self.vars[key])
            entry.pack(fill='x')
            entry.bind('<KeyRelease>', lambda e: self.text_changed())

    def update_caption(self, profile):
        if profile.pattern == 'Audio Clip':
            text = (f'{profile.audio_name} · {profile.duration_seconds():g} s · loops while the Intiface level is '
                    'above 0')
        elif profile.pattern in OFFICIAL:
            text = f'Official DG-LAB waveform · {profile.duration_seconds():g} s loop'
            if self.device.kind in COYOTES:
                text += ' · frequencies from the waveform'
        elif profile.pattern == 'Custom':
            n = len(profile.custom_values())
            text = f'{n} steps × {profile.period / n * 1000:.0f} ms = {profile.period:g} s loop'
        else:
            text = f'Basic shape · {profile.period:g} s loop'
        self.caption.configure(text=text)

    # ------------------------------------------------------------------ edits
    def stage(self, profile: ChannelProfile, rebuild: bool = False, redraw_steps: bool = True):
        try:
            profile.validate()
        except ValueError:
            return False
        self.app.stage_profile(self.address, self.channel, profile, source=self)
        coyote = self.device.kind in COYOTES
        if rebuild:
            self.build_editor()
        else:
            self.preview.set_profile(profile, show_freq=coyote and profile.has_own_frequencies())
            self.update_caption(profile)
            if redraw_steps and profile.pattern == 'Custom' and hasattr(self, 'steps'):
                self.steps.set_steps(profile.custom_values(), profile.custom_freq_values(), coyote,
                                     profile.frequency, profile.interpolation)
        self.dials[self.channel].draw()
        tile = self.tiles.get('Custom')
        if tile and profile.pattern == 'Custom':
            tile.set_profile(replace(profile, amplitude=100))
        return True

    def field_changed(self, key):
        raw = self.vars[key].get().replace(',', '.')
        try:
            value = float(raw) if key == 'period' else int(float(raw))
        except ValueError:
            return
        self.stage(replace(self.profile(), **{key: value}))

    def customize(self):
        profile = make_editable(self.profile())
        if self.stage(profile, rebuild=True):
            self.refresh_tiles()

    def steps_painted(self, values, freqs, done):
        profile = replace(self.profile(), custom=','.join(map(str, values)),
                          custom_freq=','.join(map(str, freqs)) if freqs else '')
        if self.stage(profile, redraw_steps=False):
            self.vars['custom'].set(profile.custom)
            self.vars['custom_freq'].set(profile.custom_freq)

    def steps_changed(self):
        try:
            count = int(self.vars['steps'].get())
        except ValueError:
            return
        if 2 <= count <= MAX_STEPS:
            profile = resize_steps(self.profile(), count)
            self.stage(profile)
            self.vars['custom'].set(profile.custom)
            self.vars['custom_freq'].set(profile.custom_freq)

    def interp_changed(self, value):
        self.stage(replace(self.profile(), interpolation=value))

    def clear_steps(self):
        profile = self.profile()
        self.stage(replace(profile, custom=','.join('0' for _ in profile.custom_values())))

    def reset_freqs(self):
        self.stage(replace(self.profile(), custom_freq=''))
        self.build_editor()

    def text_changed(self):
        profile = replace(self.profile(), custom=self.vars['custom'].get().strip(),
                          custom_freq=self.vars['custom_freq'].get().strip())
        if self.stage(profile):
            self.vars['steps'].set(str(len(profile.custom_values())))

    # ------------------------------------------------------------------ files
    def import_audio(self):
        filename = filedialog.askopenfilename(parent=self.app.root, title='Import audio as a waveform',
                                              filetypes=[('Audio', '*.mp3 *.wav *.flac *.ogg'), ('All files', '*.*')])
        if not filename:
            return
        try:
            profile = import_audio_file(filename, self.profile())
        except Exception as exc:
            messagebox.showerror('Audio import failed', str(exc))
            return
        self.app.log(f'{self.device.label} channel {self.channel}: imported {profile.audio_name} '
                     f'({profile.duration_seconds():g}s, {len(profile.audio_values())} samples)', source='dglab')
        self.app.stage_profile(self.address, self.channel, profile, source=self, immediate=True)
        self.build_library()
        self.build_editor()

    def import_json(self):
        filename = filedialog.askopenfilename(parent=self.app.root, title='Import DG-LAB waveform',
                                              filetypes=[('Bridge waveform', '*.json')])
        if not filename:
            return
        try:
            payload = json.loads(Path(filename).read_text(encoding='utf-8'))
            if payload.get('format') != 'pishock-dglab-envelope-v1':
                raise ValueError('Only the bridge\'s own JSON waveform format is supported')
            profile = ChannelProfile.parse(payload['profile'])
        except (ValueError, KeyError, TypeError, OSError, AttributeError) as exc:
            messagebox.showerror('Import failed', str(exc))
            return
        self.app.stage_profile(self.address, self.channel, profile, source=self, immediate=True)
        self.build_library()
        self.build_editor()

    def export_json(self):
        profile = self.profile()
        filename = filedialog.asksaveasfilename(parent=self.app.root, title='Export DG-LAB waveform',
                                                defaultextension='.json', filetypes=[('Bridge waveform', '*.json')])
        if filename:
            try:
                Path(filename).write_text(json.dumps({'format': 'pishock-dglab-envelope-v1',
                                                      'profile': profile.serialize()}, indent=2), encoding='utf-8')
            except (OSError, ValueError) as exc:
                messagebox.showerror('Export failed', str(exc))

    # ------------------------------------------------------------------ live
    def on_profile(self, address, channel, source):
        if source is self or not self.dials or address != self.address:
            return
        if channel in self.dials:
            self.dials[channel].draw()
        if channel == self.channel:
            self.refresh_tiles()
            if isinstance(source, ChannelDial):
                profile = self.profile()
                self.vars['strength'].set(str(profile.strength))
                self.vars['amplitude'].set(str(profile.amplitude))
                self.preview.set_profile(profile, show_freq=self.device.kind in COYOTES and profile.has_own_frequencies())
            else:
                self.build_editor()

    def refresh_live(self):
        for dial in self.dials.values():
            dial.refresh()

    def refresh_playheads(self):
        if not self.frame.winfo_ismapped() or not self.dials:
            return
        for dial in self.dials.values():
            dial.draw()
        if hasattr(self, 'preview'):
            self.preview.set_playhead(self.app.playhead(self.address, self.channel))
