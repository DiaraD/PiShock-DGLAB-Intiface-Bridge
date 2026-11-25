"""Waveform canvases: tile icons, read-only preview, the step (bar) editor and
the dashboard mini preview.

All of them draw the 25 ms intensity slots actually written to the controller
(and, where a pattern has them, its Coyote frequency codes) — not the
electrical carrier. Interaction only edits a profile; it never sends anything.
"""
from __future__ import annotations

import math
import tkinter as tk
from functools import lru_cache

from ..dglab_patterns import (ChannelProfile, OFFICIAL, SAMPLE_SECONDS, envelope, frequency_at,
                              preview_samples)
from .theme import C, F, S
from .widgets import rounded_rect


def slot_values(profile: ChannelProfile, limit: int = 480) -> tuple[list[int], list[int]]:
    """(intensities, frequencies) for one loop, at most ``limit`` points."""
    total = max(1, round(profile.duration_seconds() / SAMPLE_SECONDS))
    count = min(total, limit)
    times = [i * total / count * SAMPLE_SECONDS for i in range(count)]
    return ([envelope(profile, t) for t in times], [frequency_at(profile, t) for t in times])


@lru_cache(maxsize=256)
def _icon_points(profile: ChannelProfile, count: int = 36) -> tuple:
    values = preview_samples(profile, count)
    peak = max(values) or 1
    return tuple(v / peak for v in values)


def _curve(values, x0, y0, w, h):
    coords = []
    n = max(1, len(values) - 1)
    for i, v in enumerate(values):
        coords.extend((x0 + w * i / n, y0 + h - h * v / 100))
    return coords


class PatternTile(tk.Canvas):
    """Rounded tile with a mini icon of the waveform and its name (DG-LAB style)."""
    W, H = 104, 92

    def __init__(self, parent, key: str, name: str, subtitle: str = '', command=None,
                 profile: ChannelProfile | None = None, symbol: str | None = None, bg: str | None = None):
        super().__init__(parent, width=S(self.W), height=S(self.H), bg=bg or C.surface,
                         highlightthickness=0, bd=0, cursor='hand2')
        self.key, self.name, self.subtitle, self.command = key, name, subtitle, command
        self.profile, self.symbol = profile, symbol
        self.selected = False
        self.hover = False
        self.bind('<Button-1>', lambda e: self.command and self.command(self.key))
        self.bind('<Enter>', lambda e: self._set_hover(True))
        self.bind('<Leave>', lambda e: self._set_hover(False))
        self.draw()

    def _set_hover(self, value):
        self.hover = value
        self.draw()

    def set_selected(self, value: bool):
        if value != self.selected:
            self.selected = value
            self.draw()

    def set_profile(self, profile):
        self.profile = profile
        self.draw()

    def draw(self):
        self.delete('all')
        w, h = S(self.W), S(self.H)
        box = S(54)
        x0, y0 = (w - box) / 2, S(4)
        fill = C.accent if self.selected else (C.surface3 if self.hover else C.surface2)
        rounded_rect(self, x0, y0, x0 + box, y0 + box, S(12), fill=fill, outline='')
        ink = C.on_accent if self.selected else C.text
        if self.symbol:
            self.create_text(w / 2, y0 + box / 2, text=self.symbol, fill=C.accent if not self.selected else ink,
                             font=F.h1)
        elif self.profile is not None:
            try:
                pts = _icon_points(self.profile)
            except ValueError:
                pts = ()
            if len(pts) > 1:
                ix0, iw, iy0, ih = x0 + S(9), box - S(18), y0 + S(12), box - S(24)
                coords = []
                for i, v in enumerate(pts):
                    coords.extend((ix0 + iw * i / (len(pts) - 1), iy0 + ih - ih * v))
                self.create_line(*coords, fill=ink, width=S(2))
        name = self.name if len(self.name) <= 13 else self.name[:12] + '…'
        self.create_text(w / 2, y0 + box + S(12), text=name, fill=C.text if not self.selected else C.accent,
                         font=F.small)
        if self.subtitle:
            self.create_text(w / 2, y0 + box + S(27), text=self.subtitle, fill=C.faint, font=F.tiny)


