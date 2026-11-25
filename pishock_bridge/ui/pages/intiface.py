"""Intiface page: connection, setup checklist and the virtual-device map."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from ...dglab_output import OPOSSUM, COYOTE3
from ...dglab_virtual import VIRTUAL_MODELS, dg_virtual_address
from ...intiface import MODE_MODELS, model_key, virtual_address
from ...models import MODES, LOVENSE_MODELS
from ..theme import C, F, S
from ..widgets import Card, Dot
from .base import Page, wrap_label



class IntifacePage(Page):
    def build(self):
        app = self.app
        conn = Card(self.body, 'Device WebSocket',
                    'The bridge connects to Intiface Central’s Device WebSocket Server '
                    '(not the regular client server used by apps).')
        conn.pack(fill='x')
        row = ttk.Frame(conn.body, style='Card.TFrame')
        row.pack(fill='x')
        ttk.Label(row, text='Address', style='Muted.Card.TLabel').pack(side='left', padx=(0, S(12)))
        ttk.Entry(row, textvariable=app.vars['intiface_url'], width=30).pack(side='left')
        ttk.Button(row, text='Save', command=app.save_form).pack(side='left', padx=(S(8), 0))
        ttk.Button(row, text='Test connection', style='Accent.TButton',
                   command=app.probe_intiface).pack(side='left', padx=(S(8), 0))
        result = ttk.Frame(conn.body, style='Card.TFrame')
        result.pack(fill='x', pady=(S(12), 0))
        self.dot = Dot(result)
        self.dot.pack(side='left', anchor='n', pady=(S(4), 0), padx=(0, S(8)))
        self.result = wrap_label(result, '', style='Card.TLabel', side='left', fill='x', expand=True)
        wrap_label(conn.body, 'The test registers a temporary, non-physical Lovense device for a few seconds. '
                              'It never sends PiShock or DG-LAB output.', style='Faint.Card.TLabel', fill='x',
                   pady=(S(8), 0))
        self.gap()

        setup = Card(self.body, 'One-time setup in Intiface Central')
        setup.pack(fill='x')
        for n, text in enumerate((
                'In Intiface Central’s settings, enable the Device WebSocket Server (usually port 54817) '
                'and make sure the address above uses the same port.',
                'Open “Manage Websocket Devices” and add protocol lovense with Device Address LVSDevice. '
                'Use exactly LVSDevice — not localhost or 127.0.0.1.',
                'Start the Intiface server, then switch on the outputs you want (Expose) in this app. '
                'Each one appears in Intiface as its own device; the addresses below tell them apart.',
                'In your controlling app (for example OSC Goes Brrr), pick the devices from Intiface.'), start=1):
            line = ttk.Frame(setup.body, style='Card.TFrame')
            line.pack(fill='x', pady=S(3))
            tk.Label(line, text=str(n), width=2, bg=C.blend(C.accent, .2), fg=C.accent,
                     font=F.bold).pack(side='left', anchor='n', padx=(0, S(10)))
            wrap_label(line, text, style='Card.TLabel', side='left', fill='x', expand=True)
        self.gap()

        table = Card(self.body, 'Virtual devices',
                     'Everything this bridge can show in Intiface, live. Pick what each one shows as — any '
                     'single-vibrator Lovense model works; only the name in Intiface changes.')
        table.pack(fill='x')
        ttk.Button(table.actions, text='Copy list', style='Ghost.TButton', command=self.copy).pack()
        self.table = tk.Frame(table.body, bg=C.surface)
        self.table.pack(fill='x')
        wrap_label(table.body, 'Changing “Shows as” makes that one device re-register in Intiface, so apps may '
                               'need to pick it again. The address stays the same.',
                   style='Faint.Card.TLabel', fill='x', pady=(S(10), 0))
        self.state_labels = {}

        app.on('probe', self.refresh_probe)
        for topic in ('shockers', 'dg-devices', 'models'):
            app.on(topic, self.refresh_table)
        for topic in ('dg-live', 'pishock'):
            app.on(topic, self.refresh_states)
        app.on('shocker-live', lambda uid, mode: self.refresh_states())
        app.on('shocker-exposure', lambda uid, mode: self.refresh_table())
        app.on('dg-exposure', lambda a, c: self.refresh_table())
        self.refresh_probe()
        self.refresh_table()

    def rows(self):
        """(row id, device, output, model key, default letter, address, exposed)."""
        app = self.app
        for device in app.settings.devices:
            for mode in MODES:
                yield ((device.uid, mode), f'{device.name} ({device.uid})', f'PiShock {mode}',
                       model_key(device, mode), MODE_MODELS[mode][0], virtual_address(device, mode),
                       app.settings.is_enabled(device.uid, mode))
        for address, device in app.ble_manager.devices.items():
            if device.kind not in (OPOSSUM, COYOTE3):
                continue
            for channel in ('A', 'B'):
                yield ((address, channel), device.label, f'DG-LAB channel {channel}', f'dg:{address}:{channel}',
                       VIRTUAL_MODELS[device.kind][channel][0], dg_virtual_address(address, channel),
                       app.settings.dglab_enabled.get(address, {}).get(channel, False))

    def state_for(self, row_id, exposed):
        app = self.app
        if not exposed:
            return '—', 'off'
        if row_id[1] in MODES:  # PiShock rows are (uid, mode); DG-LAB rows are (address, channel)
            state = app.shocker_sessions.get(row_id) if app.pishock_running else None
        else:
            state = app.dg_intiface.get(row_id)
        return {'registered': ('Registered', 'ok'), 'connecting': ('Connecting…', 'busy'),
                'offline': ('Offline', 'off')}.get(state, ('—', 'off'))

    def refresh_table(self):
        for child in self.table.winfo_children():
            child.destroy()
        self.state_labels.clear()
        names = {f'Lovense {name}': letter for letter, name in LOVENSE_MODELS.items()}
        for col, (text, weight) in enumerate((('Device', 3), ('Output', 2), ('Shows as', 0), ('Address', 0),
                                              ('Exposed', 0), ('Intiface', 0))):
            tk.Label(self.table, text=text, bg=C.surface, fg=C.faint, font=F.small, anchor='w').grid(
                row=0, column=col, sticky='w', padx=(0, S(14)), pady=(0, S(6)))
            self.table.columnconfigure(col, weight=weight)
        rows = list(self.rows())
        if not rows:
            tk.Label(self.table, text='Nothing yet — add a shocker or pair a DG-LAB controller.', bg=C.surface,
                     fg=C.muted, font=F.base).grid(row=1, column=0, columnspan=6, sticky='w')
        for index, (row_id, device, output, key, default, address, exposed) in enumerate(rows, start=1):
            fg = C.text if exposed else C.faint
            tk.Label(self.table, text=device, bg=C.surface, fg=fg, font=F.base, anchor='w').grid(
                row=index, column=0, sticky='w', padx=(0, S(14)), pady=S(3))
            tk.Label(self.table, text=output, bg=C.surface, fg=fg, font=F.base, anchor='w').grid(
                row=index, column=1, sticky='w', padx=(0, S(14)))
            var = tk.StringVar(value=f'Lovense {LOVENSE_MODELS[self.app.settings.model_letter(key, default)]}')
            combo = ttk.Combobox(self.table, textvariable=var, values=list(names), state='readonly', width=15)
            combo.grid(row=index, column=2, sticky='w', padx=(0, S(14)))
            combo.bind('<<ComboboxSelected>>', lambda e, k=key, d=default, v=var:
                       self.app.set_model(k, names[v.get()], d))
            tk.Label(self.table, text=address, bg=C.surface, fg=C.muted, font=F.mono, anchor='w').grid(
                row=index, column=3, sticky='w', padx=(0, S(14)))
            tk.Label(self.table, text='Yes' if exposed else 'No', bg=C.surface, fg=fg, font=F.base).grid(
                row=index, column=4, sticky='w', padx=(0, S(14)))
            state = tk.Label(self.table, text='', bg=C.surface, font=F.base, anchor='w')
            state.grid(row=index, column=5, sticky='w')
            self.state_labels[row_id] = (state, exposed)
        self.refresh_states()

    def refresh_states(self):
        for row_id, (label, exposed) in self.state_labels.items():
            text, kind = self.state_for(row_id, exposed)
            label.configure(text=text, fg=C.state(kind) if kind == 'ok' else (C.warning if kind == 'busy' else C.faint))

    def refresh_probe(self):
        text, kind = self.app.probe_result
        self.result.configure(text=text)
        self.dot.set(kind)

    def copy(self):
        lines = ['Virtual Intiface devices (address → output):']
        for _id, device, output, key, default, address, exposed in self.rows():
            model = LOVENSE_MODELS[self.app.settings.model_letter(key, default)]
            lines.append(f'{address}  Lovense {model:<8} {device} / {output}  [{"exposed" if exposed else "off"}]')
        self.app.copy_text('\n'.join(lines), 'Virtual device list')
