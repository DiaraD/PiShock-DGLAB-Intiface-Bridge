"""DG-LAB devices page: remembered controllers and pairing."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from ...dglab_output import OPOSSUM, COYOTE3, COYOTE2
from ...dglab_pawprint import PAWPRINT
from ...dglab_civet import CIVET
from ..theme import C, F, S
from ..widgets import Card, Switch, Dot, Collapsible
from .base import Page, wrap_label

SHORT_KIND = {OPOSSUM: 'Opossum (vibration)', COYOTE3: 'Coyote 3.0 (e-stim)', COYOTE2: 'Coyote 2.0 (e-stim)',
              PAWPRINT: 'Pawprint (button sensor)', CIVET: 'Civet (pressure sensor)'}


class DGLabPage(Page):
    def build(self):
        app = self.app
        # ---------------------------------------------------------- remembered
        saved = Card(self.body, 'Your controllers',
                     'Remembered controllers reconnect on launch — no pairing mode needed after the first time.')
        saved.pack(fill='x')
        auto = ttk.Frame(saved.actions, style='Card.TFrame')
        auto.pack()
        self.auto_var = tk.BooleanVar(value=app.settings.dglab_auto_connect)
        Switch(auto, self.auto_var, command=lambda: app.set_auto_connect(self.auto_var.get())).pack(side='left')
        ttk.Label(auto, text='Reconnect automatically', style='Card.TLabel').pack(side='left', padx=(S(8), 0))
        self.list_host = ttk.Frame(saved.body, style='Card.TFrame')
        self.list_host.pack(fill='x')
        self.tree = ttk.Treeview(self.list_host, columns=('label', 'kind', 'status', 'address'), show='headings',
                                 height=3, selectmode='browse')
        for column, text, width, stretch in (('label', 'Name', 170, True), ('kind', 'Type', 170, True),
                                             ('status', 'Bluetooth', 150, True), ('address', 'Address', 150, False)):
            self.tree.heading(column, text=text, anchor='w')
            self.tree.column(column, width=S(width), minwidth=S(70), stretch=stretch, anchor='w')
        self.tree.bind('<<TreeviewSelect>>', lambda e: self._selected_changed())
        self.empty = ttk.Label(self.list_host, text='No controllers yet — pair one below.', style='Muted.Card.TLabel')
        bar = ttk.Frame(saved.body, style='Card.TFrame')
        bar.pack(fill='x', pady=(S(10), 0))
        self.reconnect_btn = ttk.Button(bar, text='Reconnect', command=self._reconnect)
        self.reconnect_btn.pack(side='left')
        ttk.Button(bar, text='Reconnect all', command=lambda: app.reconnect_device(None)).pack(side='left', padx=(S(8), 0))
        # Diara: it belongs here, with the controllers. Touches only devices that aren't connected.
        ttk.Button(bar, text='Reset Bluetooth', style='Ghost.TButton',
                   command=self._reset_bluetooth).pack(side='left', padx=(S(8), 0))
        self.rename_btn = ttk.Button(bar, text='Rename', style='Ghost.TButton', command=self._start_rename)
        self.rename_btn.pack(side='left', padx=(S(8), 0))
        self.forget_btn = ttk.Button(bar, text='Forget', style='Ghost.TButton', command=self._forget)
        self.forget_btn.pack(side='right')
        self.device_auto = tk.BooleanVar(value=True)
        self.device_auto_box = ttk.Checkbutton(bar, text='Connects by itself', variable=self.device_auto,
                                               command=self._toggle_device_auto)
        self.device_auto_box.pack(side='right', padx=(0, S(10)))
        self.rename_row = ttk.Frame(saved.body, style='Card.TFrame')
        self.rename_var = tk.StringVar()
        ttk.Label(self.rename_row, text='New name', style='Small.Card.TLabel').pack(side='left')
        rename_entry = ttk.Entry(self.rename_row, textvariable=self.rename_var, width=28)
        rename_entry.pack(side='left', padx=S(8))
        rename_entry.bind('<Return>', lambda e: self._finish_rename())
        ttk.Button(self.rename_row, text='Save', command=self._finish_rename).pack(side='left')
        ttk.Button(self.rename_row, text='Cancel', style='Ghost.TButton',
                   command=lambda: self.rename_row.pack_forget()).pack(side='left', padx=(S(6), 0))
        self.last_status = wrap_label(saved.body, '', style='Small.Card.TLabel', fill='x', pady=(S(10), 0))
        self.gap()

        # ---------------------------------------------------------- pairing
        pair = Card(self.body, 'Pair a new controller', 'Only needed once per controller.')
        pair.pack(fill='x')
        steps = ttk.Frame(pair.body, style='Card.TFrame')
        steps.pack(fill='x')
        for n, text in enumerate((
                'Put the controller in pairing mode (Opossum: press the power button five times; '
                'Coyote 3.0: switch it on). Close the DG-LAB phone app — only one app can hold the Bluetooth link.',
                'Click Scan and wait a few seconds.',
                'Select the controller and click Remember & connect. Newer Coyote 3.0 firmware may ask Windows '
                'to create a Bluetooth bond.'), start=1):
            row = ttk.Frame(steps, style='Card.TFrame')
            row.pack(fill='x', pady=S(2))
            ttk.Label(row, text=f'{n}.', style='Bold.Card.TLabel', width=3).pack(side='left', anchor='n')
            wrap_label(row, text, style='Muted.Card.TLabel', side='left', fill='x', expand=True)
        scan_bar = ttk.Frame(pair.body, style='Card.TFrame')
        scan_bar.pack(fill='x', pady=(S(12), S(8)))
        self.scan_btn = ttk.Button(scan_bar, text='Scan (7 s)', style='Accent.TButton', command=app.scan_dglab)
        self.scan_btn.pack(side='left')
        self.progress = ttk.Progressbar(scan_bar, mode='indeterminate', length=S(120),
                                        style='Accent.Horizontal.TProgressbar')
        self.scan_dot = Dot(scan_bar)
        self.scan_dot.pack(side='left', padx=(S(14), S(6)))
        self.scan_status = ttk.Label(scan_bar, text='Not scanned yet', style='Muted.Card.TLabel')
        self.scan_status.pack(side='left', fill='x', expand=True)
        self.scan_status.bind('<Configure>', lambda e: self.scan_status.configure(wraplength=max(S(150), e.width)))
        self.found = ttk.Treeview(pair.body, columns=('kind', 'name', 'address'), show='headings', height=3,
                                  selectmode='browse')
        for column, text, width in (('kind', 'Type', 200), ('name', 'Advertised name', 160), ('address', 'Address', 160)):
            self.found.heading(column, text=text, anchor='w')
            self.found.column(column, width=S(width), minwidth=S(70), anchor='w')
        self.found.pack(fill='x')
        pair_bar = ttk.Frame(pair.body, style='Card.TFrame')
        pair_bar.pack(fill='x', pady=(S(10), 0))
        ttk.Button(pair_bar, text='Remember & connect', command=self._pair).pack(side='left')
        self.pair_error = ttk.Label(pair_bar, text='', style='Error.Card.TLabel')
        self.pair_error.pack(side='left', padx=(S(10), 0))

        trouble = Collapsible(pair.body, 'Controller not found? Compare two scans')
        trouble.pack(fill='x', pady=(S(14), 0))
        wrap_label(trouble.body, 'Run a baseline scan with the controller switched OFF, then switch it ON and run '
                                 'Compare. Newly appearing Bluetooth devices are listed in the activity log '
                                 '(strongest signal first). These are only candidates, not confirmed DG-LAB devices.',
                   style='Small.Card.TLabel', fill='x')
        tb = ttk.Frame(trouble.body, style='Card.TFrame')
        tb.pack(fill='x', pady=(S(8), 0))
        ttk.Button(tb, text='1 · Baseline (controller OFF)', command=lambda: app.scan_dglab('baseline')).pack(side='left')
        ttk.Button(tb, text='2 · Compare (controller ON)', command=lambda: app.scan_dglab('compare')).pack(side='left', padx=(S(8), 0))
        wrap_label(pair.body, 'Coyote 2.0 can be paired, but its output protocol is not implemented, so it does '
                              'not appear in Intiface. Forgetting a controller here does not remove the Windows '
                              'Bluetooth pairing.', style='Faint.Card.TLabel', fill='x', pady=(S(12), 0))

        app.on('dg-devices', self.refresh_saved)
        app.on('dg-live', self.refresh_status)
        app.on('dg-auto', lambda: self.auto_var.set(app.settings.dglab_auto_connect))
        app.on('scan', self.on_scan)
        app.on('log', self.on_log)
        self.refresh_saved()
        self.refresh_found()

    # ------------------------------------------------------------------
    def selected(self):
        sel = self.tree.selection()
        return sel[0] if sel else None

    def refresh_saved(self):
        app = self.app
        previous = self.selected()
        self.tree.delete(*self.tree.get_children())
        rows = dict(app.ble_manager.devices)
        # Show a pairing attempt that is not remembered yet.
        for address, manager in app.ble_manager.managers.items():
            if address not in rows and app.dg_status.get(address):
                rows[address] = None
        for address, device in rows.items():
            label = device.label if device else '(pairing…)'
            kind = SHORT_KIND.get(device.kind, device.kind) if device else ''
            if address in getattr(app.ble_manager, 'manual', ()):
                kind += ' · on Reconnect only'
            self.tree.insert('', 'end', iid=address, values=(label, kind, app.dg_status.get(address, 'Disconnected'),
                                                             address))
        ids = self.tree.get_children()
        self.tree.configure(height=max(1, min(5, len(ids))))
        self.tree.pack_forget()
        self.empty.pack_forget()
        if ids:
            self.tree.pack(fill='x')
        else:
            self.empty.pack(anchor='w')
        target = previous if previous in ids else (ids[0] if ids else None)
        if target:
            self.tree.selection_set(target)
        self._selected_changed()

    def refresh_status(self):
        for address in self.tree.get_children():
            values = list(self.tree.item(address, 'values'))
            values[2] = self.app.dg_status.get(address, 'Disconnected')
            self.tree.item(address, values=values)

    def _selected_changed(self):
        has = bool(self.selected() and self.selected() in self.app.ble_manager.devices)
        for button in (self.reconnect_btn, self.rename_btn, self.forget_btn, self.device_auto_box):
            button.state(['!disabled' if has else 'disabled'])
        if has:
            self.device_auto.set(self.selected() not in getattr(self.app.ble_manager, 'manual', ()))
        if not has:
            self.rename_row.pack_forget()

    def _toggle_device_auto(self):
        if self.selected():
            self.app.set_device_auto(self.selected(), self.device_auto.get())

    def _reset_bluetooth(self):
        if self.app.hub.bluetooth_reset():
            self.app.log('Bluetooth reset: reconnecting the session\'s devices that aren\'t connected, one by one; '
                         'connected ones are left alone', source='dglab')

    def _reconnect(self):
        if self.selected():
            self.app.reconnect_device(self.selected())

    def _forget(self):
        if self.selected():
            self.app.forget_device(self.selected())

    def _start_rename(self):
        address = self.selected()
        device = self.app.ble_manager.devices.get(address)
        if device:
            self.rename_var.set(device.label)
            self.rename_row.pack(fill='x', pady=(S(10), 0), before=self.last_status)

    def _finish_rename(self):
        address = self.selected()
        if address:
            self.app.rename_device(address, self.rename_var.get())
        self.rename_row.pack_forget()

    def refresh_found(self):
        self.found.delete(*self.found.get_children())
        for index, dev in enumerate(self.app.ble_candidates):
            self.found.insert('', 'end', iid=str(index), values=(SHORT_KIND.get(dev.device_type, dev.device_type),
                                                                 dev.name, dev.address))
        if self.app.ble_candidates:
            self.found.selection_set('0')

    def _pair(self):
        sel = self.found.selection()
        if not sel:
            self.pair_error.configure(text='Scan first, then select a controller in the list.')
            return
        self.pair_error.configure(text='')
        self.app.pair_device(self.app.ble_candidates[int(sel[0])])

    def on_scan(self, text, kind):
        running = self.app.ble_scan_running
        self.scan_status.configure(text=text)
        self.scan_dot.set(kind)
        self.scan_btn.state(['disabled' if running else '!disabled'])
        if running:
            self.progress.pack(side='left', padx=(S(14), 0), after=self.scan_btn)
            self.progress.start(12)
        else:
            self.progress.stop()
            self.progress.pack_forget()
            self.refresh_found()

    def on_log(self, entry):
        stamp, message, source, level = entry
        if source == 'dglab':
            self.last_status.configure(text=f'Latest: {message}',
                                       style='Error.Card.TLabel' if level in ('warn', 'error') else 'Small.Card.TLabel')
