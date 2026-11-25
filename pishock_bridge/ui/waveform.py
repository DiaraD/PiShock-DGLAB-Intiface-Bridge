"""Waveform canvases: the interactive envelope editor and a small read-only preview.

Both draw the *25 ms intensity envelope* (what is written into the BLE slots),
not the electrical carrier. Interaction only edits the profile; it never sends
anything by itself.
"""
from __future__ import annotations

import tkinter as tk

from ..dglab_patterns import ChannelProfile, preview_samples, editable_points
from .theme import C, F, S


def _curve(values, x0, y0, w, h):
    coords = []
    n = max(1, len(values) - 1)
    for i, v in enumerate(values):
        coords.extend((x0 + w * i / n, y0 + h - h * v / 100))
    return coords


class WaveformEditor(tk.Canvas):
    """Envelope graph with draggable control points.

    Callbacks: ``on_edit(action, index, value)`` where action is one of
    'down', 'move', 'up', 'insert', 'remove'; index is the point index (or
    insert position) and value the 0..100 *shape* value under the cursor.
    The owner decides what to do (convert preset → Custom, update text...).
    """
    PAD_L, PAD_R, PAD_T, PAD_B = 34, 10, 10, 18

    def __init__(self, parent, height: int = 150, on_edit=None):
        super().__init__(parent, height=S(height), bg=C.graph_bg, highlightthickness=1,
                         highlightbackground=C.border, bd=0, cursor='crosshair')
        self.on_edit = on_edit
        self.profile: ChannelProfile | None = None
        self.playhead: float | None = None  # 0..1 position in the cycle
        self.level: int = 0                 # current Intiface input %, for the label
        self.hover_index: int | None = None
        self.drag_index: int | None = None
        self.bind('<Configure>', lambda e: self.redraw())
        self.bind('<Motion>', self._motion)
        self.bind('<Leave>', self._leave)
        self.bind('<Button-1>', lambda e: self._edit(e, 'down'))
        self.bind('<B1-Motion>', lambda e: self._edit(e, 'move'))
        self.bind('<ButtonRelease-1>', lambda e: self._edit(e, 'up'))
        self.bind('<Double-Button-1>', lambda e: self._edit(e, 'insert'))
        self.bind('<Button-3>', lambda e: self._edit(e, 'remove'))
        self.bind('<Button-2>', lambda e: self._edit(e, 'remove'))  # macOS right click

    # geometry -------------------------------------------------------------
    def _box(self):
        w = max(self.winfo_width(), S(240))
        h = max(self.winfo_height(), int(self['height']))
        x0, y0 = S(self.PAD_L), S(self.PAD_T)
        return x0, y0, w - x0 - S(self.PAD_R), h - y0 - S(self.PAD_B)

    def _points(self):
        if self.profile is None or self.profile.pattern == 'Audio Clip':
            return ()
        try:
            return editable_points(self.profile)
        except ValueError:
            return ()

    def _point_xy(self, i, n, value):
        x0, y0, w, h = self._box()
        amp = self.profile.amplitude if self.profile else 100
        return x0 + w * i / n, y0 + h - h * amp * value / 10000

    def position(self, x: float, y: float) -> tuple[int, float, int]:
        """Map a pixel to (point index, shape value 0..100, insert index)."""
        x0, y0, w, h = self._box()
        n = max(1, len(self._points()))
        x = max(x0, min(x0 + w, x))
        y = max(y0, min(y0 + h, y))
        amount = 100 * (y0 + h - y) / h
        amp = max(1, self.profile.amplitude if self.profile else 100)
        shape = min(100.0, amount * 100 / amp)
        rel = (x - x0) / w
        return min(n - 1, int(rel * n)), shape, round(rel * n)

    # events -----------------------------------------------------------------
    def _edit(self, event, action):
        if self.profile is None or self.profile.pattern == 'Audio Clip' or not self.on_edit:
            return
        index, value, insert_at = self.position(event.x, event.y)
        if action == 'down':
            self.drag_index = index
        elif action == 'move' and self.drag_index is not None:
            index = self.drag_index
        elif action == 'up':
            self.drag_index = None
        self.on_edit(action, insert_at if action == 'insert' else index, value)
        self.redraw()

    def _motion(self, event):
        if self.drag_index is not None or self.profile is None:
            return
        points = self._points()
        if not points:
            return
        index, _, _ = self.position(event.x, event.y)
        if index != self.hover_index:
            self.hover_index = index
            self.redraw()

    def _leave(self, _event):
        if self.hover_index is not None:
            self.hover_index = None
            self.redraw()

    # drawing ----------------------------------------------------------------
    def set_profile(self, profile: ChannelProfile | None):
        self.profile = profile
        self.redraw()

    def set_playhead(self, position: float | None, level: int = 0):
        self.playhead, self.level = position, level
        self.redraw()

    def redraw(self):
        self.delete('all')
        x0, y0, w, h = self._box()
        total_w = x0 + w + S(self.PAD_R)
        # grid + axis labels
        for pct in (0, 50, 100):
            y = y0 + h - h * pct / 100
            self.create_line(x0, y, x0 + w, y, fill=C.graph_grid, dash=(2, 4) if pct == 50 else ())
            self.create_text(x0 - S(6), y, text=f'{pct}', anchor='e', fill=C.faint, font=F.tiny)
        profile = self.profile
        if profile is None:
            self.create_text(total_w / 2, y0 + h / 2, text='No pattern', fill=C.faint, font=F.small)
            return
        duration = profile.duration_seconds()
        self.create_text(x0, y0 + h + S(9), text='0 s', anchor='w', fill=C.faint, font=F.tiny)
        self.create_text(x0 + w, y0 + h + S(9), text=f'{duration:g} s', anchor='e', fill=C.faint, font=F.tiny)
        values = preview_samples(profile, 600 if profile.pattern == 'Audio Clip' else 160)
        line = _curve(values, x0, y0, w, h)
        fill = C.blend(C.blue, .22, C.graph_bg)
        self.create_polygon(x0, y0 + h, *line, x0 + w, y0 + h, fill=fill, outline='')
        self.create_line(*line, fill=C.blue, width=S(2))
        # playhead
        if self.playhead is not None:
            px = x0 + w * self.playhead
            self.create_line(px, y0, px, y0 + h, fill=C.accent, width=S(2))
        # control points
        points = self._points()
        n = len(points)
        r = S(4)
        for i, v in enumerate(points):
            x, y = self._point_xy(i, n, v)
            active = i in (self.hover_index, self.drag_index)
            rr = r + (S(2) if active else 0)
            self.create_oval(x - rr, y - rr, x + rr, y + rr, fill=C.accent,
                             outline=C.text if active else C.graph_bg, width=S(1.5) if active else 1)
        shown = self.drag_index if self.drag_index is not None else self.hover_index
        if shown is not None and shown < n:
            x, y = self._point_xy(shown, n, points[shown])
            label = f'{round(points[shown] * profile.amplitude / 100)}%'
            ty = y - S(14) if y - S(14) > y0 else y + S(14)
            self.create_text(min(max(x, x0 + S(14)), x0 + w - S(14)), ty, text=label,
                             fill=C.text, font=F.tiny)


