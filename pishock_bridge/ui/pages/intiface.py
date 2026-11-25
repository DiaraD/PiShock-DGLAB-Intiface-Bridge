"""Intiface page: connection, setup checklist and the virtual-device map."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from ...dglab_output import OPOSSUM, COYOTE3
from ...dglab_virtual import VIRTUAL_MODELS, dg_virtual_address
from ...intiface import MODE_MODELS, virtual_address
from ...models import MODES
from ..theme import C, F, S
from ..widgets import Card, Dot
from .base import Page, wrap_label

STATE_TEXT = {'registered': 'Registered', 'connecting': 'Connecting…', 'offline': 'Offline'}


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

        table = Card(self.body, 'Virtual devices', 'Everything this bridge can show in Intiface, live.')
        table.pack(fill='x')
        ttk.Button(table.actions, text='Copy list', style='Ghost.TButton', command=self.copy).pack()
        self.tree = ttk.Treeview(table.body, columns=('source', 'output', 'model', 'address', 'exposed', 'state'),
                                 show='headings', height=6, selectmode='none')
        for column, text, width, stretch in (('source', 'Device', 170, True), ('output', 'Output', 120, True),
                                             ('model', 'Shows as', 110, False), ('address', 'Address', 130, False),
                                             ('exposed', 'Exposed', 80, False), ('state', 'Intiface', 120, False)):
            self.tree.heading(column, text=text, anchor='w')
            self.tree.column(column, width=S(width), minwidth=S(60), stretch=stretch, anchor='w')
        self.tree.tag_configure('off', foreground=C.faint)
        self.tree.tag_configure('ok', foreground=C.success)
        self.tree.pack(fill='x')

        app.on('probe', self.refresh_probe)
        for topic in ('shockers', 'dg-devices', 'dg-live', 'pishock'):
            app.on(topic, self.refresh_table)
        app.on('shocker-live', lambda uid, mode: self.refresh_table())
        app.on('shocker-exposure', lambda uid, mode: self.refresh_table())
        app.on('dg-exposure', lambda a, c: self.refresh_table())
        self.refresh_probe()
        self.refresh_table()

    def rows(self):
        app = self.app
        for device in app.settings.devices:
            for mode in MODES:
                exposed = app.settings.is_enabled(device.uid, mode)
                state = app.shocker_sessions.get((device.uid, mode)) if app.pishock_running else None
                yield (f'{device.name} ({device.uid})', f'PiShock {mode}', f'Lovense {MODE_MODELS[mode][1].split()[-1]}',
                       virtual_address(device, mode), exposed, state)
        for address, device in app.ble_manager.devices.items():
            if device.kind not in (OPOSSUM, COYOTE3):
                continue
            for channel in ('A', 'B'):
                exposed = app.settings.dglab_enabled.get(address, {}).get(channel, False)
                yield (device.label, f'DG-LAB channel {channel}', f'Lovense {VIRTUAL_MODELS[device.kind][channel][1]}',
                       dg_virtual_address(address, channel), exposed, app.dg_intiface.get((address, channel)))

    def refresh_table(self):
        self.tree.delete(*self.tree.get_children())
        count = 0
        for source, output, model, address, exposed, state in self.rows():
            count += 1
            status = STATE_TEXT.get(state, '—') if exposed else '—'
            tag = 'ok' if exposed and state == 'registered' else ('' if exposed else 'off')
            self.tree.insert('', 'end', values=(source, output, model, address, 'Yes' if exposed else 'No', status),
                             tags=(tag,) if tag else ())
        self.tree.configure(height=max(2, min(12, count)))

    def refresh_probe(self):
        text, kind = self.app.probe_result
        self.result.configure(text=text)
        self.dot.set(kind)

    def copy(self):
        lines = ['Virtual Intiface devices (address → output):']
        for source, output, model, address, exposed, _ in self.rows():
            lines.append(f'{address}  {model:<14} {source} / {output}  [{"exposed" if exposed else "off"}]')
        self.app.copy_text('\n'.join(lines), 'Virtual device list')