class WavePreview(tk.Canvas):
    """Read-only view of one loop: intensity bars/curve, optional frequency lane, playhead."""
    def __init__(self, parent, height: int = 140, bg: str | None = None):
        super().__init__(parent, height=S(height), bg=bg or C.graph_bg, highlightthickness=0, bd=0)
        self.profile: ChannelProfile | None = None
        self.show_freq = False
        self.playhead: float | None = None
        self._cache = None
        self.bind('<Configure>', lambda e: self.redraw())

    def set_profile(self, profile: ChannelProfile | None, show_freq: bool = False):
        self.profile, self.show_freq = profile, show_freq
        self.redraw()

    def set_playhead(self, position: float | None):
        """Move only the playhead line (the rest of the drawing is unchanged)."""
        self.playhead = position
        self.delete('playhead')
        geometry = getattr(self, '_geometry', None)
        if position is not None and geometry is not None:
            x0, top, width, bottom = geometry
            px = x0 + width * position
            self.create_line(px, top, px, bottom, fill=C.text, width=S(1.5), tags='playhead')

    def redraw(self):
        self.delete('all')
        self._geometry = None
        w = max(self.winfo_width(), S(240))
        h = max(self.winfo_height(), int(self['height']))
        pad_l, pad_r, pad_t, pad_b = S(32), S(10), S(10), S(18)
        freq_h = S(30) if self.show_freq else 0
        x0, y0 = pad_l, pad_t
        pw, ph = w - pad_l - pad_r, h - pad_t - pad_b - freq_h - (S(8) if freq_h else 0)
        for pct in (0, 50, 100):
            y = y0 + ph - ph * pct / 100
            self.create_line(x0, y, x0 + pw, y, fill=C.graph_grid, dash=(2, 4) if pct == 50 else ())
            self.create_text(x0 - S(6), y, text=str(pct), anchor='e', fill=C.faint, font=F.tiny)
        if self.profile is None:
            return
        try:
            key = (self.profile, pw)
            if self._cache is None or self._cache[0] != key:
                self._cache = (key, slot_values(self.profile, limit=max(60, int(pw))))
            values, freqs = self._cache[1]
        except ValueError:
            return
        n = len(values)
        duration = self.profile.duration_seconds()
        self.create_text(x0, h - S(8), text='0 s', anchor='w', fill=C.faint, font=F.tiny)
        self.create_text(x0 + pw, h - S(8), text=f'{duration:g} s loop', anchor='e', fill=C.faint, font=F.tiny)
        if n <= pw / 3:  # wide enough: draw the real slots as bars
            bw = pw / n
            for i, v in enumerate(values):
                if v:
                    self.create_rectangle(x0 + i * bw + 1, y0 + ph - ph * v / 100, x0 + (i + 1) * bw - 1, y0 + ph,
                                          fill=C.accent, outline='')
        else:
            line = _curve(values, x0, y0, pw, ph)
            self.create_polygon(x0, y0 + ph, *line, x0 + pw, y0 + ph, fill=C.blend(C.accent, .25, C.graph_bg),
                                outline='')
            self.create_line(*line, fill=C.accent, width=S(1.5))
        if freq_h:
            fy0 = y0 + ph + S(8)
            self.create_text(x0 - S(6), fy0 + freq_h / 2, text='f', anchor='e', fill=C.faint, font=F.tiny)
            self.create_rectangle(x0, fy0, x0 + pw, fy0 + freq_h, fill=C.surface, outline='')
            fl = _curve([(f - 10) / 230 * 100 for f in freqs], x0, fy0 + 2, pw, freq_h - 4)
            if len(fl) >= 4:
                self.create_line(*fl, fill=C.blue, width=S(1.5))
        self._geometry = (x0, y0, pw, y0 + ph + (freq_h + S(8) if freq_h else 0))
        self.set_playhead(self.playhead)


