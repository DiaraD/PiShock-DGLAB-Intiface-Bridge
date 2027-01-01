"""The story on its own screen: what to do now, large enough to read lying down. Read-only."""
from __future__ import annotations

import tkinter as tk
import tkinter.font as tkfont

from .session_display import ALERT, BG, MUTED, OK, PANEL, TEXT, TONE_COLOURS, list_screens
from .theme import F

SIZES = {'huge': 46, 'line': 28, 'mid': 20, 'small': 15}


class StoryDisplay:
    def __init__(self, root: tk.Misc, placement: str = 'auto'):
        self.closed = False
        self.win = tk.Toplevel(root, bg=BG)
        self.win.title('Story')
        self.win.protocol('WM_DELETE_WINDOW', self.close)
        self.win.bind('<Escape>', lambda e: self.close())
        family = (F.display.actual('family') if F.display is not None
                  else tkfont.nametofont('TkDefaultFont').actual('family'))
        self.fonts = {k: tkfont.Font(self.win, family=family, size=s, weight='bold' if k != 'small' else 'normal')
                      for k, s in SIZES.items()}
        top = tk.Frame(self.win, bg=BG)
        top.pack(fill='x', padx=24, pady=(18, 6))
        self.state = tk.Label(top, font=self.fonts['mid'], bg=BG, fg=OK, anchor='w')
        self.state.pack(side='left')
        self.count = tk.Label(top, font=self.fonts['huge'], bg=BG, fg=TEXT, anchor='e')
        self.count.pack(side='right')
        self.task = tk.Label(self.win, font=self.fonts['huge'], bg=PANEL, fg=TEXT, justify='center', padx=24, pady=28)
        self.task.pack(fill='both', expand=True, padx=24, pady=10)
        self.line = tk.Label(self.win, font=self.fonts['line'], bg=BG, fg=TEXT, justify='center', padx=16, pady=10)
        self.line.pack(fill='x', padx=24, pady=(4, 4))
        self.levels = tk.Label(self.win, font=self.fonts['mid'], bg=BG, fg=MUTED)
        self.levels.pack(fill='x', padx=24, pady=(4, 4))
        self.foot = tk.Label(self.win, font=self.fonts['small'], bg=BG, fg=MUTED)
        self.foot.pack(side='bottom', pady=(0, 12))
        self.place(root, placement)
        self.win.bind('<Configure>', self._rescale)

    def place(self, root, placement: str) -> None:
        screens = list_screens(root)
        index = 1 if placement == 'auto' and len(screens) > 1 else (
            int(placement) - 1 if placement.isdigit() and 1 <= int(placement) <= len(screens) else None)
        if index is None:
            self.win.geometry('1100x700')
            return
        x, y, width, height, _primary = screens[index]
        self.win.overrideredirect(True)
        self.win.geometry(f'{width}x{height}+{x}+{y}')

    def _rescale(self, event):
        if event.widget is not self.win:
            return
        width, height = max(500, event.width), max(350, event.height)
        k = min(width / 1280, height / 800)
        for name, size in SIZES.items():
            self.fonts[name].configure(size=max(9, int(size * k)))
        self.task.configure(wraplength=width - 110)
        self.line.configure(wraplength=width - 90)

    def show(self, snap: dict) -> None:
        if self.closed:
            return
        try:
            self._show(snap)
        except tk.TclError:
            self.closed = True

    def _show(self, snap: dict) -> None:
        state = snap.get('state')
        words = {'preparing': 'GETTING READY', 'paused': 'PAUSED', 'debrief': 'HOW WAS IT?', 'over': 'OVER'}
        self.state.configure(text=words.get(state, 'PLAYING') + f"     debt {snap.get('debt', 0)}",
                             fg=ALERT if state in ('paused', 'debrief') else OK)
        breath = snap.get('counting') == 'breath'
        if breath:
            self.state.configure(text='HOLDING' if snap.get('holding') else 'BREATHE', fg=OK if snap.get('holding') else ALERT)
        self.foot.configure(text='Tap B2: I am close.   Three times: I came.   Hold B1: stop.' if breath else
                            'B2 once: I am close.   Three times: I came.   Hold two seconds: refuse.   Hold B1: stop.')
        if snap.get('close'):
            self.state.configure(text='CLOSE: EVERYTHING WAITS', fg=ALERT)
        ready = snap.get('counting') == 'ready'
        left = snap.get('left_s')
        self.count.configure(text='PRESS B2' if ready else f'{left // 60}:{left % 60:02d}' if left is not None else '',
                             fg=ALERT if ready else TEXT)
        if state == 'over':
            self.task.configure(text='Everything is off.' + (f"\n{snap['error']}" if snap.get('error') else ''))
            self.line.configure(text='', bg=BG)
            self.levels.configure(text='')
            return
        self.task.configure(text=snap.get('task') or snap.get('say') or '')
        line = snap.get('line') or {}
        same = line.get('text') == snap.get('task')
        bg, fg = TONE_COLOURS.get(line.get('tone'), TONE_COLOURS['neutral'])
        self.line.configure(text='' if same else line.get('text', ''), bg=BG if same or not line.get('text') else bg,
                            fg=fg)
        self.levels.configure(text='     '.join(f'{k} {v}' for k, v in (snap.get('levels') or {}).items())
                              + ''.join(f'     {name}: no connection' for name in snap.get('gone') or ()))

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            try:
                self.win.destroy()
            except tk.TclError:
                pass