class MiniWave(tk.Canvas):
    """Small read-only envelope preview with a playhead (dashboard)."""
    def __init__(self, parent, width: int = 180, height: int = 44, bg: str | None = None):
        super().__init__(parent, width=S(width), height=S(height), bg=bg or C.surface2,
                         highlightthickness=0, bd=0)
        self.profile: ChannelProfile | None = None
        self.playhead: float | None = None
        self.active = False
        self._cache = None
        self.bind('<Configure>', lambda e: self.redraw())

    def set(self, profile: ChannelProfile | None, playhead: float | None, active: bool):
        self.profile, self.playhead, self.active = profile, playhead, active
        self.redraw()

    def redraw(self):
        self.delete('all')
        w = max(self.winfo_width(), int(self['width']))
        h = max(self.winfo_height(), int(self['height']))
        pad = S(4)
        if self.profile is None:
            return
        key = (self.profile, w, h)
        if self._cache is None or self._cache[0] != key:
            values = preview_samples(self.profile, 240 if self.profile.pattern == 'Audio Clip' else 80)
            self._cache = (key, _curve(values, pad, pad, w - 2 * pad, h - 2 * pad))
        line = self._cache[1]
        colour = C.accent if self.active else C.faint
        bg = self['bg']
        self.create_polygon(pad, h - pad, *line, w - pad, h - pad,
                            fill=C.blend(colour, .2, bg), outline='')
        self.create_line(*line, fill=colour, width=S(1.5))
        if self.playhead is not None and self.active:
            x = pad + (w - 2 * pad) * self.playhead
            self.create_line(x, pad, x, h - pad, fill=C.text, width=1)
