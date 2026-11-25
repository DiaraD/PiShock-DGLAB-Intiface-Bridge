"""PiShock page: account, shockers + exposure, timing and limits."""
from __future__ import annotations

import sys
import tkinter as tk
from tkinter import ttk

from ...intiface import MODE_MODELS, virtual_address
from ...models import MODES
from ..app import TIMING_FIELDS
from ..theme import C, F, S, MODE_COLOURS
from ..widgets import Card, Switch, DraggableValue, Tooltip, Collapsible, section_label
from .base import Page, wrap_label


class PiShockPage(Page):
    def build(self):
        app = self.app
        # ---------------------------------------------------------- account
        account = Card(self.body, 'Account',
                       'Stays on this PC. The API key is encrypted with Windows (DPAPI) and never written to logs.')
        account.pack(fill='x')
        grid = ttk.Frame(account.body, style='Card.TFrame')
        grid.pack(fill='x')
        grid.columnconfigure(1, weight=1)
        rows = (('Username', 'username', ''), ('API key', 'api_key', '•'),
                ('User ID', 'user_id', ''))
        for row, (label, key, show) in enumerate(rows):
            ttk.Label(grid, text=label, style='Muted.Card.TLabel').grid(row=row, column=0, sticky='w',
                                                                        padx=(0, S(14)), pady=S(4))
            entry = ttk.Entry(grid, textvariable=app.vars[key], show=show)
            entry.grid(row=row, column=1, sticky='ew', pady=S(4))
            if key == 'api_key':
                self.key_entry = entry
                extra = ttk.Frame(grid, style='Card.TFrame')
                extra.grid(row=row, column=2, sticky='w', padx=(S(10), 0))
                self.show_key = tk.BooleanVar(value=False)
                ttk.Checkbutton(extra, text='Show', variable=self.show_key,
                                command=lambda: self.key_entry.configure(show='' if self.show_key.get() else '•')
                                ).pack(side='left')
                self.key_badge = ttk.Label(extra, text='', style='Ok.Card.TLabel')
                self.key_badge.pack(side='left', padx=(S(10), 0))
            if key == 'user_id':
                hint = ttk.Label(grid, text='optional — fill in if the automatic lookup fails',
                                 style='Faint.Card.TLabel')
                hint.grid(row=row, column=2, sticky='w', padx=(S(10), 0))
        bar = ttk.Frame(account.body, style='Card.TFrame')
        bar.pack(fill='x', pady=(S(12), 0))
        self.save_button = ttk.Button(bar, text='Save', command=app.save_form)
        self.save_button.pack(side='left')
        self.connect_button = ttk.Button(bar, text='Connect', style='Accent.TButton', command=app.toggle_pishock)
        self.connect_button.pack(side='left', padx=(S(8), 0))
        ttk.Button(bar, text='Forget saved key', style='Ghost.TButton', command=app.forget_key).pack(side='left', padx=(S(8), 0))
        self.dirty_label = ttk.Label(bar, text='', style='Warn.Card.TLabel')
        self.dirty_label.pack(side='right')
        self.gap()

        # ---------------------------------------------------------- shockers
        shockers = Card(self.body, 'Shockers',
                        'Each shocker can appear in Intiface as up to three independent devices.')
        shockers.pack(fill='x')
        top = ttk.Frame(shockers.body, style='Card.TFrame')
        top.pack(fill='x')
        self.tree = ttk.Treeview(top, columns=('name', 'hub', 'ids', 'modes'), show='headings',
                                 height=4, selectmode='browse')
        for column, text, width, stretch in (('name', 'Shocker', 180, True), ('hub', 'Hub', 140, True),
                                             ('ids', 'Hub : Shocker ID', 130, False),
                                             ('modes', 'Exposed in Intiface', 220, True)):
            self.tree.heading(column, text=text, anchor='w')
            self.tree.column(column, width=S(width), minwidth=S(70), stretch=stretch, anchor='w')
        self.tree.pack(side='left', fill='x', expand=True)
        self.tree.bind('<<TreeviewSelect>>', lambda e: self.refresh_selected())
        actions = ttk.Frame(shockers.body, style='Card.TFrame')
        actions.pack(fill='x', pady=(S(10), 0))
        self.test_beep = ttk.Button(actions, text='Test beep', command=lambda: self._test('beep'))
        self.test_beep.pack(side='left')
        self.test_vib = ttk.Button(actions, text='Test vibration', command=lambda: self._test('vibration'))
        self.test_vib.pack(side='left', padx=(S(8), 0))
        Tooltip(self.test_beep, 'Sends one beep to the selected ID to check it is the right shocker. '
                                'A broker acknowledgement does not prove the hardware beeped.')
        ttk.Button(actions, text='Remove', style='Ghost.TButton', command=self._remove).pack(side='right')

        self.detail = ttk.Frame(shockers.body, style='Card.TFrame')
        self.detail.pack(fill='x', pady=(S(14), 0))
        section_label(self.detail, 'Expose selected shocker as').pack(anchor='w', pady=(0, S(6)))
        self.mode_vars = {}
        self.mode_addr = {}
        for mode in MODES:
            row = ttk.Frame(self.detail, style='Card.TFrame')
            row.pack(fill='x', pady=S(3))
            var = tk.BooleanVar(value=False)
            self.mode_vars[mode] = var
            Switch(row, var, on_colour=MODE_COLOURS[mode], command=lambda m=mode: self._toggle(m)).pack(side='left')
            ttk.Label(row, text=mode.title(), style='Bold.Card.TLabel', width=10).pack(side='left', padx=(S(10), 0))
            label = ttk.Label(row, text='', style='Mono.Card.TLabel')
            label.pack(side='left')
            self.mode_addr[mode] = label
        wrap_label(self.detail, 'Intiface shows these as Lovense Hush / Lush / Domi — compatibility labels only, '
                                'so you can tell them apart and rename them in Intiface.',
                   style='Faint.Card.TLabel', fill='x', pady=(S(6), 0))

        add = Collapsible(shockers.body, 'Add a shocker by ID')
        add.pack(fill='x', pady=(S(14), 0))
        form = ttk.Frame(add.body, style='Card.TFrame')
        form.pack(fill='x')
        self.add_vars = {k: tk.StringVar() for k in ('client', 'shocker', 'name')}
        for col, (label, key, width) in enumerate((('Hub ID (clientId)', 'client', 12),
                                                   ('Shocker ID', 'shocker', 12), ('Name', 'name', 22))):
            box = ttk.Frame(form, style='Card.TFrame')
            box.pack(side='left', padx=(0, S(10)))
            ttk.Label(box, text=label, style='Small.Card.TLabel').pack(anchor='w')
            ttk.Entry(box, textvariable=self.add_vars[key], width=width).pack(anchor='w')
        ttk.Button(form, text='Add', command=self._add).pack(side='left', anchor='s')
        self.add_error = ttk.Label(add.body, text='', style='Error.Card.TLabel')
        self.add_error.pack(anchor='w', pady=(S(4), 0))
        wrap_label(add.body, 'Use the numeric hub (clientId) and shocker IDs — not the names shown in the '
                             'PiShock app. Devices are also discovered automatically when you connect.',
                   style='Faint.Card.TLabel', fill='x')
        self.gap()

        # ---------------------------------------------------------- timing
        timing = Card(self.body, 'Output timing & limits',
                      'Applied to commands sent to PiShock. Hover a name for details.')
        timing.pack(fill='x')
        groups = ttk.Frame(timing.body, style='Card.TFrame')
        groups.pack(fill='x')
        names = []
        for field in TIMING_FIELDS:
            if field[6] not in names:
                names.append(field[6])
        for col, group in enumerate(names):
            groups.columnconfigure(col, weight=1, uniform='g')
            box = ttk.Frame(groups, style='Card.TFrame')
            box.grid(row=0, column=col, sticky='nw', padx=(0 if col == 0 else S(16), 0))
            section_label(box, group).pack(anchor='w', pady=(0, S(6)))
            for key, label, unit, low, high, step, grp, help_text in TIMING_FIELDS:
                if grp != group:
                    continue
                row = ttk.Frame(box, style='Card.TFrame')
                row.pack(fill='x', pady=S(3))
                name = ttk.Label(row, text=label, style='Card.TLabel', width=17)
                name.pack(side='left')
                Tooltip(name, help_text)
                DraggableValue(row, app.vars[key], low, high, step, width=6, unit=unit).pack(side='left')
        wrap_label(timing.body,
                   'Vibration: newest non-zero input, jitter-tolerant and rate-limited; repeats only while fresh '
                   'input arrives. Beep: fires at or above its trigger after the cooldown. Shock: one command with '
                   'the full duration per accepted trigger; the cooldown starts after it ends. The bridge never '
                   'sends an automatic PiShock STOP — not on slider release, mode change, disconnect or error.',
                   style='Faint.Card.TLabel', fill='x', pady=(S(12), 0))
        bottom = ttk.Frame(timing.body, style='Card.TFrame')
        bottom.pack(fill='x', pady=(S(10), 0))
        self.save_button2 = ttk.Button(bottom, text='Save', command=app.save_form)
        self.save_button2.pack(side='left')
        self.dirty_label2 = ttk.Label(bottom, text='', style='Warn.Card.TLabel')
        self.dirty_label2.pack(side='left', padx=(S(10), 0))

        app.on('shockers', self.refresh_tree)
        app.on('shocker-exposure', lambda uid, mode: self.refresh_tree())
        app.on('pishock', self.refresh_status)
        app.on('form-dirty', self.refresh_dirty)
        app.on('credentials', self.refresh_credentials)
        self.refresh_tree()
        self.refresh_status()
        self.refresh_dirty(app.form_dirty)
        self.refresh_credentials()

    # ------------------------------------------------------------------
    def selected(self):
        sel = self.tree.selection()
        return sel[0] if sel else None

    def refresh_tree(self):
        app = self.app
        previous = self.selected()
        self.tree.delete(*self.tree.get_children())
        for d in app.settings.devices:
            modes = ', '.join(m.title() for m in MODES if app.settings.is_enabled(d.uid, m)) or '—'
            self.tree.insert('', 'end', iid=d.uid, values=(d.name + (' (paused)' if d.paused else ''),
                                                           d.hub_name, d.uid, modes))
        ids = self.tree.get_children()
        self.tree.configure(height=max(2, min(6, len(ids))))
        target = previous if previous in ids else (ids[0] if ids else None)
        if target:
            self.tree.selection_set(target)
        self.refresh_selected()

    def refresh_selected(self):
        app = self.app
        uid = self.selected()
        device = next((d for d in app.settings.devices if d.uid == uid), None)
        for mode in MODES:
            self.mode_vars[mode].set(bool(device and app.settings.is_enabled(device.uid, mode)))
            self.mode_addr[mode].configure(
                text=f'{MODE_MODELS[mode][1]}  ·  {virtual_address(device, mode)}' if device else '—')
        self.refresh_status()

    def refresh_status(self):
        app = self.app
        running = app.pishock_running
        self.connect_button.configure(text='Disconnect' if running else 'Connect',
                                      style='TButton' if running else 'Accent.TButton')
        connected = bool(running and app.service and app.service.broker and app.service.broker.connected)
        state = '!disabled' if connected and self.selected() else 'disabled'
        self.test_beep.state([state])
        self.test_vib.state([state])

    def refresh_dirty(self, dirty):
        text = 'Unsaved changes' if dirty else ''
        self.dirty_label.configure(text=text)
        self.dirty_label2.configure(text=text)
        style = 'Accent.TButton' if dirty else 'TButton'
        self.save_button.configure(style=style)
        self.save_button2.configure(style=style)

    def refresh_credentials(self):
        if self.app.saved_key:
            self.key_badge.configure(text='✓ saved key in use — leave blank to keep it'
                                     if sys.platform == 'win32' else '✓ key held for this session',
                                     style='Ok.Card.TLabel')
        else:
            self.key_badge.configure(text='no saved key', style='Faint.Card.TLabel')

    def _toggle(self, mode):
        uid = self.selected()
        if not uid:
            self.mode_vars[mode].set(False)
            return
        self.app.set_mode_exposed(uid, mode, self.mode_vars[mode].get())

    def _test(self, kind):
        uid = self.selected()
        if uid:
            self.app.test_shocker(uid, kind)

    def _remove(self):
        uid = self.selected()
        if uid:
            self.app.remove_shocker(uid)

    def _add(self):
        try:
            client = int(self.add_vars['client'].get().strip())
            shocker = int(self.add_vars['shocker'].get().strip())
            if client <= 0 or shocker <= 0:
                raise ValueError
        except ValueError:
            self.add_error.configure(text='Hub ID and shocker ID must be positive whole numbers.')
            return
        self.add_error.configure(text='')
        if self.app.add_shocker(client, shocker, self.add_vars['name'].get().strip()):
            for var in self.add_vars.values():
                var.set('')
            self.tree.selection_set(f'{client}:{shocker}')
