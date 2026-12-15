"""Dashboard: everything live at a glance, with the switches you use most."""
from __future__ import annotations

import time
import tkinter as tk
from tkinter import ttk

from ...dglab_output import OPOSSUM, COYOTE3, COYOTE2, OUTPUT_KINDS
from ...dglab_pawprint import PAWPRINT, COLORS
from ...dglab_civet import CIVET
from ...dglab_patterns import replace_pattern, pattern_label
from ...dglab_virtual import VIRTUAL_MODELS, dg_virtual_address
from ...intiface import model_for, virtual_address
from ...models import MODES, LOVENSE_MODELS
from ..theme import C, F, S, MODE_COLOURS
from ..widgets import Card, Chip, Switch, LevelBar, Segmented, Stepper, section_label
from ..waveform import MiniWave
from .base import Page, responsive, wrap_label, link, SESSION_TEXT, channel_options

class DashboardPage(Page):
    def build(self):
        app = self.app
        self.mode_tiles: dict = {}
        self.channel_tiles: dict = {}
        self.labels: dict = {}
        self.welcome = Card(self.body, 'Welcome — three steps to get going',
                            'Do these once; everything is remembered afterwards.')
        steps = (
            ('1', 'Intiface Central', 'Enable the Device WebSocket Server and add protocol “lovense” '
                                      'with Device Address “LVSDevice”.', 'intiface'),
            ('2', 'PiShock (optional)', 'Enter your username, API key and shocker IDs.', 'pishock'),
            ('3', 'DG-LAB (optional)', 'Scan for your Opossum, Coyote 3.0 or Pawprint and pair it once.', 'dglab'),
        )
        for number, title, text, page in steps:
            row = ttk.Frame(self.welcome.body, style='Card.TFrame')
            row.pack(fill='x', pady=S(4))
            badge = tk.Label(row, text=number, width=2, bg=C.blend(C.accent, .2), fg=C.accent, font=F.bold)
            badge.pack(side='left', padx=(0, S(10)), ipady=S(2))
            col = ttk.Frame(row, style='Card.TFrame')
            col.pack(side='left', fill='x', expand=True)
            ttk.Label(col, text=title, style='Bold.Card.TLabel').pack(anchor='w')
            wrap_label(col, text, fill='x')
            ttk.Button(row, text='Open', style='Small.TButton',
                       command=lambda p=page: app.show_page(p)).pack(side='right', padx=(S(8), 0))
        self.welcome_gap = ttk.Frame(self.body, height=S(14))

        # PiShock
        self.pishock_card = Card(self.body, 'PiShock', '')
        self.pishock_card.pack(fill='x')
        self.pishock_chip = Chip(self.pishock_card.actions)
        self.pishock_chip.pack(side='left', padx=(0, S(8)))
        ttk.Button(self.pishock_card.actions, text='Settings', style='Ghost.TButton',
                   command=lambda: app.show_page('pishock')).pack(side='left')
        self.pishock_rows = ttk.Frame(self.pishock_card.body, style='Card.TFrame')
        self.pishock_rows.pack(fill='x')
        self.gap()
        # DG-LAB
        self.dglab_host = ttk.Frame(self.body)
        self.dglab_host.pack(fill='x')
        self.gap()
        # Activity
        activity = Card(self.body, 'Recent activity')
        activity.pack(fill='x')
        ttk.Button(activity.actions, text='Open log', style='Ghost.TButton',
                   command=lambda: app.show_page('log')).pack()
        self.activity = tk.Text(activity.body, height=7, bg=C.surface, fg=C.muted, font=F.mono, bd=0,
                                highlightthickness=0, wrap='none', cursor='arrow')
        self.activity.pack(fill='x')
        self.activity.tag_configure('time', foreground=C.faint)
        self.activity.tag_configure('warn', foreground=C.warning)
        self.activity.tag_configure('error', foreground=C.danger)
        self.activity.configure(state='disabled')

        app.on('shockers', self.rebuild_pishock)
        app.on('pishock', self.refresh_pishock)
        app.on('shocker-live', self.refresh_mode)
        app.on('shocker-exposure', self.refresh_mode)
        app.on('credentials', self.refresh_welcome)
        app.on('dg-devices', self.rebuild_dglab)
        app.on('dg-live', self.refresh_dglab)
        app.on('dg-live', self.refresh_sensors)
        app.on('dg-exposure', lambda a, c: self.refresh_dglab())
        app.on('dg-profile', self.refresh_profile)
        app.on('playhead', self.refresh_playheads)
        app.on('log', lambda entry: self.refresh_activity())
        app.on('models', lambda: (self.rebuild_pishock(), self.rebuild_dglab()))
        self.rebuild_pishock()
        self.rebuild_dglab()
        self.refresh_activity()

    def on_show(self):
        self.refresh_welcome()

    # ---------------------------------------------------------------- welcome
    def refresh_welcome(self):
        app = self.app
        fresh = (not app.settings.username and not app.saved_key and not app.settings.devices
                 and not app.ble_manager.devices)
        if fresh and not self.welcome.winfo_manager():
            self.welcome.pack(fill='x', before=self.pishock_card)
            self.welcome_gap.pack(fill='x', before=self.pishock_card)
        elif not fresh:
            self.welcome.pack_forget()
            self.welcome_gap.pack_forget()

    # ---------------------------------------------------------------- PiShock
    def rebuild_pishock(self):
        app = self.app
        for child in self.pishock_rows.winfo_children():
            child.destroy()
        self.mode_tiles.clear()
        if not app.settings.devices:
            row = ttk.Frame(self.pishock_rows, style='Card.TFrame')
            row.pack(fill='x')
            ttk.Label(row, text='No shockers configured yet.', style='Muted.Card.TLabel').pack(side='left')
            link(row, 'Add shocker IDs →', lambda: app.show_page('pishock')).pack(side='left', padx=S(8))
        for index, device in enumerate(app.settings.devices):
            if index:
                ttk.Separator(self.pishock_rows).pack(fill='x', pady=S(10))
            row = ttk.Frame(self.pishock_rows, style='Card.TFrame')
            row.pack(fill='x')
            head = ttk.Frame(row, style='Card.TFrame')
            head.pack(fill='x', pady=(0, S(8)))
            ttk.Label(head, text=device.name, style='Bold.Card.TLabel').pack(side='left')
            ttk.Label(head, text=f'  {device.hub_name} · {device.uid}' + ('  · paused in PiShock' if device.paused else ''),
                      style='Small.Card.TLabel').pack(side='left')
            tiles = ttk.Frame(row, style='Card.TFrame')
            tiles.pack(fill='x')
            items = []
            for mode in MODES:
                tile = tk.Frame(tiles, bg=C.surface2, padx=S(12), pady=S(10))
                items.append(tile)
                top = tk.Frame(tile, bg=C.surface2)
                top.pack(fill='x')
                var = tk.BooleanVar(value=app.settings.is_enabled(device.uid, mode))
                switch = Switch(top, var, bg=C.surface2, on_colour=MODE_COLOURS[mode],
                                command=lambda u=device.uid, m=mode, v=var: app.set_mode_exposed(u, m, v.get()))
                switch.pack(side='left')
                tk.Label(top, text=mode.title(), bg=C.surface2, fg=C.text, font=F.bold).pack(side='left', padx=(S(8), 0))
                chip = Chip(top, bg=C.surface2)
                chip.pack(side='right')
                tk.Label(tile, text=f'Intiface: Lovense {LOVENSE_MODELS[model_for(app.settings, device, mode)]} · '
                              f'{virtual_address(device, mode)}',
                         bg=C.surface2, fg=C.faint, font=F.tiny, anchor='w').pack(fill='x', pady=(S(6), 0))
                last = tk.Label(tile, text='', bg=C.surface2, fg=C.muted, font=F.small, anchor='w')
                last.pack(fill='x')
                self.mode_tiles[(device.uid, mode)] = dict(var=var, chip=chip, last=last)
            responsive(tiles, items, 620, pad=5)
            for mode in MODES:
                self.refresh_mode(device.uid, mode)
        self.refresh_pishock()
        self.refresh_welcome()

    def refresh_pishock(self):
        app = self.app
        count = len(app.settings.devices)
        self.pishock_card.subtitle_label.configure(
            text=f'{count} shocker{"s" if count != 1 else ""} · cloud broker {app.pishock_text.lower()}')
        self.pishock_chip.set(app.pishock_text, app.pishock_kind)
        for uid, mode in list(self.mode_tiles):
            self.refresh_mode(uid, mode)

    def refresh_mode(self, uid, mode):
        tile = self.mode_tiles.get((uid, mode))
        if not tile:
            return
        app = self.app
        exposed = app.settings.is_enabled(uid, mode)
        tile['var'].set(exposed)
        if not exposed:
            tile['chip'].set('Hidden', 'off')
        elif not app.pishock_running:
            tile['chip'].set('Waiting for PiShock', 'off')
        else:
            text, kind = SESSION_TEXT.get(app.shocker_sessions.get((uid, mode), 'connecting'), ('', 'off'))
            tile['chip'].set(text, kind)
        activity = app.shocker_activity.get((uid, mode))
        if activity:
            text, ok, when = activity
            ago = int(time.monotonic() - when)
            age = 'just now' if ago < 5 else (f'{ago}s ago' if ago < 120 else f'{ago // 60} min ago')
            tile['last'].configure(text=f'Last: {text} · {age}', fg=C.muted if ok else C.danger)
        else:
            tile['last'].configure(text='No commands yet', fg=C.faint)

    # ---------------------------------------------------------------- DG-LAB
    def rebuild_dglab(self):
        app = self.app
        for child in self.dglab_host.winfo_children():
            child.destroy()
        self.channel_tiles.clear()
        self.device_chips = {}
        self.sensor_tiles = {}
        devices = list(app.ble_manager.devices.items())
        if not devices:
            card = Card(self.dglab_host, 'DG-LAB', 'Opossum vibration controller · Coyote 3.0 e-stim')
            card.pack(fill='x')
            row = ttk.Frame(card.body, style='Card.TFrame')
            row.pack(fill='x')
            ttk.Label(row, text='No controllers paired yet.', style='Muted.Card.TLabel').pack(side='left')
            link(row, 'Pair a controller →', lambda: app.show_page('dglab')).pack(side='left', padx=S(8))
            self.refresh_welcome()
            return
        for index, (address, device) in enumerate(devices):
            if index:
                ttk.Frame(self.dglab_host, height=S(14)).pack(fill='x')
            card = Card(self.dglab_host, device.label, device.kind)
            card.pack(fill='x')
            chip = Chip(card.actions)
            chip.pack(side='left', padx=(0, S(8)))
            self.device_chips[address] = chip
            ttk.Button(card.actions, text='Reconnect', style='Ghost.TButton',
                       command=lambda a=address: app.reconnect_device(a)).pack(side='left')
            if device.kind == PAWPRINT:
                self._sensor_tile(card.body, address)
                continue
            if device.kind == CIVET:
                self._civet_tile(card.body, address)
                continue
            ttk.Button(card.actions, text='Edit waveforms', style='Ghost.TButton',
                       command=lambda a=address: self._edit(a)).pack(side='left')
            if device.kind == COYOTE2:
                swap_row = tk.Frame(card.body, bg=C.surface)
                swap_row.pack(fill='x', pady=(0, S(8)))
                swap = tk.BooleanVar(value=bool(app.settings.dglab_swap.get(address)))
                Switch(swap_row, swap, command=lambda a=address, v=swap: app.set_dg_swap(a, v.get())).pack(side='left')
                tk.Label(swap_row, text='Swap A/B (turn on if channel A plays on the B socket)', bg=C.surface,
                         fg=C.muted, font=F.small).pack(side='left', padx=(S(8), 0))
            if device.kind not in OUTPUT_KINDS:
                wrap_label(card.body, 'Bluetooth connection only — output for this protocol version '
                                      'is not implemented, so no Intiface devices are created.', fill='x')
                continue
            tiles_host = ttk.Frame(card.body, style='Card.TFrame')
            tiles_host.pack(fill='x')
            items = []
            for channel in ('A', 'B'):
                tile = tk.Frame(tiles_host, bg=C.surface2, padx=S(12), pady=S(10))
                items.append(tile)
                top = tk.Frame(tile, bg=C.surface2)
                top.pack(fill='x')
                var = tk.BooleanVar(value=app.settings.dglab_enabled.get(address, {}).get(channel, False))
                Switch(top, var, bg=C.surface2,
                       command=lambda a=address, c=channel, v=var: app.set_dg_exposed(a, c, v.get())).pack(side='left')
                tk.Label(top, text=f'Channel {channel}', bg=C.surface2, fg=C.text, font=F.bold).pack(side='left', padx=(S(8), 0))
                model = LOVENSE_MODELS[app.settings.model_letter(f'dg:{address}:{channel}',
                                                                  VIRTUAL_MODELS[device.kind][channel][0])]
                tk.Label(top, text=f'{model} · {dg_virtual_address(address, channel)}', bg=C.surface2,
                         fg=C.faint, font=F.tiny).pack(side='left', padx=(S(8), 0))
                ichip = Chip(top, bg=C.surface2)
                ichip.pack(side='right')
                mid = tk.Frame(tile, bg=C.surface2)
                mid.pack(fill='x', pady=(S(8), S(6)))
                wave = MiniWave(mid, width=200, height=46, bg=C.graph_bg)
                wave.pack(side='left', fill='x', expand=True)
                side = tk.Frame(mid, bg=C.surface2)
                side.pack(side='left', padx=(S(10), 0), fill='y')
                pattern = tk.StringVar()
                combo = ttk.Combobox(side, textvariable=pattern, state='readonly', width=11)
                combo.pack(anchor='e')
                combo.bind('<<ComboboxSelected>>', lambda e, a=address, c=channel, v=pattern:
                           self._pattern(a, c, self.labels.get((a, c), {}).get(v.get(), v.get())))
                level_text = tk.Label(side, text='', bg=C.surface2, fg=C.text, font=F.h2, anchor='e')
                level_text.pack(anchor='e', pady=(S(4), 0))
                bar = LevelBar(tile, height=5, bg=C.surface2)
                bar.pack(fill='x')
                status = tk.Label(tile, text='', bg=C.surface2, fg=C.muted, font=F.small, anchor='w',
                                  justify='left')
                status.pack(fill='x', pady=(S(6), 0))
                status.bind('<Configure>', lambda e, w=status: w.configure(wraplength=max(S(120), e.width - S(4))))
                self.channel_tiles[(address, channel)] = dict(
                    var=var, chip=ichip, wave=wave, pattern=pattern, combo=combo, level=level_text,
                    bar=bar, status=status)
                self.refresh_profile(address, channel, None)
            responsive(tiles_host, items, 640, pad=5)
        self.refresh_dglab()
        self.refresh_welcome()

    def _sensor_tile(self, parent, address):
        app = self.app
        tile = tk.Frame(parent, bg=C.surface2, padx=S(12), pady=S(10))
        tile.pack(fill='x')
        top = tk.Frame(tile, bg=C.surface2)
        top.pack(fill='x')
        button = tk.Label(top, text='Button', bg=C.surface2, fg=C.faint, font=F.bold, width=10, anchor='w')
        button.pack(side='left')
        motion = tk.Label(top, text='Still', bg=C.surface2, fg=C.faint, font=F.base, width=8, anchor='w')
        motion.pack(side='left', padx=(S(8), 0))
        battery = tk.Label(top, text='', bg=C.surface2, fg=C.muted, font=F.small)
        battery.pack(side='left', padx=(S(8), 0))
        light = tk.StringVar(value='')
        combo = ttk.Combobox(top, textvariable=light, values=list(COLORS), state='readonly', width=8)
        combo.pack(side='right')
        combo.bind('<<ComboboxSelected>>', lambda e: app.sensor_light(address, light.get()))
        tk.Label(top, text='Light', bg=C.surface2, fg=C.faint, font=F.small).pack(side='right', padx=(0, S(6)))
        mid = tk.Frame(tile, bg=C.surface2)
        mid.pack(fill='x', pady=(S(8), 0))
        bar = LevelBar(mid, width=200, bg=C.surface2)
        bar.pack(side='left', fill='x', expand=True)
        reading = tk.Label(mid, text='', bg=C.surface2, fg=C.faint, font=F.mono, anchor='e', width=30)
        reading.pack(side='left', padx=(S(10), 0))
        gesture = tk.Label(top, text='', bg=C.surface2, fg=C.accent, font=F.small)
        gesture.pack(side='left', padx=(S(8), 0))
        options = app.settings.pawprint.get(address, {})
        row = tk.Frame(tile, bg=C.surface2)
        row.pack(fill='x', pady=(S(8), 0))
        tk.Label(row, text='Motion sensitivity', bg=C.surface2, fg=C.faint, font=F.small).pack(side='left')
        threshold = options.get('motion_threshold', 40)
        current = 'high' if threshold <= 20 else ('low' if threshold >= 80 else 'medium')
        Segmented(row, [('low', 'Low'), ('medium', 'Medium'), ('high', 'High')], current,
                  lambda v, a=address: app.set_sensor_option('pawprint', a, 'motion_threshold',
                                                             {'low': 80, 'medium': 40, 'high': 20}[v]),
                  bg=C.surface2).pack(side='left', padx=(S(8), S(16)))
        tk.Label(row, text='Long press', bg=C.surface2, fg=C.faint, font=F.small).pack(side='left')
        long_var = tk.StringVar(value=f'{options.get("long_press_ms", 800) / 1000:g}')

        def set_long(*_args, a=address, v=long_var):
            try:
                ms = round(float(v.get().replace(',', '.')) * 1000)
            except ValueError:
                return
            if 300 <= ms <= 5000:
                app.set_sensor_option('pawprint', a, 'long_press_ms', ms)
        Stepper(row, long_var, 0.3, 5, 0.1, onchange=set_long, unit='s', width=4, bg=C.surface2,
                fmt=lambda v: f'{v:.1f}').pack(side='left', padx=(S(8), 0))
        note = tk.Label(tile, text='Press, release, single/double/long press and motion go to scenes, API '
                                   'clients and OSC (set those up on the Control page).', bg=C.surface2,
                        fg=C.faint, font=F.small, justify='left', anchor='w')
        note.pack(fill='x', pady=(S(6), 0))
        note.bind('<Configure>', lambda e: note.configure(wraplength=max(S(120), e.width - S(4))))
        self.sensor_tiles[address] = {'kind': 'pawprint', 'button': button, 'motion': motion, 'battery': battery,
                                      'bar': bar, 'reading': reading, 'gesture': gesture}

    def _civet_tile(self, parent, address):
        app = self.app
        tile = tk.Frame(parent, bg=C.surface2, padx=S(12), pady=S(10))
        tile.pack(fill='x')
        top = tk.Frame(tile, bg=C.surface2)
        top.pack(fill='x')
        value = tk.Label(top, text='— kPa', bg=C.surface2, fg=C.faint, font=F.title, width=10, anchor='w')
        value.pack(side='left')
        state = Chip(top, bg=C.surface2)
        state.pack(side='left', padx=(S(8), 0))
        battery = tk.Label(top, text='', bg=C.surface2, fg=C.muted, font=F.small)
        battery.pack(side='left', padx=(S(8), 0))
        ttk.Button(top, text='Zero', style='Small.TButton',
                   command=lambda a=address: app.sensor_zero(a)).pack(side='right')
        graph = tk.Canvas(tile, height=S(60), bg=C.graph_bg, highlightthickness=0)
        graph.pack(fill='x', pady=(S(8), 0))
        row = tk.Frame(tile, bg=C.surface2)
        row.pack(fill='x', pady=(S(8), 0))
        tk.Label(row, text='Squeeze at', bg=C.surface2, fg=C.faint, font=F.small).pack(side='left')
        squeeze = tk.StringVar(value=f'{app.settings.civet.get(address, {}).get("squeeze_kpa", 10):g}')

        def set_squeeze(*_args, a=address, v=squeeze):
            try:
                kpa = round(float(v.get().replace(',', '.')), 1)
            except ValueError:
                return
            if 1 <= kpa <= 200:
                app.set_sensor_option('civet', a, 'squeeze_kpa', kpa)
        Stepper(row, squeeze, 1, 200, 1, onchange=set_squeeze, unit='kPa', width=5, bg=C.surface2).pack(
            side='left', padx=(S(8), 0))
        note = tk.Label(tile, text='Pressure, squeeze and relax go to scenes (e.g. “follow” to map pressure onto '
                                   'an output), API clients and OSC.', bg=C.surface2, fg=C.faint, font=F.small,
                        justify='left', anchor='w')
        note.pack(fill='x', pady=(S(6), 0))
        note.bind('<Configure>', lambda e: note.configure(wraplength=max(S(120), e.width - S(4))))
        self.sensor_tiles[address] = {'kind': 'civet', 'value': value, 'state': state, 'battery': battery,
                                      'graph': graph}

    def _draw_civet(self, tile, info, live):
        graph = tile['graph']
        graph.delete('all')
        w = max(graph.winfo_width(), S(200))
        h = max(graph.winfo_height(), S(60))
        threshold = self.app.settings.civet.get(self._address_of(tile), {}).get('squeeze_kpa', 10)
        history = list(info.get('history', ())) if live else []
        top = max([threshold * 1.5, 5.0, *history])
        y = h - h * threshold / top
        graph.create_line(0, y, w, y, fill=C.warning, dash=(3, 3))
        if len(history) >= 2:
            step = w / (len(history) - 1)
            points = []
            for i, kpa in enumerate(history):
                points += [i * step, h - h * max(0.0, kpa) / top]
            graph.create_line(*points, fill=C.accent, width=2)

    def _address_of(self, tile):
        return next((a for a, t in self.sensor_tiles.items() if t is tile), '')

    def refresh_sensors(self):
        for address, tile in getattr(self, 'sensor_tiles', {}).items():
            info = self.app.sensors.get(address, {})
            live = info.get('connected') and self.app.dg_status.get(address) == 'Connected'
            battery = info.get('battery')
            tile['battery'].configure(text=f'Battery {battery}%' if live and battery is not None else '')
            if tile['kind'] == 'civet':
                fresh = live and info.get('kpa') is not None and time.monotonic() - info.get('reading_time', 0) <= 1.5
                tile['value'].configure(text=f'{info["kpa"]:.1f} kPa' if fresh else '— kPa',
                                        fg=C.text if fresh else C.faint)
                tile['state'].set('Squeeze' if fresh and info.get('squeezing') else ('Relaxed' if fresh else 'Offline'),
                                  'warn' if fresh and info.get('squeezing') else ('ok' if fresh else 'off'))
                self._draw_civet(tile, info, fresh)
                continue
            last = info.get('gesture')
            tile['gesture'].configure(text=f'{last[0]} press' if live and last and time.monotonic() - last[1] < 2.5
                                      else '')
            pressed = bool(live and info.get('pressed'))
            tile['button'].configure(text='● Pressed' if pressed else ('○ Released' if live else 'Button'),
                                     fg=C.accent if pressed else (C.text if live else C.faint))
            moving = bool(live and info.get('moving'))
            tile['motion'].configure(text='Moving' if moving else 'Still', fg=C.warning if moving else C.faint)
            raw = info.get('reading') if live else None
            fresh = raw and time.monotonic() - info.get('reading_time', 0) <= 1.5
            tile['bar'].set(round(raw['acceleration'] / 2.55) if fresh else 0, C.warning)
            tile['reading'].configure(text=(f'angle {raw["angle"][0]:>4} {raw["angle"][1]:>4} {raw["angle"][2]:>4}'
                                            f'  {raw["voltage"]:.2f} V') if fresh else '')

    def _edit(self, address):
        self.app.dg_selected = address
        self.app.show_page('waveforms')

    def _pattern(self, address, channel, name):
        app = self.app
        try:
            profile = replace_pattern(app.profile(address, channel), name)
        except ValueError as exc:
            app.set_error(f'Pattern not applied: {exc}')
            self.refresh_profile(address, channel, None)
            return
        app.stage_profile(address, channel, profile, source=self, immediate=True)

    def refresh_profile(self, address, channel, source):
        tile = self.channel_tiles.get((address, channel))
        if not tile:
            return
        profile = self.app.profile(address, channel)
        device = self.app.ble_manager.devices.get(address)
        options = channel_options(device.kind if device else COYOTE3, profile)
        self.labels[(address, channel)] = {label: key for key, label in options}
        tile['combo'].configure(values=[label for _key, label in options], height=16)
        tile['pattern'].set(pattern_label(profile.pattern))
        tile['wave'].set(profile, self.app.playhead(address, channel), tile['var'].get())

    def refresh_playheads(self):
        if not self.frame.winfo_ismapped():
            return
        for (address, channel), tile in self.channel_tiles.items():
            tile['wave'].set(self.app.profile(address, channel), self.app.playhead(address, channel),
                             tile['var'].get() and self.app.dg_connected(address))

    def refresh_dglab(self):
        app = self.app
        for address, chip in getattr(self, 'device_chips', {}).items():
            state = app.dg_status.get(address, 'Disconnected')
            chip.set(state, 'ok' if state == 'Connected' else
                     ('busy' if any(w in state.lower() for w in ('retry', 'pair', 'connect')) else 'off'))
        for (address, channel), tile in self.channel_tiles.items():
            exposed = app.settings.dglab_enabled.get(address, {}).get(channel, False)
            tile['var'].set(exposed)
            text, kind = app.channel_status(address, channel)
            tile['status'].configure(text=text, fg=C.state(kind) if kind in ('error', 'warn') else C.muted)
            if not exposed:
                tile['chip'].set('Hidden', 'off')
            else:
                label, ikind = SESSION_TEXT.get(app.dg_intiface.get((address, channel), ''), ('Not linked', 'off'))
                tile['chip'].set(label, ikind)
            frame = app.dg_frame.get(address)
            fresh = frame and time.monotonic() - app.dg_frame_time.get(address, 0) <= 2
            level = frame[channel]['level'] if fresh else 0
            tile['level'].configure(text=f'{level}%', fg=C.text if level else C.faint)
            tile['bar'].set(level, C.accent)
        self.refresh_playheads()

    # ---------------------------------------------------------------- activity
    def refresh_activity(self):
        entries = list(self.app.log_entries)[-7:]
        self.activity.configure(state='normal')
        self.activity.delete('1.0', 'end')
        for stamp, message, source, level in entries:
            self.activity.insert('end', stamp + '  ', ('time',))
            self.activity.insert('end', message[:180] + '\n', (level,) if level in ('warn', 'error') else ())
        self.activity.configure(state='disabled')
