"""Shared page plumbing."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from ...dglab_output import OPOSSUM, COYOTE3, COYOTE2
from ...dglab_patterns import ChannelProfile, BASIC_PATTERNS, official_for
from ..theme import C, F, S
from ..widgets import ScrollFrame

SESSION_TEXT = {'registered': ('In Intiface', 'ok'), 'connecting': ('Connecting', 'busy'),
                'offline': ('Offline', 'off')}
FAMILY = {COYOTE3: 'coyote', COYOTE2: 'coyote', OPOSSUM: 'opossum'}


def channel_options(kind: str, profile: ChannelProfile) -> list[tuple[str, str]]:
    """(pattern key, label) choices for a device, in library order."""
    items = [(w.key, w.name) for w in official_for(FAMILY.get(kind, 'coyote'))]
    items += [(name, name) for name in BASIC_PATTERNS] + [('Custom', 'Custom')]
    if profile.audio_data:
        items.append(('Audio Clip', 'Audio clip'))
    return items


class Page:
    scroll = True
    max_width = 1180

    def __init__(self, app, parent):
        self.app = app
        if self.scroll:
            self.frame = ScrollFrame(parent, padding=(22, 10, 22, 24), max_width=self.max_width)
            self.body = self.frame.inner
        else:
            self.frame = ttk.Frame(parent, padding=(S(22), S(10), S(22), S(18)))
            self.body = self.frame
        self.build()

    def build(self):  # pragma: no cover - overridden
        raise NotImplementedError

    def gap(self, parent=None, height: int = 14):
        ttk.Frame(parent or self.body, height=S(height)).pack(fill='x')


def responsive(container, items, breakpoint: int, pad: int = 6):
    """Place ``items`` side by side when ``container`` is wide, stacked otherwise."""
    state = {'wide': None}

    def layout(_event=None):
        width = container.winfo_width()
        if width <= 1:
            return
        wide = width >= S(breakpoint)
        if wide == state['wide']:
            return
        state['wide'] = wide
        for index, item in enumerate(items):
            item.grid_forget()
            if wide:
                item.grid(row=0, column=index, sticky='nsew',
                          padx=(0 if index == 0 else S(pad), 0), pady=0)
            else:
                item.grid(row=index, column=0, sticky='nsew', padx=0,
                          pady=(0 if index == 0 else S(pad * 2), 0))
        for index in range(len(items)):
            container.columnconfigure(index, weight=1 if (wide or index == 0) else 0, uniform='cols' if wide else '')

    for index, item in enumerate(items):  # initial (stacked) placement before first resize
        item.grid(row=index, column=0, sticky='nsew', pady=(0 if index == 0 else S(pad * 2), 0))
    container.columnconfigure(0, weight=1)
    container.bind('<Configure>', layout, add='+')
    return layout


def wrap_label(parent, text: str = '', style: str = 'Small.Card.TLabel', textvariable=None, **pack):
    """A label whose wrap length follows its width."""
    label = ttk.Label(parent, text=text, style=style, justify='left', textvariable=textvariable)
    label.bind('<Configure>', lambda e: label.configure(wraplength=max(S(120), e.width - S(4))))
    if pack:
        label.pack(**pack)
    return label


def link(parent, text: str, command, bg: str | None = None):
    widget = tk.Label(parent, text=text, bg=bg or C.surface, fg=C.accent, font=F.small, cursor='hand2')
    widget.bind('<Button-1>', lambda e: command())
    return widget
