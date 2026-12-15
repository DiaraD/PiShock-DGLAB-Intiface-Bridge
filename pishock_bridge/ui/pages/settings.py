"""Settings page: PiShock timing & limits, appearance and files."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from ...models import config_directory
from ..app import TIMING_FIELDS
from ..theme import C, F, S
from ..widgets import Card, Stepper, Tooltip, Segmented, Switch, section_label
from .base import Page, wrap_label


def _fmt(step):
    def fmt(value):
        if step >= 1:
            return str(int(round(value)))
        return f'{value:.2f}'.rstrip('0').rstrip('.') or '0'
    return fmt


class SettingsPage(Page):
    def build(self):
        app = self.app
        timing = Card(self.body, 'PiShock timing & limits',
                      'Applied to every command sent to PiShock. Hover a name for details. Any value may be 0.')
        timing.pack(fill='x')
        ttk.Button(timing.actions, text='Reset to defaults', style='Ghost.TButton',
                   command=app.reset_timing_defaults).pack()
        groups = tk.Frame(timing.body, bg=C.surface)
        groups.pack(fill='x')
        names = []
        for field in TIMING_FIELDS:
            if field[6] not in names:
                names.append(field[6])
        for col, group in enumerate(names):
            groups.columnconfigure(col, weight=1, uniform='g')
            box = tk.Frame(groups, bg=C.surface)
            box.grid(row=0, column=col, sticky='nw', padx=(0 if col == 0 else S(18), 0))
            section_label(box, group).pack(anchor='w', pady=(0, S(8)))
            for key, label, unit, low, high, step, grp, help_text in TIMING_FIELDS:
                if grp != group:
                    continue
                row = tk.Frame(box, bg=C.surface)
                row.pack(fill='x', pady=S(4))
                name = tk.Label(row, text=label, bg=C.surface, fg=C.text, font=F.base, width=16, anchor='w')
                name.pack(side='left')
                Tooltip(name, help_text)
                Stepper(row, app.vars[key], low, high, step, unit=unit, width=5, fmt=_fmt(step)).pack(side='left')
        wrap_label(timing.body,
                   'Defaults: vibration 2 s, beep 2 s with a 2 s cooldown, shock 4 s with a 1 s cooldown. '
                   'A duration of 0 (or max shock 0 %) means that output is not sent; max duration 0 means no '
                   'extra cap. Independently of these settings the bridge keeps about 0.8 s between consecutive '
                   'PiShock commands to one shocker, so the hub is not flooded. The bridge never sends an '
                   'automatic PiShock STOP.', style='Faint.Card.TLabel', fill='x', pady=(S(14), 0))
        bottom = ttk.Frame(timing.body, style='Card.TFrame')
        bottom.pack(fill='x', pady=(S(10), 0))
        self.save_button = ttk.Button(bottom, text='Save', command=app.save_form)
        self.save_button.pack(side='left')
        self.dirty_label = ttk.Label(bottom, text='', style='Warn.Card.TLabel')
        self.dirty_label.pack(side='left', padx=(S(10), 0))
        self.gap()

        start = Card(self.body, 'Startup')
        start.pack(fill='x')
        row = tk.Frame(start.body, bg=C.surface)
        row.pack(fill='x')
        self.autoconnect = tk.BooleanVar(value=app.settings.pishock_autoconnect)
        Switch(row, self.autoconnect, command=lambda: app.set_autoconnect(self.autoconnect.get())).pack(side='left')
        tk.Label(row, text='Connect to PiShock when the app starts', bg=C.surface, fg=C.text,
                 font=F.base).pack(side='left', padx=(S(8), 0))
        wrap_label(start.body, 'Uses the saved username and API key. DG-LAB controllers always reconnect by '
                               'themselves. Also used by headless mode (python main.py --headless).',
                   style='Faint.Card.TLabel', fill='x', pady=(S(6), 0))
        self.gap()

        look = Card(self.body, 'Appearance')
        look.pack(fill='x')
        row = tk.Frame(look.body, bg=C.surface)
        row.pack(fill='x')
        tk.Label(row, text='Theme', bg=C.surface, fg=C.text, font=F.base, width=16, anchor='w').pack(side='left')
        Segmented(row, [('dark', 'Dark'), ('light', 'Light')], 'dark' if C.dark else 'light',
                  lambda value: app.set_theme(value == 'dark'), bg=C.surface).pack(side='left')
        self.gap()

        files = Card(self.body, 'Files')
        files.pack(fill='x')
        row = tk.Frame(files.body, bg=C.surface)
        row.pack(fill='x')
        tk.Label(row, text=str(config_directory()), bg=C.surface, fg=C.muted, font=F.mono).pack(side='left')
        ttk.Button(row, text='Open folder', style='Small.TButton', command=app.open_log_folder).pack(side='right')
        wrap_label(files.body, 'settings.json (no API key — that is encrypted separately by Windows) and '
                               'bridge.log live here.', style='Faint.Card.TLabel', fill='x', pady=(S(6), 0))

        app.on('form-dirty', self.refresh_dirty)
        self.refresh_dirty(app.form_dirty)

    def refresh_dirty(self, dirty):
        self.dirty_label.configure(text='Unsaved changes' if dirty else '')
        self.save_button.configure(style='Accent.TButton' if dirty else 'TButton')
