"""Control page: let other tools drive outputs (WebSocket API, OSC, scenes)."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from ...hub.ids import dglab_output, pishock_output
from ...dglab_output import OUTPUT_KINDS
from ...models import MODES
from ..theme import C, F, S
from ..widgets import Card, Switch, Tooltip, Chip
from .base import Page, wrap_label


def _int(text: str, name: str) -> int:
    try:
        return int(str(text).strip())
    except ValueError:
        raise ValueError(f'{name} must be a whole number') from None


class ControlPage(Page):
    def build(self):
        app = self.app
        intro = Card(self.body, 'External control',
                     'Other programs can drive the outputs you allow here — a scene player, a game, '
                     'TouchDesigner, VRChat or your own script. Intiface keeps working alongside; when several '
                     'sources drive one output, the highest level wins.')
        intro.pack(fill='x')
        ttk.Button(intro.actions, text='Release all external', style='Danger.TButton',
                   command=app.release_all_external).pack()
        wrap_label(intro.body, 'Everything is off until you allow an output below. The same PiShock rules apply as '
                               'for Intiface (max shock, durations, cooldowns, 0.8 s spacing, no automatic STOP). '
                               'Levels from a program are released when it disconnects or a scene ends. '
                               '“Release all external” also sends a PiShock STOP, which cuts a running pulse.',
                   fill='x')
        self.gap()

        # ------------------------------------------------------------ outputs
        outputs = Card(self.body, 'Outputs', 'Allow external control per output. “Expose” on the Dashboard is '
                                             'only for Intiface; this switch is only for the API, OSC and scenes.')
        outputs.pack(fill='x')
        ttk.Button(outputs.actions, text='Copy IDs', style='Ghost.TButton', command=self.copy_ids).pack()
        self.table = tk.Frame(outputs.body, bg=C.surface)
        self.table.pack(fill='x')
        self.gap()

        # ------------------------------------------------------------ API
        api = Card(self.body, 'WebSocket API', 'JSON over a local WebSocket: list devices, set levels, pulses, '
                                               'waveforms, play scenes, and receive Pawprint/scene events.')
        api.pack(fill='x')
        self.api_on = tk.BooleanVar(value=app.settings.api_enabled)
        Switch(api.actions, self.api_on, command=lambda: app.apply_control_settings(
            api_enabled=self.api_on.get())).pack(side='right')
        grid = tk.Frame(api.body, bg=C.surface)
        grid.pack(fill='x')
        self.api_port = tk.StringVar(value=str(app.settings.api_port))
        self._field(grid, 0, 'Port', self.api_port, 7)
        tk.Label(grid, text='Token', bg=C.surface, fg=C.muted, font=F.base, width=12, anchor='w').grid(
            row=1, column=0, sticky='w', pady=S(3))
        self.token_label = tk.Label(grid, text='', bg=C.surface, fg=C.text, font=F.mono, anchor='w')
        self.token_label.grid(row=1, column=1, sticky='w')
        buttons = tk.Frame(grid, bg=C.surface)
        buttons.grid(row=1, column=2, sticky='w', padx=(S(8), 0))
        ttk.Button(buttons, text='Copy', style='Small.TButton', command=self.copy_token).pack(side='left')
        ttk.Button(buttons, text='New token', style='Small.TButton', command=app.new_api_token).pack(
            side='left', padx=(S(6), 0))
        row = tk.Frame(api.body, bg=C.surface)
        row.pack(fill='x', pady=(S(8), 0))
        ttk.Button(row, text='Save', command=self.save_api).pack(side='left')
        ttk.Button(row, text='Copy connection info', style='Ghost.TButton', command=self.copy_api).pack(
            side='left', padx=(S(8), 0))
        self.api_chip = Chip(row)
        self.api_chip.pack(side='right')
        self.api_status = wrap_label(api.body, '', style='Small.Card.TLabel', fill='x', pady=(S(6), 0))
        self.gap()

        # ------------------------------------------------------------ HTTP
        http = Card(self.body, 'HTTP', 'Plain web requests for tools without WebSockets (Streamer.bot, '
                                       'Home Assistant, curl). Same token and request types; no events.')
        http.pack(fill='x')
        self.http_on = tk.BooleanVar(value=app.settings.http_enabled)
        Switch(http.actions, self.http_on, command=lambda: app.apply_control_settings(
            http_enabled=self.http_on.get())).pack(side='right')
        grid = tk.Frame(http.body, bg=C.surface)
        grid.pack(fill='x')
        self.http_port = tk.StringVar(value=str(app.settings.http_port))
        self._field(grid, 0, 'Port', self.http_port, 7)
        row = tk.Frame(http.body, bg=C.surface)
        row.pack(fill='x', pady=(S(8), 0))
        ttk.Button(row, text='Save', command=self.save_http).pack(side='left')
        ttk.Button(row, text='Copy curl example', style='Ghost.TButton', command=self.copy_curl).pack(
            side='left', padx=(S(8), 0))
        self.http_chip = Chip(row)
        self.http_chip.pack(side='right')
        self.http_status = wrap_label(http.body, '', style='Small.Card.TLabel', fill='x', pady=(S(6), 0))
        wrap_label(http.body, 'Levels set over HTTP hold until changed, released, or the OSC/HTTP hold time '
                              'passes. A PiShock vibration set over HTTP repeats only during that hold time '
                              '(one command if it is 0).', style='Faint.Card.TLabel', fill='x', pady=(S(4), 0))
        self.gap()

        # ------------------------------------------------------------ OSC
        osc = Card(self.body, 'OSC', 'UDP messages, e.g. /bridge/dglab/<address>/A 0.5 (0–1) or VRChat avatar '
                                     'parameters mapped below. Sensor and scene events are sent back.')
        osc.pack(fill='x')
        self.osc_on = tk.BooleanVar(value=app.settings.osc_enabled)
        Switch(osc.actions, self.osc_on, command=lambda: app.apply_control_settings(
            osc_enabled=self.osc_on.get())).pack(side='right')
        grid = tk.Frame(osc.body, bg=C.surface)
        grid.pack(fill='x')
        self.osc_listen = tk.StringVar(value=str(app.settings.osc_listen_port))
        self.osc_host = tk.StringVar(value=app.settings.osc_send_host)
        self.osc_send = tk.StringVar(value=str(app.settings.osc_send_port))
        self.osc_hold = tk.StringVar(value=f'{app.settings.osc_hold_seconds:g}')
        self._field(grid, 0, 'Listen port', self.osc_listen, 7)
        self._field(grid, 1, 'Send to', self.osc_host, 16)
        self._field(grid, 2, 'Send port', self.osc_send, 7, '0 = do not send')
        self._field(grid, 3, 'Hold (s)', self.osc_hold, 7,
                    '0 = an OSC level holds until changed; otherwise it is released after this long '
                    'without a new message')
        section = tk.Label(osc.body, text='VRChat avatar parameters → outputs (one per line: Name = output id)',
                           bg=C.surface, fg=C.muted, font=F.small, anchor='w')
        section.pack(fill='x', pady=(S(10), S(4)))
        self.avatar = tk.Text(osc.body, height=4, bg=C.surface2, fg=C.text, insertbackground=C.text,
                              font=F.mono, relief='flat', highlightthickness=1, highlightbackground=C.border,
                              wrap='none')
        self.avatar.pack(fill='x')
        self.avatar.insert('1.0', '\n'.join(f'{k} = {v}' for k, v in app.settings.osc_avatar_map.items()))
        row = tk.Frame(osc.body, bg=C.surface)
        row.pack(fill='x', pady=(S(8), 0))
        ttk.Button(row, text='Save', command=self.save_osc).pack(side='left')
        self.osc_chip = Chip(row)
        self.osc_chip.pack(side='right')
        self.osc_status = wrap_label(osc.body, '', style='Small.Card.TLabel', fill='x', pady=(S(6), 0))
        self.gap()

        # ------------------------------------------------------------ network
        net = Card(self.body, 'Network')
        net.pack(fill='x')
        self.lan = tk.BooleanVar(value=app.settings.allow_lan)
        row = tk.Frame(net.body, bg=C.surface)
        row.pack(fill='x')
        Switch(row, self.lan, command=lambda: app.apply_control_settings(allow_lan=self.lan.get())).pack(
            side='left')
        tk.Label(row, text='Allow other computers on my network (API and OSC)', bg=C.surface, fg=C.text,
                 font=F.base).pack(side='left', padx=(S(8), 0))
        wrap_label(net.body, 'Off: only programs on this PC can connect (127.0.0.1). On: anyone on your network '
                             'can reach the ports — the API still needs the token, but OSC has no password. '
                             'Windows may ask to allow the app through the firewall.',
                   style='Faint.Card.TLabel', fill='x', pady=(S(6), 0))

        for topic in ('shockers', 'dg-devices', 'external'):
            app.on(topic, self.refresh_table)
        app.on('server', self.refresh_server)
        self.refresh_table()
        self.refresh_server()

    def on_show(self):
        self.refresh_server()

    def _field(self, grid, row, label, var, width, tip=None):
        name = tk.Label(grid, text=label, bg=C.surface, fg=C.muted, font=F.base, width=12, anchor='w')
        name.grid(row=row, column=0, sticky='w', pady=S(3))
        ttk.Entry(grid, textvariable=var, width=width).grid(row=row, column=1, sticky='w')
        if tip:
            Tooltip(name, tip)

    # ---------------------------------------------------------------- outputs
    def outputs(self):
        app = self.app
        for device in app.settings.devices:
            for mode in MODES:
                yield pishock_output(device.uid, mode), device.name, f'PiShock {mode}'
        for address, device in app.ble_manager.devices.items():
            if device.kind in OUTPUT_KINDS:
                for channel in ('A', 'B'):
                    yield dglab_output(address, channel), device.label, f'Channel {channel}'

    def refresh_table(self):
        for child in self.table.winfo_children():
            child.destroy()
        for col, text in enumerate(('Allow', 'Device', 'Output', 'ID for API / OSC / scenes')):
            tk.Label(self.table, text=text, bg=C.surface, fg=C.faint, font=F.small, anchor='w').grid(
                row=0, column=col, sticky='w', padx=(0, S(14)), pady=(0, S(6)))
        self.table.columnconfigure(3, weight=1)
        rows = list(self.outputs())
        if not rows:
            tk.Label(self.table, text='Nothing yet — add a shocker or pair a DG-LAB controller.', bg=C.surface,
                     fg=C.muted, font=F.base).grid(row=1, column=0, columnspan=4, sticky='w')
        for index, (output, device, name) in enumerate(rows, start=1):
            allowed = self.app.settings.external_allowed(output.settings_key)
            var = tk.BooleanVar(value=allowed)
            Switch(self.table, var, command=lambda o=output.public, v=var: self.app.set_external(o, v.get()),
                   on_colour=C.warning if 'shock' in output.public else None).grid(
                row=index, column=0, sticky='w', padx=(0, S(14)), pady=S(3))
            fg = C.text if allowed else C.faint
            tk.Label(self.table, text=device, bg=C.surface, fg=fg, font=F.base, anchor='w').grid(
                row=index, column=1, sticky='w', padx=(0, S(14)))
            tk.Label(self.table, text=name, bg=C.surface, fg=fg, font=F.base, anchor='w').grid(
                row=index, column=2, sticky='w', padx=(0, S(14)))
            tk.Label(self.table, text=output.public, bg=C.surface, fg=C.muted, font=F.mono, anchor='w').grid(
                row=index, column=3, sticky='w')

    def copy_ids(self):
        lines = [f'{o.public}   {d} / {n}   [{"allowed" if self.app.settings.external_allowed(o.settings_key) else "off"}]'
                 for o, d, n in self.outputs()]
        lines += [s['id'] + '   ' + s['name'] for s in self.app.hub.describe_sensors()]
        self.app.copy_text('\n'.join(lines) or '(no outputs)', 'Output IDs')

    # ---------------------------------------------------------------- API / OSC
    def save_api(self):
        try:
            port = _int(self.api_port.get(), 'API port')
        except ValueError as exc:
            self.app.set_error(str(exc))
            return
        self.app.apply_control_settings(api_port=port, api_enabled=self.api_on.get())

    def save_osc(self):
        mapping = {}
        try:
            for number, line in enumerate(self.avatar.get('1.0', 'end').splitlines(), start=1):
                if not line.strip() or line.strip().startswith('#'):
                    continue
                name, sep, target = line.partition('=')
                if not sep or not name.strip() or not target.strip():
                    raise ValueError(f'Avatar parameter line {number}: write "Name = output id"')
                mapping[name.strip()] = target.strip()
            hold = float(self.osc_hold.get().strip().replace(',', '.') or 0)
            changes = dict(osc_listen_port=_int(self.osc_listen.get(), 'Listen port'),
                           osc_send_host=self.osc_host.get().strip(),
                           osc_send_port=_int(self.osc_send.get() or 0, 'Send port') or 0,
                           osc_hold_seconds=hold, osc_avatar_map=mapping, osc_enabled=self.osc_on.get())
        except ValueError as exc:
            self.app.set_error(str(exc))
            return
        self.app.apply_control_settings(**changes)

    def save_http(self):
        try:
            port = _int(self.http_port.get(), 'HTTP port')
        except ValueError as exc:
            self.app.set_error(str(exc))
            return
        self.app.apply_control_settings(http_port=port, http_enabled=self.http_on.get())

    def copy_curl(self):
        s = self.app.settings
        host = '<this PC’s IP>' if s.allow_lan else '127.0.0.1'
        output = next((o.public for o, _d, _n in self.outputs() if s.external_allowed(o.settings_key)),
                      'dglab:AA:BB:CC:DD:EE:FF:A')
        self.app.copy_text(
            f'curl -H "Authorization: Bearer {s.api_token}" http://{host}:{s.http_port}/v1/status\n'
            f'curl -X POST -H "Authorization: Bearer {s.api_token}" -H "Content-Type: application/json" '
            f'-d "{{\\"output\\": \\"{output}\\", \\"intensity\\": 30, \\"seconds\\": 1}}" '
            f'http://{host}:{s.http_port}/v1/output.pulse', 'curl example')

    def copy_token(self):
        if self.app.settings.api_token:
            self.app.copy_text(self.app.settings.api_token, 'API token')

    def copy_api(self):
        s = self.app.settings
        host = '<this PC’s IP>' if s.allow_lan else '127.0.0.1'
        self.app.copy_text(f'ws://{host}:{s.api_port}\nFirst message: '
                           f'{{"type": "hello", "token": "{s.api_token}", "name": "my tool"}}', 'API connection info')

    def refresh_server(self):
        app = self.app
        s = app.settings
        self.api_on.set(s.api_enabled)
        self.osc_on.set(s.osc_enabled)
        self.lan.set(s.allow_lan)
        token = s.api_token
        self.token_label.configure(text=(token[:4] + '•' * 10) if token else 'created when you turn the API or HTTP on')
        status = app.server_status or (app.hub.server.status() if app.hub.server else {})
        api = status.get('api', {})
        if not s.api_enabled:
            self.api_chip.set('Off', 'off')
            self.api_status.configure(text='')
        elif api.get('error'):
            self.api_chip.set('Error', 'error')
            self.api_status.configure(text=api['error'])
        elif api.get('port'):
            clients = api.get('clients', [])
            self.api_chip.set(f'{len(clients)} connected' if clients else 'Listening', 'ok')
            names = ', '.join(c['name'] for c in clients)
            self.api_status.configure(text=f'ws://{"0.0.0.0" if s.allow_lan else "127.0.0.1"}:{api["port"]}'
                                           + (f' · {names}' if names else ''))
        else:
            self.api_chip.set('Starting', 'busy')
        http = status.get('http', {})
        self.http_on.set(s.http_enabled)
        if not s.http_enabled:
            self.http_chip.set('Off', 'off')
            self.http_status.configure(text='')
        elif http.get('error'):
            self.http_chip.set('Error', 'error')
            self.http_status.configure(text=http['error'])
        elif http.get('port'):
            self.http_chip.set('Listening', 'ok')
            self.http_status.configure(text=f'http://{"0.0.0.0" if s.allow_lan else "127.0.0.1"}:{http["port"]}/v1/…')
        else:
            self.http_chip.set('Starting', 'busy')
        osc = status.get('osc', {})
        if not s.osc_enabled:
            self.osc_chip.set('Off', 'off')
            self.osc_status.configure(text='')
        elif osc.get('error'):
            self.osc_chip.set('Error', 'error')
            self.osc_status.configure(text=osc['error'])
        elif osc.get('port'):
            self.osc_chip.set('Listening', 'ok')
            self.osc_status.configure(text=f'UDP {osc["port"]}' + (
                f' · events to {s.osc_send_host}:{s.osc_send_port}' if s.osc_send_port else ''))
        else:
            self.osc_chip.set('Starting', 'busy')
