"""Civet on the Dashboard: live tile, guided calibration / prolonged test / idle leak test."""
from __future__ import annotations

import time
import tkinter as tk
from tkinter import ttk, messagebox

from .theme import C, F, S
from .widgets import Chip, LevelBar, Segmented, Stepper, Switch

SENS = [('low', 'Low'), ('medium', 'Medium'), ('high', 'High')]


class CivetTile:
    """One Civet's tile. ``refresh(info, live)`` is called on every live update."""

    def __init__(self, app, parent, address: str):
        self.app, self.address = app, address
        self.frame = tile = tk.Frame(parent, bg=C.surface2, padx=S(12), pady=S(10))
        tile.pack(fill='x')
        top = tk.Frame(tile, bg=C.surface2)
        top.pack(fill='x')
        self.value = tk.Label(top, text='— kPa', bg=C.surface2, fg=C.faint, font=F.title, width=9, anchor='w')
        self.value.pack(side='left')
        self.level = tk.Label(top, text='', bg=C.surface2, fg=C.muted, font=F.bold, width=11, anchor='w')
        self.level.pack(side='left')
        self.state = Chip(top, bg=C.surface2)
        self.state.pack(side='left', padx=(S(4), 0))
        self.battery = tk.Label(top, text='', bg=C.surface2, fg=C.muted, font=F.small)
        self.battery.pack(side='left', padx=(S(8), 0))
        ttk.Button(top, text='Zero', style='Small.TButton', command=lambda: app.sensor_zero(address)).pack(side='right')

        self.graph = tk.Canvas(tile, height=S(70), bg=C.graph_bg, highlightthickness=0)
        self.graph.pack(fill='x', pady=(S(8), 0))
        self.status = tk.Label(tile, text='', bg=C.surface2, fg=C.muted, font=F.small, justify='left', anchor='w')
        self.status.pack(fill='x', pady=(S(6), 0))
        self.warning = tk.Label(tile, text='', bg=C.surface2, fg=C.warning, font=F.small, justify='left', anchor='w')
        self.warning.pack(fill='x')
        for label in (self.status, self.warning):
            label.bind('<Configure>', lambda e, w=label: w.configure(wraplength=max(S(120), e.width - S(4))))

        options = app.settings.civet.get(address, {})
        settings = tk.Frame(tile, bg=C.surface2)
        settings.pack(fill='x', pady=(S(8), 0))
        tk.Label(settings, text='Sensitivity', bg=C.surface2, fg=C.faint, font=F.small).pack(side='left')
        Segmented(settings, SENS, options.get('sensitivity', 'medium'),
                  lambda v: app.set_sensor_option('civet', address, 'sensitivity', v),
                  bg=C.surface2).pack(side='left', padx=(S(8), S(16)))
        self.adaptive = tk.BooleanVar(value=bool(options.get('adaptive', True)))
        Switch(settings, self.adaptive, command=lambda: app.set_sensor_option(
            'civet', address, 'adaptive', self.adaptive.get())).pack(side='left')
        tk.Label(settings, text='Adapt to weakening clenches', bg=C.surface2, fg=C.faint,
                 font=F.small).pack(side='left', padx=(S(6), S(16)))
        self.fixed = tk.Frame(settings, bg=C.surface2)
        self.fixed.pack(side='left')
        tk.Label(self.fixed, text='Squeeze at', bg=C.surface2, fg=C.faint, font=F.small).pack(side='left')
        self.squeeze = tk.StringVar(value=f'{options.get("squeeze_kpa", 10):g}')
        Stepper(self.fixed, self.squeeze, 1, 200, 1, onchange=self._set_squeeze, unit='kPa', width=5,
                bg=C.surface2).pack(side='left', padx=(S(6), 0))

        actions = tk.Frame(tile, bg=C.surface2)
        actions.pack(fill='x', pady=(S(8), 0))
        ttk.Button(actions, text='Calibrate…', style='Small.TButton',
                   command=lambda: CivetRunDialog.open(app, address, 'calibrate')).pack(side='left')
        ttk.Button(actions, text='Prolonged test…', style='Small.TButton',
                   command=lambda: CivetRunDialog.open(app, address, 'test')).pack(side='left', padx=(S(6), 0))
        ttk.Button(actions, text='Idle leak test…', style='Small.TButton',
                   command=lambda: CivetRunDialog.open(app, address, 'leak')).pack(side='left', padx=(S(6), 0))

    def _set_squeeze(self, *_args):
        try:
            kpa = round(float(self.squeeze.get().replace(',', '.')), 1)
        except ValueError:
            return
        if 1 <= kpa <= 200:
            self.app.set_sensor_option('civet', self.address, 'squeeze_kpa', kpa)

    def refresh(self, info: dict, live: bool, battery):
        options = self.app.settings.civet.get(self.address, {})
        calibrated = bool(options.get('calibration'))
        fresh = live and info.get('kpa') is not None and time.monotonic() - info.get('reading_time', 0) <= 1.5
        self.battery.configure(text=f'Battery {battery}%' if live and battery is not None else '')
        self.value.configure(text=f'{info["kpa"]:.1f} kPa' if fresh else '— kPa', fg=C.text if fresh else C.faint)
        level = info.get('level') if fresh and calibrated else None
        self.level.configure(text=f'Level {level:.0f} %' if level is not None else '')
        squeezing = fresh and info.get('squeezing')
        self.state.set('Squeeze' if squeezing else ('Relaxed' if fresh else 'Offline'),
                       'warn' if squeezing else ('ok' if fresh else 'off'))
        if calibrated:
            cal = options['calibration']
            parts = [f'Calibrated {cal.get("when", "")[5:].replace("T", " ")}'.strip(),
                     f'clench {cal["amplitude"]:.1f} kPa']
            if info.get('strength') is not None:
                parts.append(f'strength now {info["strength"]} %')
            if info.get('drift_per_min') is not None:
                parts.append(f'drift {info["drift_per_min"]:+.2f} kPa/min')
            leak = (options.get('leak') or {}).get('rate_per_min')
            if leak is not None:
                parts.append(f'idle leak {leak:+.2f} kPa/min')
            self.status.configure(text=' · '.join(parts))
        else:
            self.status.configure(text='Not calibrated: uses the fixed “Squeeze at” level. Calibrate for '
                                       'detection that follows pressure loss and position changes.')
        self.warning.configure(text=(f'⚠ {info["recalibrate"]}. Calibrate again.' if info.get('recalibrate')
                                     else ''))
        if calibrated:
            self.fixed.pack_forget()
        elif not self.fixed.winfo_ismapped():
            self.fixed.pack(side='left')
        self._draw(info if fresh else {}, calibrated)

    def _draw(self, info: dict, calibrated: bool):
        graph = self.graph
        graph.delete('all')
        w = max(graph.winfo_width(), S(200))
        h = max(graph.winfo_height(), S(70))
        history = list(info.get('history', ()))
        baselines = [b for b in info.get('baseline_history', ()) if b is not None]
        on = (info.get('thresholds') or [None])[0]
        fixed = self.app.settings.civet.get(self.address, {}).get('squeeze_kpa', 10)
        values = history + baselines + ([baselines[-1] + on] if calibrated and baselines and on else [fixed])
        if not values:
            return
        low, high = min(0.0, min(values)), max(max(values) * 1.15, 1.0)

        def y(v):
            return h - (v - low) / (high - low) * (h - 4) - 2

        def line(series, **style):
            if len(series) >= 2:
                step = w / (len(series) - 1)
                points = []
                for i, v in enumerate(series):
                    points += [i * step, y(v)]
                graph.create_line(*points, **style)

        if calibrated and baselines and on:
            line(baselines, fill=C.muted, dash=(2, 3))
            line([b + on for b in baselines], fill=C.warning, dash=(3, 3))
        else:
            graph.create_line(0, y(fixed), w, y(fixed), fill=C.warning, dash=(3, 3))
        line(history, fill=C.accent, width=2)


