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
        self._session_card()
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


    # ------------------------------------------------------------ sessions: the Master in Open WebUI
    def _session_card(self):
        import threading
        app = self.app
        saved = app.settings.session or {}
        card = Card(self.body, 'Session: the Master (Open WebUI)',
                    'The only access a session needs. The key is kept encrypted for your Windows account.')
        card.pack(fill='x')
        grid = ttk.Frame(card.body, style='Card.TFrame')
        grid.pack(fill='x')
        grid.columnconfigure(1, weight=1)
        self.owui_url = tk.StringVar(value=saved.get('openwebui_url', 'http://127.0.0.1:3000'))
        self.owui_model = tk.StringVar(value=saved.get('master_model_id', ''))
        self.owui_key = tk.StringVar(value='')
        ttk.Label(grid, text='Open WebUI address', style='Muted.Card.TLabel').grid(row=0, column=0, sticky='w',
                                                                                padx=(0, S(14)), pady=S(4))
        ttk.Entry(grid, textvariable=self.owui_url).grid(row=0, column=1, sticky='ew', pady=S(4))
        ttk.Label(grid, text='API key', style='Muted.Card.TLabel').grid(row=1, column=0, sticky='w',
                                                                     padx=(0, S(14)), pady=S(4))
        ttk.Entry(grid, textvariable=self.owui_key, show='•').grid(row=1, column=1, sticky='ew', pady=S(4))
        self.owui_key_state = ttk.Label(grid, text='', style='Faint.Card.TLabel')
        self.owui_key_state.grid(row=1, column=2, sticky='w', padx=(S(10), 0))
        ttk.Label(grid, text='Master model ID', style='Muted.Card.TLabel').grid(row=2, column=0, sticky='w',
                                                                             padx=(0, S(14)), pady=S(4))
        self.owui_models = ttk.Combobox(grid, textvariable=self.owui_model, values=[])
        self.owui_models.grid(row=2, column=1, sticky='ew', pady=S(4))
        bar = ttk.Frame(card.body, style='Card.TFrame')
        bar.pack(fill='x', pady=(S(10), 0))
        ttk.Button(bar, text='Save', command=self._session_save).pack(side='left')
        ttk.Button(bar, text='Test and list models', style='Ghost.TButton',
                   command=lambda: threading.Thread(target=self._session_test, daemon=True).start()
                   ).pack(side='left', padx=(S(8), 0))
        ttk.Button(bar, text='Forget the key', style='Ghost.TButton', command=self._session_forget
                   ).pack(side='left', padx=(S(8), 0))
        self.owui_status = tk.StringVar(value='')
        wrap_label(card.body, textvariable=self.owui_status, fill='x', pady=(S(8), 0))
        wrap_label(card.body, 'Open WebUI: Settings > Account > API keys. The model ID is the one Open WebUI '
                              'lists for your Master model. Each session gets its own chat in a "sessions" '
                              'folder, named with its start date.', style='Faint.Card.TLabel', fill='x',
                   pady=(S(6), 0))
        self._session_key_badge()
        self.gap()

    def _session_key_badge(self):
        self.owui_key_state.configure(text='saved' if self.app.session_key() else 'not saved')

    def _session_save(self):
        app = self.app
        url = self.owui_url.get().strip().rstrip('/')
        if url and not url.startswith(('http://', 'https://')):
            app.set_error('The Open WebUI address starts with http:// or https://')
            return
        if self.owui_key.get().strip():
            try:
                app.store_session_key(self.owui_key.get().strip())
            except Exception as exc:
                app.set_error(f'The key was not saved: {exc}')
                return
            self.owui_key.set('')
        app.apply_session_settings(openwebui_url=url, master_model_id=self.owui_model.get().strip())
        self._session_key_badge()
        self.owui_status.set('Saved.')

    def _session_forget(self):
        self.app.forget_session_key()
        self._session_key_badge()
        self.owui_status.set('Key removed.')

    def _session_test(self):
        """Runs on a worker thread: lists the models and checks the chosen one is there."""
        import json
        import urllib.error
        import urllib.request
        app = self.app
        url = self.owui_url.get().strip().rstrip('/')
        key = self.owui_key.get().strip() or app.session_key()
        model = self.owui_model.get().strip()

        def show(text, models=None):
            def apply():
                self.owui_status.set(text)
                if models is not None:
                    self.owui_models.configure(values=models)
            app.root.after(0, apply)
        if not url or not key:
            show('Enter the address and the API key first.')
            return
        try:
            request = urllib.request.Request(url + '/api/models', headers={'Authorization': f'Bearer {key}'})
            with urllib.request.urlopen(request, timeout=10) as response:
                data = json.loads(response.read())
        except urllib.error.HTTPError as exc:
            show(f'Open WebUI answered HTTP {exc.code}' + (' (check the API key)' if exc.code in (401, 403) else ''))
            return
        except Exception as exc:
            show(f'Open WebUI not reachable at {url}: {getattr(exc, "reason", exc)}')
            return
        items = data.get('data', data) if isinstance(data, dict) else data
        models = [m.get('id') if isinstance(m, dict) else str(m) for m in items or []]
        if model and model in models:
            show(f'OK: {len(models)} models; "{model}" is there.', models)
        elif model:
            show(f'Connected, but "{model}" is not among the models: {", ".join(models[:8])}', models)
        else:
            show(f'Connected. Pick the Master from the {len(models)} models in the list.', models)