class StepEditor(tk.Canvas):
    """Paint a Custom waveform: drag across the bars to set their heights.

    Left button paints, right button paints zero. With ``coyote=True`` a second
    lane edits each step's frequency code (10..240). ``on_change(values,
    freqs, done)`` is called while painting (done=False) and on release.
    """
    def __init__(self, parent, height: int = 190, on_change=None):
        super().__init__(parent, height=S(height), bg=C.graph_bg, highlightthickness=0, bd=0,
                         cursor='crosshair')
        self.on_change = on_change
        self.values: list[int] = []
        self.freqs: list[int] = []
        self.coyote = False
        self.default_freq = 80
        self.interpolation = 'Step'
        self.hover: tuple[str, int] | None = None
        self._last: tuple[str, int] | None = None
        self.bind('<Configure>', lambda e: self.redraw())
        self.bind('<ButtonPress-1>', lambda e: self._paint(e, False, start=True))
        self.bind('<B1-Motion>', lambda e: self._paint(e, False))
        self.bind('<ButtonRelease-1>', self._done)
        self.bind('<ButtonPress-3>', lambda e: self._paint(e, True, start=True))
        self.bind('<B3-Motion>', lambda e: self._paint(e, True))
        self.bind('<ButtonRelease-3>', self._done)
        self.bind('<Motion>', self._motion)
        self.bind('<Leave>', lambda e: self._set_hover(None))

    def set_steps(self, values, freqs, coyote: bool, default_freq: int, interpolation: str):
        self.values = list(values)
        self.freqs = list(freqs) if freqs else []
        self.coyote, self.default_freq, self.interpolation = coyote, default_freq, interpolation
        self.redraw()

    # geometry --------------------------------------------------------------
    def _lanes(self):
        w = max(self.winfo_width(), S(240))
        h = max(self.winfo_height(), int(self['height']))
        x0, pw = S(64), w - S(64) - S(10)
        top = S(22)
        if self.coyote:
            freq_h = S(48)
            ih = h - top - freq_h - S(26)
            return x0, pw, (top, ih), (top + ih + S(18), freq_h)
        return x0, pw, (top, h - top - S(10)), None

    def _hit(self, x, y, lane: str | None = None):
        """(lane, step index, value) under the pointer; ``lane`` locks a drag to one lane."""
        x0, pw, (iy, ih), freq = self._lanes()
        n = max(1, len(self.values))
        index = max(0, min(n - 1, int((x - x0) / pw * n)))
        if lane is None:
            lane = 'freq' if freq and y >= freq[0] - S(9) else 'int'
        if lane == 'freq' and freq:
            fy, fh = freq
            return 'freq', index, 10 + 230 * (fy + fh - max(fy, min(fy + fh, y))) / fh
        return 'int', index, 100 * (iy + ih - max(iy, min(iy + ih, y))) / ih

    # interaction -----------------------------------------------------------
    def _paint(self, event, erase: bool, start: bool = False):
        if not self.values:
            return
        locked = self._last[0] if (self._last and not start) else None
        lane, index, value = self._hit(event.x, event.y, locked)
        if start:
            self._last = (lane, index)
        if lane == 'freq':
            if not self.freqs:
                self.freqs = [self.default_freq] * len(self.values)
            value = self.default_freq if erase else round(value)
            target = self.freqs
        else:
            value = 0 if erase else round(value)
            target = self.values
        prev = self._last[1] if self._last and not start else index
        lo, hi = sorted((prev, index))
        for i in range(lo, hi + 1):  # fill skipped bars on fast drags
            target[i] = max(10 if lane == 'freq' else 0, min(240 if lane == 'freq' else 100, value))
        self._last = (lane, index)
        self.hover = (lane, index)
        self.redraw()
        if self.on_change:
            self.on_change(tuple(self.values), tuple(self.freqs), False)

    def _done(self, _event=None):
        if self._last is not None and self.on_change:
            self.on_change(tuple(self.values), tuple(self.freqs), True)
        self._last = None

    def _motion(self, event):
        if not self.values or self._last is not None:
            return
        lane, index, _ = self._hit(event.x, event.y)
        self._set_hover((lane, index))

    def _set_hover(self, value):
        if value != self.hover:
            self.hover = value
            self.redraw()

    # drawing -----------------------------------------------------------------
    def redraw(self):
        self.delete('all')
        if not self.values:
            return
        x0, pw, (iy, ih), freq = self._lanes()
        n = len(self.values)
        bw = pw / n
        gap = 1 if bw < S(6) else S(2)
        self.create_text(S(8), iy + S(2), text='Intensity', anchor='nw', fill=C.faint, font=F.tiny)
        for pct in (0, 50, 100):
            y = iy + ih - ih * pct / 100
            self.create_line(x0, y, x0 + pw, y, fill=C.graph_grid, dash=(2, 4) if pct == 50 else ())
            self.create_text(x0 - S(6), y, text=f'{pct}%', anchor='e', fill=C.faint, font=F.tiny)
        hl = self.hover[1] if self.hover else None
        for i, v in enumerate(self.values):
            colour = C.accent_hover if i == hl else C.accent
            top = iy + ih - ih * v / 100
            if v:
                self.create_rectangle(x0 + i * bw + gap, top, x0 + (i + 1) * bw - gap, iy + ih, fill=colour, outline='')
            else:
                self.create_line(x0 + i * bw + gap, iy + ih - 1, x0 + (i + 1) * bw - gap, iy + ih - 1,
                                 fill=C.faint)
        if self.interpolation != 'Step' and n > 1:  # what is actually streamed between steps
            pts = []
            samples = max(2 * n, 60)
            for k in range(samples + 1):
                pos = k / samples * n
                i = min(n - 1, int(pos))
                t = pos - i
                if self.interpolation == 'Sine':
                    t = (1 - math.cos(math.pi * t)) / 2
                v = (1 - t) * self.values[i] + t * self.values[(i + 1) % n]
                pts.extend((x0 + pw * k / samples, iy + ih - ih * v / 100))
            self.create_line(*pts, fill=C.text, width=S(1.5))
        if freq:
            fy, fh = freq
            self.create_text(S(8), fy, text='Frequency', anchor='nw', fill=C.faint, font=F.tiny)
            self.create_rectangle(x0, fy, x0 + pw, fy + fh, fill=C.surface, outline='')
            freqs = self.freqs or [self.default_freq] * n
            for i, f in enumerate(freqs):
                top = fy + fh - fh * (f - 10) / 230
                self.create_rectangle(x0 + i * bw + gap, top, x0 + (i + 1) * bw - gap, fy + fh,
                                      fill=C.blend(C.blue, .85 if i == hl else .55, C.surface), outline='')
            self.create_text(x0 - S(6), fy, text='240', anchor='e', fill=C.faint, font=F.tiny)
            self.create_text(x0 - S(6), fy + fh, text='10', anchor='e', fill=C.faint, font=F.tiny)
        if self.hover:
            lane, i = self.hover
            if 0 <= i < n:
                text = f'Step {i + 1}/{n} · {self.values[i]}%'
                if self.coyote:
                    text += f' · freq {(self.freqs or [self.default_freq] * n)[i]}'
                self.create_text(x0 + pw, S(4), text=text, anchor='ne', fill=C.text, font=F.small)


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
            try:
                values = slot_values(self.profile, limit=160)[0]
            except ValueError:
                return
            self._cache = (key, _curve(values, pad, pad, w - 2 * pad, h - 2 * pad))
        line = self._cache[1]
        if len(line) < 4:
            return
        colour = C.accent if self.active else C.faint
        bg = self['bg']
        self.create_polygon(pad, h - pad, *line, w - pad, h - pad, fill=C.blend(colour, .2, bg), outline='')
        self.create_line(*line, fill=colour, width=S(1.5))
        if self.playhead is not None and self.active:
            x = pad + (w - 2 * pad) * self.playhead
            self.create_line(x, pad, x, h - pad, fill=C.text, width=1)