class CivetRunDialog:
    """A small window that walks through one calibration / test and shows the result."""
    TITLES = {'calibrate': 'Calibrate the Civet', 'test': 'Prolonged test', 'leak': 'Idle leak test'}
    INTRO = {
        'calibrate': 'Wear the Civet as usual. You will relax for a few seconds, then clench and release three '
                     'times when asked. Takes about 30 seconds.',
        'test': 'Over the chosen time you are asked to clench now and then, at random moments. Clench only when '
                'asked and relax otherwise. Afterwards the recording is replayed with every sensitivity setting '
                'and the best one is recommended.',
        'leak': 'Inflate the Civet as usual and leave it lying still, not worn and not touched. The bridge records '
                'how fast it loses pressure by itself. Longer gives better numbers; you can stop early after 2 '
                'minutes.',
    }
    _open: dict = {}

    @classmethod
    def open(cls, app, address, kind):
        existing = cls._open.get(address)
        if existing is not None and existing.alive:
            existing.window.lift()
            return existing
        dialog = cls(app, address, kind)
        cls._open[address] = dialog
        return dialog

    def __init__(self, app, address, kind):
        self.app, self.address, self.kind = app, address, kind
        self.alive, self.running = True, False
        self.window = win = tk.Toplevel(app.root, bg=C.surface)
        win.title(self.TITLES[kind])
        win.protocol('WM_DELETE_WINDOW', self.close)
        body = tk.Frame(win, bg=C.surface, padx=S(20), pady=S(16))
        body.pack(fill='both', expand=True)
        self.prompt = tk.Label(body, text=self.TITLES[kind], bg=C.surface, fg=C.text, font=F.title,
                               justify='left', anchor='w', wraplength=S(460))
        self.prompt.pack(fill='x')
        self.detail = tk.Label(body, text=self.INTRO[kind], bg=C.surface, fg=C.muted, font=F.base,
                               justify='left', anchor='w', wraplength=S(460))
        self.detail.pack(fill='x', pady=(S(6), S(10)))
        self.progress = LevelBar(body, width=460, bg=C.surface)
        self.progress.pack(fill='x')
        self.live = tk.Label(body, text='', bg=C.surface, fg=C.faint, font=F.mono, anchor='w')
        self.live.pack(fill='x', pady=(S(6), 0))
        self.result = tk.Frame(body, bg=C.surface)
        self.result.pack(fill='x', pady=(S(8), 0))
        buttons = tk.Frame(body, bg=C.surface)
        buttons.pack(fill='x', pady=(S(12), 0))
        self.minutes = tk.StringVar(value='30' if kind == 'test' else ('60' if kind == 'leak' else ''))
        if kind != 'calibrate':
            tk.Label(buttons, text='Minutes', bg=C.surface, fg=C.muted, font=F.base).pack(side='left')
            self.minutes_box = Stepper(buttons, self.minutes, 5 if kind == 'test' else 2,
                                       180 if kind == 'test' else 1440, 5, width=5, bg=C.surface)
            self.minutes_box.pack(side='left', padx=(S(6), S(12)))
        self.start_button = ttk.Button(buttons, text='Start', style='Accent.TButton', command=self.start)
        self.start_button.pack(side='left')
        self.stop_button = ttk.Button(buttons, text='Close', command=self.close)
        self.stop_button.pack(side='right')
        app.on('civet-run', self.on_event)

    # ---------------------------------------------------------------- actions
    def start(self):
        try:
            minutes = float(self.minutes.get() or 0) if self.kind != 'calibrate' else 0
        except ValueError:
            self.detail.configure(text='Type a number of minutes.', fg=C.danger)
            return
        if not self.app.civet_start(self.address, self.kind, minutes):
            self.detail.configure(text=self.app.last_error or 'Could not start.', fg=C.danger)
            return
        self.running = True
        for child in self.result.winfo_children():
            child.destroy()
        self.start_button.configure(state='disabled')
        self.stop_button.configure(text='Stop early' if self.kind != 'calibrate' else 'Cancel')
        self.detail.configure(fg=C.muted)

    def close(self):
        if self.running:
            if self.kind == 'calibrate':
                self.app.civet_stop(self.address, cancel=True)
            else:
                stop = messagebox.askyesnocancel(
                    self.TITLES[self.kind], 'Stop now and keep what was recorded so far?\n\n'
                                            'Yes: stop and show the results.  No: discard.  Cancel: keep going.')
                if stop is None:
                    return
                self.app.civet_stop(self.address, cancel=not stop)
            return     # the result event updates the window
        self.alive = False
        self.app.off('civet-run', self.on_event)
        if CivetRunDialog._open.get(self.address) is self:
            CivetRunDialog._open.pop(self.address, None)
        try:
            self.window.destroy()
        except tk.TclError:
            pass

    # ---------------------------------------------------------------- events
    def on_event(self, topic, data):
        if not self.alive or topic != f'civet.{self.kind}' or \
                data.get('sensor', '').upper() != f'civet:{self.address}'.upper():
            return
        phase = data.get('phase')
        if phase in ('done', 'failed'):
            self.running = False
            self.start_button.configure(state='normal', text='Run again')
            self.stop_button.configure(text='Close')
            self.progress.set(100 if phase == 'done' else 0, C.success if phase == 'done' else C.danger)
            self._show_result(data)
            return
        if 'progress' in data:
            self.progress.set(round(data['progress'] * 100), C.accent)
        prompt = data.get('prompt', '')
        clench = phase is not None and str(phase).startswith('clench')
        self.prompt.configure(text=prompt, fg=C.warning if clench else C.text)
        if clench:
            try:
                self.app.root.bell()
            except tk.TclError:
                pass
        left = data.get('seconds_left')
        extra = []
        if data.get('steps'):
            extra.append(f'step {data["step"]} of {data["steps"]}')
        if data.get('prompts'):
            extra.append(f'prompt {data.get("prompt_number", 0)} of {data["prompts"]}')
        if left is not None:
            extra.append(f'{self._duration(left)} left in this step' if self.kind != 'leak'
                         else f'{self._duration(left)} left')
        if data.get('kpa') is not None:
            extra.append(f'{data["kpa"]:.2f} kPa')
        self.detail.configure(text=' · '.join(extra), fg=C.muted)

    @staticmethod
    def _duration(seconds: float) -> str:
        seconds = int(round(seconds))
        return f'{seconds // 60} min {seconds % 60:02d} s' if seconds >= 60 else f'{seconds} s'

    def _label(self, text, fg=None, font=None):
        label = tk.Label(self.result, text=text, bg=C.surface, fg=fg or C.text, font=font or F.base,
                         justify='left', anchor='w', wraplength=S(460))
        label.pack(fill='x', pady=S(1))
        return label

    def _show_result(self, data):
        for child in self.result.winfo_children():
            child.destroy()
        if data.get('phase') == 'failed':
            self.prompt.configure(text='Not finished', fg=C.danger)
            self.detail.configure(text=data.get('error', ''), fg=C.danger)
            return
        if self.kind == 'calibrate':
            cal = data['calibration']
            self.prompt.configure(text='Calibrated', fg=C.success)
            self.detail.configure(text='Clench detection now follows your own range.', fg=C.muted)
            self._label(f'Resting {cal["rest"]:.2f} kPa · clench +{cal["amplitude"]:.2f} kPa · '
                        f'noise {cal["noise"]:.2f} kPa')
            for warning in data.get('warnings', []):
                self._label(f'⚠ {warning}', fg=C.warning)
        elif self.kind == 'leak':
            leak = data['leak']
            self.prompt.configure(text='Leak measured', fg=C.success)
            pct = '' if leak['drop_pct'] is None else f' ({leak["drop_pct"]} %)'
            self.detail.configure(text=f'Over {leak["minutes"]} min: {leak["start_kpa"]} → {leak["end_kpa"]} kPa'
                                       f'{pct}.', fg=C.muted)
            self._label(f'Average {leak["rate_per_min"]:+.3f} kPa/min ({leak["per_hour"]:+.2f} kPa per hour)')
            self._label(f'At the start {leak["rate_start_per_min"]:+.3f}, at the end '
                        f'{leak["rate_end_per_min"]:+.3f} kPa/min'
                        + (f' — it slows to {leak["slowing"]:.0%}' if leak.get('slowing') is not None else ''))
            if leak.get('jumps'):
                self._label(f'⚠ {leak["jumps"]} sudden jumps: it was probably touched or moved.', fg=C.warning)
        else:
            self.prompt.configure(text='Test finished', fg=C.success)
            self.detail.configure(text=f'{data.get("minutes", "")} min recorded. Each row replays the same '
                                       'recording with other settings.', fg=C.muted)
            self._table(data.get('rows', []), data.get('recommended'))
        if data.get('recording'):
            self._label(f'Recording: {data["recording"]}', fg=C.faint, font=F.small)

    def _table(self, rows, best):
        table = tk.Frame(self.result, bg=C.surface)
        table.pack(fill='x', pady=(S(4), 0))
        heads = ('Sensitivity', 'Adapt', 'Caught', 'Extra/hour', 'Delay', 'Strength at end')
        for col, text in enumerate(heads):
            tk.Label(table, text=text, bg=C.surface, fg=C.faint, font=F.small).grid(row=0, column=col, sticky='w',
                                                                                    padx=(0, S(10)))
        for r, row in enumerate(rows, start=1):
            mark = best is not None and row['sensitivity'] == best['sensitivity'] and row['adaptive'] == best['adaptive']
            values = (row['sensitivity'].title(), 'on' if row['adaptive'] else 'off',
                      f'{row["detected"]}/{row["prompts"]}', row['extra_per_hour'],
                      '' if row['latency_s'] is None else f'{row["latency_s"]} s',
                      '' if row['end_strength'] is None else f'{row["end_strength"]} %')
            for col, value in enumerate(values):
                tk.Label(table, text=value, bg=C.surface, fg=C.success if mark else C.text,
                         font=F.bold if mark else F.base).grid(row=r, column=col, sticky='w', padx=(0, S(10)))
        if best is not None:
            ttk.Button(self.result, text=f'Use recommended: {best["sensitivity"]}, adapt '
                                         f'{"on" if best["adaptive"] else "off"}', style='Accent.TButton',
                       command=lambda: self._apply(best)).pack(anchor='w', pady=(S(8), 0))

    def _apply(self, best):
        self.app.civet_apply(self.address, best['sensitivity'], best['adaptive'])
        self._label('Applied.', fg=C.success)
