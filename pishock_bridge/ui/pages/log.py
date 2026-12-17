"""Activity log page (the same lines are written to bridge.log; never credentials)."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from ..theme import C, F, S
from .base import Page

FILTERS = (('all', 'All'), ('problems', 'Problems'), ('pishock', 'PiShock'), ('dglab', 'DG-LAB'),
           ('intiface', 'Intiface'), ('external', 'API · OSC · Scenes · Sessions'))
EXTERNAL = {'api', 'osc', 'scene', 'hub', 'session', 'play'}


class LogPage(Page):
    scroll = False

    def build(self):
        app = self.app
        self.filter = 'all'
        bar = ttk.Frame(self.body)
        bar.pack(fill='x', pady=(0, S(10)))
        self.filter_labels = {}
        for key, text in FILTERS:
            label = tk.Label(bar, text=text, font=F.small, padx=S(11), pady=S(4), cursor='hand2')
            label.pack(side='left', padx=(0, S(4)))
            label.bind('<Button-1>', lambda e, k=key: self.set_filter(k))
            self.filter_labels[key] = label
        for text, command in (('Open log folder', app.open_log_folder), ('Copy', self.copy),
                              ('Clear view', self.clear)):
            ttk.Button(bar, text=text, style='Small.TButton', command=command).pack(side='right', padx=(S(6), 0))
        box = tk.Frame(self.body, bg=C.surface, highlightthickness=1, highlightbackground=C.border)
        box.pack(fill='both', expand=True)
        scroll = ttk.Scrollbar(box, orient='vertical', style='Card.Vertical.TScrollbar')
        self.text = tk.Text(box, bg=C.surface, fg=C.text, font=F.mono, bd=0, highlightthickness=0,
                            wrap='word', padx=S(12), pady=S(10), yscrollcommand=scroll.set,
                            insertbackground=C.text, selectbackground=C.blend(C.accent, .35),
                            spacing1=S(1), spacing3=S(2))
        scroll.configure(command=self.text.yview)
        scroll.pack(side='right', fill='y')
        self.text.pack(side='left', fill='both', expand=True)
        indent = F.mono.measure('00:00:00  ') + F.mono.measure('PISHOCK   ')
        self.text.tag_configure('line', lmargin2=indent)
        self.text.tag_configure('time', foreground=C.faint)
        for source, colour in (('pishock', C.accent), ('dglab', C.violet), ('intiface', C.blue), ('app', C.faint),
                               ('api', C.warning), ('osc', C.warning), ('scene', C.success), ('hub', C.muted),
                               ('session', C.success), ('play', C.blue)):
            self.text.tag_configure(source, foreground=colour)
        self.text.tag_configure('warn', foreground=C.warning)
        self.text.tag_configure('error', foreground=C.danger)
        self.text.configure(state='disabled')
        self.cleared_marker = None
        app.on('log', self.append)
        self.set_filter('all')

    def _matches(self, entry) -> bool:
        stamp, message, source, level = entry
        if self.filter == 'all':
            return True
        if self.filter == 'problems':
            return level in ('warn', 'error')
        if self.filter == 'external':
            return source in EXTERNAL
        return source == self.filter

    def _insert(self, entry):
        stamp, message, source, level = entry
        self.text.insert('end', stamp + '  ', ('time', 'line'))
        self.text.insert('end', f'{source.upper():<9} ', (source, 'line'))
        self.text.insert('end', message + '\n', ('line',) + ((level,) if level in ('warn', 'error') else ()))

    def append(self, entry):
        if not self._matches(entry):
            return
        at_bottom = self.text.yview()[1] >= 0.999
        self.text.configure(state='normal')
        self._insert(entry)
        lines = int(self.text.index('end-1c').split('.')[0])
        if lines > 1500:
            self.text.delete('1.0', f'{lines - 1500}.0')
        self.text.configure(state='disabled')
        if at_bottom:
            self.text.see('end')

    def set_filter(self, key):
        self.filter = key
        for name, label in self.filter_labels.items():
            active = name == key
            label.configure(bg=C.surface3 if active else C.bg, fg=C.text if active else C.muted)
        self.text.configure(state='normal')
        self.text.delete('1.0', 'end')
        for entry in self._visible_entries():
            if self._matches(entry):
                self._insert(entry)
        self.text.configure(state='disabled')
        self.text.see('end')

    def _visible_entries(self):
        entries = list(self.app.log_entries)
        if self.cleared_marker is not None:
            for index in range(len(entries) - 1, -1, -1):
                if entries[index] is self.cleared_marker:
                    return entries[index + 1:]
        return entries

    def clear(self):
        self.cleared_marker = self.app.log_entries[-1] if self.app.log_entries else None
        self.set_filter(self.filter)

    def copy(self):
        self.app.copy_text(self.text.get('1.0', 'end-1c'), 'Log')
