"""Session page: pick a template, check what the bridge found, start, watch, stop."""
from __future__ import annotations

import tkinter as tk
import webbrowser
from tkinter import ttk

from ...session import setup
from ...session.devicetest import PARTS as TEST_PARTS
from ..session_display import SessionDisplay, screen_choices
from ..theme import C, F, S
from ..widgets import Card, Segmented, Stepper, Switch, section_label
from .base import Page, wrap_label

LABELS = (("B1", "B1 — stop"), ("B2", "B2 — response"), ("B3", "B3 — pull"), ("B4", "B4 — pull"))
NONE = "—"


def result_label(r: dict) -> str:
    """One result for a line of text: a game's grade, a card's or an answer's pass/miss."""
    if r.get('game'):
        return f"{r['game']} {r.get('grade', '')}".strip()
    what = 'card' if r.get('what') == 'card' else 'answer'
    name = r.get('card') or r.get('question') or ''
    return f"{what} {name} {r.get('result', '')}".replace('  ', ' ').strip()


class SessionPage(Page):
    def build(self):
        app = self.app
        self.found = {"buttons": [], "civets": [], "outputs": []}

        # ------------------------------------------------------------ run
        run = Card(self.body, 'Session', 'Everything runs in the bridge. The Master is asked at decision points '
                                         'and never holds anything up.')
        run.pack(fill='x')
        top = ttk.Frame(run.body, style='Card.TFrame')
        top.pack(fill='x')
        # The Master hosts every game (the 30-minute template is gone): only the length is chosen here.
        ttk.Label(top, text='Length', style='Card.TLabel').pack(side='left')
        self.minutes = tk.StringVar(value=f"{float((app.settings.session or {}).get('session_minutes', 30)):g}")
        Stepper(top, self.minutes, 0, 1440, 5, unit='min', width=5,
                onchange=lambda *_a: self._save_minutes()).pack(side='left', padx=(S(10), 0))
        ttk.Label(top, text='(0 = no limit)', style='Faint.Card.TLabel').pack(side='left', padx=(S(4), 0))
        self.start_button = ttk.Button(top, text='Start', style='Accent.TButton', command=self.start)
        self.start_button.pack(side='left', padx=(S(16), 0))
        self.dry_button = ttk.Button(top, text='Dry run', command=self.dry_run)
        self.dry_button.pack(side='left', padx=(S(8), 0))
        self.dry_late = tk.BooleanVar(value=False)
        ttk.Checkbutton(top, text='some answers late', variable=self.dry_late).pack(side='left', padx=(S(6), 0))
        self.open_button = ttk.Button(top, text='Open now', command=lambda: self.hotkey('open'))
        self.open_button.pack(side='left', padx=(S(8), 0))
        self.end_button = ttk.Button(top, text='End', command=lambda: self.hotkey('end'))
        self.end_button.pack(side='left', padx=(S(8), 0))
        self.chat_button = ttk.Button(run.actions, text='Open the chat', style='Ghost.TButton',
                                      command=self.open_chat)
        self.chat_button.pack(side='left', padx=(0, S(8)))
        self.stop_button = ttk.Button(run.actions, text='STOP', style='Danger.TButton',
                                      command=lambda: self.hotkey('stop'))
        self.stop_button.pack(side='left')
        shown = ttk.Frame(run.body, style='Card.TFrame')
        shown.pack(fill='x', pady=(S(8), 0))
        ttk.Label(shown, text='Session display', style='Card.TLabel').pack(side='left')
        self._screens = screen_choices(app.root)
        current = (app.settings.session or {}).get('display', 'auto')
        self.display_choice = tk.StringVar(value=next((l for v, l in self._screens if v == current),
                                                      self._screens[0][1]))
        screens = ttk.Combobox(shown, textvariable=self.display_choice, values=[l for _v, l in self._screens],
                               state='readonly', width=40)
        screens.pack(side='left', padx=(S(10), 0))
        screens.bind('<<ComboboxSelected>>', lambda e: self._save(display=self._display_value()))
        ttk.Button(shown, text='Show display', command=self.show_display).pack(side='left', padx=(S(8), 0))
        self.display: SessionDisplay | None = None
        self._last_state = 'NONE'
        app.on('audio', self._on_audio_for_display)
        self.state_text = tk.StringVar(value='No session.')
        tk.Label(run.body, textvariable=self.state_text, bg=C.surface, fg=C.text, font=F.h2,
                 anchor='w').pack(fill='x', pady=(S(12), S(2)))
        self.detail_text = tk.StringVar(value='')
        wrap_label(run.body, textvariable=self.detail_text, fill='x')
        # Graphics memory: voice and a local AI model share the card; when it is full the PC stalls.
        from ...gpu import VramMonitor
        self.vram = VramMonitor()
        self.vram.start()
        self.vram_text = tk.StringVar(value='')
        self.vram_label = ttk.Label(run.body, textvariable=self.vram_text, style='Faint.Card.TLabel')
        self.vram_label.pack(fill='x')
        self._show_vram()
        self.result_text = tk.StringVar(value='')
        wrap_label(run.body, textvariable=self.result_text, style='Faint.Card.TLabel', fill='x', pady=(S(4), 0))
        self.screen = tk.Text(run.body, height=9, bg=C.surface2, fg=C.text, font=F.mono, relief='flat',
                              wrap='word', highlightthickness=0)
        self.screen.pack(fill='x', pady=(S(10), 0))
        self.screen.configure(state='disabled')
        self._screen_shown = None
        say = ttk.Frame(run.body, style='Card.TFrame')
        say.pack(fill='x', pady=(S(6), 0))
        self.typed = tk.StringVar(value='')
        entry = ttk.Entry(say, textvariable=self.typed)
        entry.pack(side='left', fill='x', expand=True)
        entry.bind('<Return>', lambda e: self.send_typed())
        ttk.Button(say, text='Send as the participant', command=self.send_typed).pack(side='left', padx=(S(8), 0))
        wrap_label(run.body, 'Dry run: everything is real except the Master, whose answers come from a script '
                             'after 3 s of pretend thinking (no Open WebUI needed); with "some answers late", every 4th answer '
                             'comes after the 10 s deadline, to show the default and the "too late" note. '
                             'Type here what the participant '
                             'would type in the chat, e.g. a sentence with "continue" to resume.',
                   style='Faint.Card.TLabel', fill='x', pady=(S(6), 0))
        self.gap()

        # ------------------------------------------------------------ device test
        test = Card(self.body, 'Device test (about 6 minutes)',
                    'No play and nothing worn. The voice says what to do. Outputs are live but weak.')
        test.pack(fill='x')
        self.test_stop = ttk.Button(test.actions, text='Stop', style='Danger.TButton', command=self.stop_test)
        self.test_stop.pack(side='right')
        self.test_start = ttk.Button(test.actions, text='Start the test', style='Accent.TButton',
                                     command=lambda: self.start_test(None))
        self.test_start.pack(side='right', padx=(0, S(8)))
        self.test_say = tk.StringVar(value='')
        wrap_label(test.body, textvariable=self.test_say, style='Card.TLabel', fill='x')
        self.test_rows = {}
        grid = ttk.Frame(test.body, style='Card.TFrame')
        grid.pack(fill='x', pady=(S(6), 0))
        grid.columnconfigure(2, weight=1)
        for row, (part, title) in enumerate(TEST_PARTS):
            mark = tk.Label(grid, text='·', bg=C.surface, fg=C.muted, font=F.bold, width=8, anchor='w')
            mark.grid(row=row, column=0, sticky='nw', pady=S(3))
            ttk.Label(grid, text=title, style='Card.TLabel', width=30).grid(row=row, column=1, sticky='nw', pady=S(3))
            detail = tk.StringVar(value='')
            wrap_label(grid, textvariable=detail, style='Small.Card.TLabel').grid(row=row, column=2, sticky='ew',
                                                                                 pady=S(3))
            again = ttk.Button(grid, text='Only this', style='Ghost.TButton', command=lambda p=part: self.start_test([p]))
            again.grid(row=row, column=3, sticky='ne', padx=(S(8), 0))
            self.test_rows[part] = (mark, detail, again)
        wrap_label(test.body, 'B1 in the left hand, B2 in the right. Hold B1 for half a second to stop. '
                              'Keep the PiShock and the e-stim pads off your body.',
                   style='Faint.Card.TLabel', fill='x', pady=(S(6), 0))
        self.gap()

        # ------------------------------------------------------------ outputs
        outs = Card(self.body, 'Outputs', 'Every output the session may drive, with the name the Master uses and '
                                          'its ceiling. The session never goes above a ceiling.')
        outs.pack(fill='x')
        self.output_rows = ttk.Frame(outs.body, style='Card.TFrame')
        self.output_rows.pack(fill='x')
        self.gap()

        # ------------------------------------------------------------ rules
        rules = Card(self.body, 'Rules', 'The safety rules themselves are fixed; these are the numbers around them.')
        rules.pack(fill='x')
        saved = app.settings.session or {}
        grid = ttk.Frame(rules.body, style='Card.TFrame')
        grid.pack(fill='x')
        self.rule_vars = {}
        for row, (key, label, low, high, step, unit, default) in enumerate((
                ('pulse_intensity', 'Default zap strength', 0, 100, 5, '%', 10),
                ('pulse_seconds', 'Default zap length', 0.1, 15, 0.1, 's', 0.3),
                ('debt_threshold', 'Punishment available at debt', 1, 1000, 1, '', 5),
                ('points_threshold', 'Praise round at points', 1, 1000, 1, '', 10),
                ('truth_window_s', "Your time to answer a question", 10, 120, 5, 's', 15),
                ('update_every_s', 'Update the Master every', 0, 300, 5, 's', 10),
                ('master_max_tokens', 'Longest Master answer', 128, 16384, 128, 'tokens', 1500))):
            ttk.Label(grid, text=label, style='Card.TLabel', width=32).grid(row=row, column=0, sticky='w', pady=S(3))
            var = tk.StringVar(value=str(saved.get(key, default)))
            self.rule_vars[key] = var
            Stepper(grid, var, low, high, step, unit=unit, width=5,
                    onchange=lambda *_a, k=key: self._save_rule(k)).grid(row=row, column=1, sticky='w')
        row = ttk.Frame(rules.body, style='Card.TFrame')
        row.pack(fill='x', pady=(S(8), 0))
        ttk.Label(row, text='Debt and points', style='Card.TLabel', width=32).pack(side='left')
        self.ledger_text = tk.StringVar(value='')
        ttk.Label(row, textvariable=self.ledger_text, style='Card.TLabel').pack(side='left')
        ttk.Button(row, text='Reset debt and points', style='Ghost.TButton',
                   command=self.reset_ledger).pack(side='left', padx=(S(10), 0))
        self._show_ledger()
        row = ttk.Frame(rules.body, style='Card.TFrame')
        row.pack(fill='x', pady=(S(8), 0))
        ttk.Label(row, text='Your pattern files', style='Card.TLabel', width=32).pack(side='left')
        from ...session.library import wav_folder_path
        self.wav_folder = tk.StringVar(value=str(saved.get('wav_folder') or wav_folder_path('')))
        folder_entry = ttk.Entry(row, textvariable=self.wav_folder, width=40)
        folder_entry.pack(side='left')
        folder_entry.bind('<FocusOut>', lambda e: self._save_folder())
        folder_entry.bind('<Return>', lambda e: self._save_folder())
        ttk.Button(row, text='Open folder', style='Ghost.TButton',
                   command=self.open_folder).pack(side='left', padx=(S(8), 0))
        wrap_label(rules.body, 'Audio files (WAV, MP3, FLAC, OGG) in this folder become e-stim patterns the Master '
                               'can pick, by file name, next to the standard library.',
                   style='Faint.Card.TLabel', fill='x', pady=(S(4), 0))
        row = ttk.Frame(rules.body, style='Card.TFrame')
        row.pack(fill='x', pady=(S(8), 0))
        ttk.Label(row, text='Bluetooth adapter holds', style='Card.TLabel', width=32).pack(side='left')
        self.bt_limit = tk.StringVar(value=str(setup.bluetooth_limit(saved)))
        Stepper(row, self.bt_limit, 1, 12, 1, unit='devices', width=4,
                onchange=lambda *_a: self._save_bluetooth_limit()).pack(side='left')
        wrap_label(rules.body, 'How many Bluetooth devices connect at once; the checklist warns above it. Set it '
                               'to what the adapter test (cap) held. PiShock uses Wi-Fi and doesn\'t count.',
                   style='Faint.Card.TLabel', fill='x', pady=(S(4), 0))
        row = ttk.Frame(rules.body, style='Card.TFrame')
        row.pack(fill='x', pady=(S(8), 0))
        ttk.Label(row, text='Spoken safeword', style='Card.TLabel', width=32).pack(side='left')
        self.safeword = tk.StringVar(value=' '.join(saved.get('spoken_stop_words', ['red'])))
        entry = ttk.Entry(row, textvariable=self.safeword, width=14)
        entry.pack(side='left')
        entry.bind('<FocusOut>', lambda e: self._save_safeword())
        entry.bind('<Return>', lambda e: self._save_safeword())
        row = ttk.Frame(rules.body, style='Card.TFrame')
        row.pack(fill='x', pady=(S(6), 0))
        ttk.Label(row, text='What is said goes to the Master', style='Card.TLabel', width=32).pack(side='left')
        self.heard = tk.BooleanVar(value=saved.get('heard_to_master', True))
        Switch(row, self.heard, command=lambda: self._save(heard_to_master=self.heard.get())).pack(side='left')
        wrap_label(rules.body, 'Always on, whatever is set here: B1 stops everything at once (B1 twice: a pause '
                               'instead); the spoken safeword or a stop word typed in the chat stop; losing B1 or '
                               'B2 pauses. After a stop, your typed sentence with "continue" leads into a pause; '
                               'from a pause, hold B2 2 s (or say "continue" and press B2). The game that was '
                               'broken off starts again. There are no check-ins: the Master asks yes/no questions '
                               'instead. Changes here apply at once, during a session too.',
                   style='Faint.Card.TLabel', fill='x', pady=(S(10), 0))

        self.gap()

        # ------------------------------------------------------------ checklist
        check = Card(self.body, 'Checklist', 'Filled in from what the bridge knows: paired PawPrints, remembered '
                                             'DG-LAB devices, PiShock shockers. B1, B2 and the Master are needed.')
        check.pack(fill='x')
        ttk.Button(check.actions, text='Refresh', style='Ghost.TButton', command=self.rescan).pack()
        self.check_rows = ttk.Frame(check.body, style='Card.TFrame')
        self.check_rows.pack(fill='x')
        self.gap()


        # ------------------------------------------------------------ buttons
        buttons = Card(self.body, 'Buttons', 'Which PawPrint does what: four buttons, B3 and B4 being the pull '
                                             'ones with the D-rings. The first guess comes from the button '
                                             'tests, or from each PawPrint\'s colour number on the Dashboard.')
        buttons.pack(fill='x')
        grid = ttk.Frame(buttons.body, style='Card.TFrame')
        grid.pack(fill='x')
        self.button_vars: dict[str, tk.StringVar] = {}
        self.button_combos: dict[str, ttk.Combobox] = {}
        for row, (label, text) in enumerate(LABELS + (("civet", "Civet — edge"),)):
            ttk.Label(grid, text=text, style='Card.TLabel', width=16).grid(row=row, column=0, sticky='w', pady=S(3))
            var = tk.StringVar(value=NONE)
            combo = ttk.Combobox(grid, textvariable=var, state='readonly', width=34)
            combo.grid(row=row, column=1, sticky='w', pady=S(3))
            combo.bind('<<ComboboxSelected>>', lambda e, k=label: self._pick_button(k))
            self.button_vars[label], self.button_combos[label] = var, combo
        self.gap()

        app.on('session', self.on_session)
        self.rescan()

    # ------------------------------------------------------------ helpers
    def _save_minutes(self):
        try:
            value = float(self.minutes.get())
        except ValueError:
            return
        if 0 <= value <= 1440:
            self._save(session_minutes=int(value) if value.is_integer() else value, template='hosted')

    def _save(self, **changes) -> bool:
        return self.app.apply_session_settings(**changes)

    def _save_rule(self, key):
        try:
            value = float(self.rule_vars[key].get())
        except ValueError:
            return
        self._save(**{key: int(value) if value.is_integer() and key != 'pulse_seconds' else value})

    def _save_folder(self):
        from ...session.library import wav_folder_path
        text = self.wav_folder.get().strip()
        default = str(wav_folder_path(''))
        self._save(wav_folder='' if text in ('', default) else text)

    def open_folder(self):
        import os
        import subprocess
        import sys
        from ...session.library import wav_folder_path
        folder = wav_folder_path(self.wav_folder.get().strip())
        try:
            if sys.platform == 'win32':
                os.startfile(str(folder))          # noqa: S606 - opens Explorer on the user's own folder
            else:
                subprocess.Popen(['xdg-open', str(folder)])
        except Exception as exc:
            self.app.set_error(f'Could not open {folder}: {exc}')

    def _show_ledger(self):
        try:
            ledger = self.app.hub.session_ledger()
            saved = self.app.settings.session or {}
            self.ledger_text.set(f"debt {ledger['debt']} of {saved.get('debt_threshold', 5)} · points "
                                 f"{ledger['points']} of {saved.get('points_threshold', 10)}")
        except Exception:
            self.ledger_text.set('')

    def reset_ledger(self):
        self.app.hub.session_ledger_reset()
        self._show_ledger()

    def _save_bluetooth_limit(self):
        try:
            value = int(float(self.bt_limit.get()))
        except ValueError:
            return
        if 1 <= value <= 12 and self._save(bluetooth_limit=value):
            self._fill_checklist()

    def _save_safeword(self):
        words = [w.lower() for w in self.safeword.get().split() if w]
        if words:
            self._save(spoken_stop_words=words)

    def on_show(self):
        self.rescan()

    # ------------------------------------------------------------ devices
    def rescan(self):
        self.found = setup.discover(self.app.hub)
        filled = setup.auto_fill(self.app.settings.session, self.found)
        if filled != (self.app.settings.session or {}):
            self.app.settings.session = filled
            self.app.persist(push=False)
        self._fill_buttons()
        self._fill_outputs()
        self._fill_checklist()
        self.refresh_state()
        self.show_test(self.app.hub.device_test_status())

    def _choices(self, label):
        """Device names first: the address only (its last 5 characters) when two devices share a name."""
        items = self.found['civets'] if label == 'civet' else self.found['buttons']
        self._choice_ids = getattr(self, '_choice_ids', {})
        counts: dict[str, int] = {}
        for b in items:
            counts[b['name']] = counts.get(b['name'], 0) + 1
        out = [NONE]
        for b in items:
            parts = [b['name']]
            if counts[b['name']] > 1:
                parts.append('…' + b['id'].rsplit(':', 2)[-2][-2:] + ':' + b['id'].rsplit(':', 1)[-1]
                             if b['id'].count(':') > 2 else b['id'])
            if b.get('color') is not None:
                parts.append(f"colour {b['color']}")
            parts.append('connected' if b.get('connected') else 'not connected')
            choice = ' · '.join(parts)
            self._choice_ids[(label, choice)] = b['id']
            out.append(choice)
        return out

    def _id_from_choice(self, label, choice):
        return getattr(self, '_choice_ids', {}).get((label, choice), '')

    def _fill_buttons(self):
        session = self.app.settings.session or {}
        for label, _text in LABELS + (('civet', ''),):
            current = (session.get('civet') if label == 'civet'
                       else (session.get('buttons') or {}).get(label, ''))
            choices = self._choices(label)
            self.button_combos[label].configure(values=choices)
            items = self.found['civets'] if label == 'civet' else self.found['buttons']
            match = next((c for c, b in zip(choices[1:], items) if current and b['id'].lower() == current.lower()), NONE)
            self.button_vars[label].set(match)

    def _pick_button(self, label):
        sensor = self._id_from_choice(label, self.button_vars[label].get())
        session = dict(self.app.settings.session or {})
        if label == 'civet':
            self._save(civet=sensor)
        else:
            buttons = {k: v for k, v in dict(session.get('buttons') or {}).items() if v and v != sensor}
            if sensor:
                buttons[label] = sensor
            else:
                buttons.pop(label, None)
            self._save(buttons=buttons)
        self._fill_buttons()
        self._fill_checklist()

    def _fill_outputs(self):
        for child in self.output_rows.winfo_children():
            child.destroy()
        outputs = (self.app.settings.session or {}).get('outputs', [])
        live = {o['id']: o for o in self.found['outputs']}
        if not outputs:
            wrap_label(self.output_rows, 'No outputs known yet: connect the Powerbox, Opossum or PiShock first.',
                       style='Faint.Card.TLabel', fill='x')
            return
        header = ttk.Frame(self.output_rows, style='Card.TFrame')
        header.pack(fill='x')
        for text, width in (('Use', 5), ('Name', 12), ('Device', 26), ('Role', 16), ('Max', 14),
                            ('Zap length / gap', 30)):
            ttk.Label(header, text=text, style='Muted.Card.TLabel', width=width).pack(side='left')
        self.output_vars = []
        for index, output in enumerate(outputs):
            info = live.get(output['id'], {})
            row = ttk.Frame(self.output_rows, style='Card.TFrame')
            row.pack(fill='x', pady=S(2))
            use = tk.BooleanVar(value=bool(output.get('use')) and not output.get('missing'))
            ttk.Checkbutton(row, variable=use, command=lambda i=index, v=use: self._set_output(i, use=v.get()),
                            width=3).pack(side='left')
            name = tk.StringVar(value=output['name'])
            entry = ttk.Entry(row, textvariable=name, width=12)
            entry.pack(side='left', padx=(0, S(6)))
            entry.bind('<FocusOut>', lambda e, i=index, v=name: self._set_output(i, name=v.get().strip().lower()))
            device = (f"{info.get('device', '?')} {info.get('channel', '')}" if info
                      else 'not around right now')
            dot = '●' if info.get('connected') else '○'
            tk.Label(row, text=f'{dot} {device}', bg=C.surface, fg=C.text if info.get('connected') else C.faint,
                     font=F.base, width=26, anchor='w').pack(side='left')
            Segmented(row, (('level', 'Level'), ('pulse', 'Pulse')), output.get('role', 'level'),
                      lambda v, i=index: self._set_output(i, role=v, rebuild=True),
                      bg=C.surface).pack(side='left', padx=(0, S(8)))
            ceiling = tk.StringVar(value=str(output.get('ceiling', 0)))
            Stepper(row, ceiling, 0, 100, 5, unit='%', width=4,
                    onchange=lambda *_a, i=index, v=ceiling: self._set_output(i, ceiling=v.get())).pack(side='left')
            if output.get('role') == 'pulse':
                # Diara's limits for zaps: anything inside is the Master's to choose
                length = tk.StringVar(value=f"{float(output.get('max_seconds', 1.0)):g}")
                Stepper(row, length, 0.1, 15, 0.5, unit='s', width=4,
                        onchange=lambda *_a, i=index, v=length: self._set_output(i, max_seconds=v.get())
                        ).pack(side='left', padx=(S(10), 0))
                gap = tk.StringVar(value=f"{float(output.get('gap_s', (self.app.settings.session or {}).get('pulse_min_interval_s', 10))):g}")
                Stepper(row, gap, 0, 600, 1, unit='s gap', width=4,
                        onchange=lambda *_a, i=index, v=gap: self._set_output(i, gap_s=v.get())
                        ).pack(side='left', padx=(S(6), 0))
            self.output_vars.append((use, name, ceiling))

    def _set_output(self, index, rebuild=False, **changes):
        outputs = [dict(o) for o in (self.app.settings.session or {}).get('outputs', [])]
        if not 0 <= index < len(outputs):
            return
        try:
            if 'ceiling' in changes:
                changes['ceiling'] = max(0, min(100, int(float(changes['ceiling']))))
            if 'max_seconds' in changes:
                changes['max_seconds'] = max(0.1, min(15.0, float(changes['max_seconds'])))
            if 'gap_s' in changes:
                changes['gap_s'] = max(0.0, min(600.0, float(changes['gap_s'])))
        except ValueError:
            return
        outputs[index].update(changes)
        if self._save(outputs=outputs):
            self._fill_checklist()
            if rebuild:
                self._fill_outputs()

    def _fill_checklist(self):
        for child in self.check_rows.winfo_children():
            child.destroy()
        session = self.app.settings.session or {}
        rows = setup.checklist(session, self.found, self.app.hub.play_status(), self.app.session_model_ready())
        for item, ok, detail in rows:
            line = tk.Frame(self.check_rows, bg=C.surface)
            line.pack(fill='x', pady=S(1))
            tk.Label(line, text='✓' if ok else '✗', bg=C.surface, fg=C.success if ok else C.danger, font=F.base,
                     width=2).pack(side='left')
            tk.Label(line, text=item, bg=C.surface, fg=C.text, font=F.base, width=22, anchor='w').pack(side='left')
            tk.Label(line, text=detail, bg=C.surface, fg=C.muted, font=F.base, anchor='w').pack(side='left')
        self.ready = all(ok for item, ok, _d in rows
                         if item.startswith(('B1', 'B2', 'Master')))
        self.not_ready = [f'{item}: {detail}' for item, ok, detail in rows
                          if not ok and item.startswith(('B1', 'B2', 'Master'))]

    # ------------------------------------------------------------ running
    def start(self):
        # A real test: Start "did nothing". Every way it can't start now says why, in the banner and the log.
        self.rescan()
        if not self.ready:
            why = '; '.join(getattr(self, 'not_ready', [])) or 'see the checklist'
            self._start_failed(f'Not ready to start: {why}. (A dry run needs only B1 and B2.)')
            return
        try:
            self.app.hub.start_session()
        except Exception as exc:
            self._start_failed(f'Start failed: {type(exc).__name__}: {exc}')
            return
        self.app.clear_error()
        self.app.log('Session started', source='session')
        self.refresh_state()

    def _start_failed(self, message: str):
        self.app.set_error(message)
        self.app.log(message, source='session', level='warn')
        self.state_text.set(message)

    def dry_run(self):
        self.rescan()
        buttons_ok = all(ok for item, ok, _d in setup.checklist(
            self.app.settings.session or {}, self.found, self.app.hub.play_status(), True)
            if item.startswith(('B1', 'B2')))
        if not buttons_ok:
            self.app.set_error('Not ready: B1 and B2 must be assigned and connected (see the checklist).')
            return
        try:
            self.app.hub.start_dry_run(late_every=4 if self.dry_late.get() else 0)
        except Exception as exc:
            self._start_failed(f'Dry run failed: {type(exc).__name__}: {exc}')
            return
        self.app.clear_error()
        self.refresh_state()

    def send_typed(self):
        text = self.typed.get().strip()
        if not text:
            return
        try:
            self.app.hub.session_typed(text)
        except ConnectionError:
            self.app.set_error('No session is running.')
            return
        self.typed.set('')

    def hotkey(self, name):
        try:
            self.app.hub.session_hotkey(name)
        except ConnectionError:
            pass
        self.refresh_state()

    def open_chat(self):
        session = self.app.hub.session
        if session is not None and session.chat_url:
            webbrowser.open(session.chat_url)

    # ------------------------------------------------------------ device test
    def start_test(self, parts):
        try:
            self.app.hub.start_device_test(parts)
        except Exception as exc:
            self.app.set_error(f'The test could not start: {exc}')
            return
        self.app.clear_error()
        self.show_test(self.app.hub.device_test_status())

    def stop_test(self):
        self.app.hub.stop_device_test()

    def show_test(self, snap):
        running = bool(snap.get('running'))
        self.test_start.configure(state='disabled' if running else 'normal')
        self.test_stop.configure(state='normal' if running else 'disabled')
        self.test_say.set(snap.get('say') or (snap.get('error') or '').capitalize())
        looks = {'pass': ('PASS', C.success), 'fail': ('NOT YET', C.danger), 'skipped': ('skipped', C.muted)}
        for part, (mark, detail, again) in self.test_rows.items():
            result = snap.get('results', {}).get(part)
            again.configure(state='disabled' if running else 'normal')
            if running and snap.get('part') == part:
                mark.configure(text='now', fg=C.accent)
                detail.set('')
            elif result:
                text, colour = looks.get(result.get('state'), ('', C.muted))
                mark.configure(text=text, fg=colour)
                detail.set(' '.join(x for x in (result.get('detail', '') + '.', result.get('means', '')) if x))
            else:
                mark.configure(text='·', fg=C.muted)
                detail.set('')

    def on_session(self, topic, data):
        if topic == 'session.test':
            self.show_test(data)
            return
        if topic == 'session.state':
            try:
                self.show(data)
            finally:
                self._feed_display(data)       # the display never waits on this page (a bug here froze it)

    # ------------------------------------------------------------ Session Display (read-only)
    def _display_value(self) -> str:
        label = self.display_choice.get()
        return next((v for v, l in self._screens if l == label), 'auto')

    def show_display(self):
        if self.display is not None and not self.display.closed:
            # Already open: bring it to the front instead of building a second window (clicking twice froze it).
            try:
                self.display.win.deiconify()
                self.display.win.lift()
                self.display.show(self.app.hub.session_status())
                return
            except tk.TclError:
                self.display.close()
        placement = self._display_value()
        self.display = SessionDisplay(self.app.root, 'window' if placement == 'off' else placement)
        self.display.show(self.app.hub.session_status())

    def _feed_display(self, snap):
        state = snap.get('state', 'NONE')
        started = self._last_state in ('NONE', 'ENDED') and state not in ('NONE', 'ENDED')
        self._last_state = state
        if started and self._display_value() != 'off' and (self.display is None or self.display.closed):
            self.show_display()
        if self.display is not None and not self.display.closed:
            self.display.show(snap)
            if state == 'ENDED':
                display = self.display
                self.app.root.after(8000, lambda: display.close() if self._last_state in ('ENDED', 'NONE') else None)

    def _on_audio_for_display(self, topic, data):
        if topic == 'hear.level' and self.display is not None and not self.display.closed:
            self.display.mic(float(data.get('db', -90)), bool(data.get('muted')))

    def _show_vram(self):
        try:
            self.vram_text.set(self.vram.text())
            self.app.root.after(5000, self._show_vram)
        except (tk.TclError, RuntimeError):
            self.vram.stop()

    def refresh_state(self):
        self.show(self.app.hub.session_status())

    def show(self, snap):
        state = snap.get('state', 'NONE')
        running = state not in ('NONE', 'ENDED')
        self.start_button.configure(state='disabled' if running else 'normal')
        self.dry_button.configure(state='disabled' if running else 'normal')
        self._show_screen(snap.get('screen') or [])
        self.open_button.configure(state='normal' if state == 'SETUP' else 'disabled')
        self.end_button.configure(state='normal' if running else 'disabled')
        self.stop_button.configure(state='normal' if running else 'disabled')
        self.chat_button.configure(state='normal' if snap.get('chat_url') else 'disabled')
        if state == 'NONE':
            self.state_text.set('No session.')
            self.detail_text.set('Check the outputs and the checklist below, then Start.')
            self.result_text.set('')
            return
        clock = snap.get('session_s') or 0
        minutes = snap.get('minutes') or 0
        names = {'SETUP': 'Waiting to open', 'RUNNING': 'Running', 'PAUSED': 'Paused', 'STOPPED': 'STOPPED',
                 'ENDED': 'Ended'}
        headline = (f"{names.get(state, state)} · {clock // 60:02d}:{clock % 60:02d} "
                    + (f"of {minutes:g} min" if minutes else "(no time limit)"))
        if snap.get('dry_run'):
            headline = 'DRY RUN · ' + headline
        if snap.get('phase_id'):
            headline += f" · {snap['phase_id']}"
        self.state_text.set(headline)
        parts = []
        if snap.get('stop_reason'):
            parts.append(f"Stopped: {snap['stop_reason']}")
        if snap.get('game'):
            left = snap.get('game_left_s')
            parts.append(f"Game {snap['game']} (" + (f'{left} s left)' if left is not None else 'count-in)'))
        levels = ', '.join(f'{k} {v} %' for k, v in (snap.get('levels') or {}).items())
        if levels:
            parts.append(f'Levels: {levels}')
        if snap.get('question_open'):
            parts.append('Question open: answer aloud, or type below')
        if snap.get('checkin_open'):
            parts.append('Check-in open: press B2')
        elif snap.get('next_checkin_s') is not None:
            parts.append(f"Next check-in in {snap['next_checkin_s']} s")
        master = 'Master: asked, answering…' if snap.get('waiting_for_master') else 'Master: idle'
        if snap.get('latency_s'):
            master += f" (last reply {snap['latency_s']} s)"
        if snap.get('misses'):
            master += f", {snap['misses']} unanswered"
        parts.append(master)
        voice = snap.get('voice')
        if voice and voice.get('result') in ('failed', 'cut off'):
            parts.append(f"Voice: \"{voice['text'][:40]}\" not heard ({voice['result']}"
                         + (f": {voice['why']}" if voice.get('why') else '') + ')')
        elif voice:
            parts.append(f"Voice: last line {voice['result']}")
        if snap.get('error'):
            parts.append(snap['error'])
        self.detail_text.set(' · '.join(parts))
        ledger = snap.get('ledger')
        if ledger:
            self.ledger_text.set(f"debt {ledger['debt']} of {ledger['debt_threshold']} · points "
                                 f"{ledger['points']} of {ledger['points_threshold']}"
                                 + (f" · {snap['round']} round" if snap.get('round') else ''))
        results = snap.get('results') or []
        self.result_text.set('Last results: ' + ', '.join(result_label(r) for r in results) if results else '')

    def _show_screen(self, lines):
        key = tuple((line['who'], line['text']) for line in lines)
        if key == self._screen_shown:
            return
        self._screen_shown = key
        self.screen.configure(state='normal')
        self.screen.delete('1.0', 'end')
        for line in lines:
            self.screen.insert('end', f"{line['who']}: {line['text']}\n")
        self.screen.see('end')
        self.screen.configure(state='disabled')
