"""Small reusable widgets drawn with plain Tk/ttk (no extra dependencies)."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from .theme import C, F, S


class Card(tk.Frame):
    """Rounded-look surface with an optional title row and a ttk body frame.

    ``card.body`` is where content goes; ``card.actions`` (right side of the
    title row) is for small header buttons or switches.
    """
    def __init__(self, parent, title: str | None = None, subtitle: str | None = None,
                 padding: int = 14):
        super().__init__(parent, bg=C.surface, highlightthickness=1,
                         highlightbackground=C.border, highlightcolor=C.border, bd=0)
        pad = S(padding)
        self.head = ttk.Frame(self, style='Card.TFrame')
        self.actions = ttk.Frame(self.head, style='Card.TFrame')
        if title:
            self.head.pack(fill='x', padx=pad, pady=(pad, 0))
            titles = ttk.Frame(self.head, style='Card.TFrame')
            titles.pack(side='left', fill='x', expand=True)
            self.title_label = ttk.Label(titles, text=title, style='H2.Card.TLabel')
            self.title_label.pack(anchor='w')
            if subtitle is not None:
                self.subtitle_label = ttk.Label(titles, text=subtitle, style='Small.Card.TLabel')
                self.subtitle_label.pack(anchor='w', pady=(S(1), 0))
            self.actions.pack(side='right')
        self.body = ttk.Frame(self, style='Card.TFrame')
        self.body.pack(fill='both', expand=True, padx=pad, pady=(S(10) if title else pad, pad))


class ScrollFrame(ttk.Frame):
    """Vertically scrollable area; the mouse wheel scrolls whichever area is hovered."""
    def __init__(self, parent, padding: int | tuple = 20, max_width: int | None = None):
        super().__init__(parent)
        self.canvas = tk.Canvas(self, bg=C.bg, highlightthickness=0, bd=0)
        self.scrollbar = ttk.Scrollbar(self, orient='vertical', command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self._on_scroll)
        self.canvas.pack(side='left', fill='both', expand=True)
        pad = tuple(S(v) for v in padding) if isinstance(padding, tuple) else S(padding)
        self.inner = ttk.Frame(self.canvas, padding=pad)
        self.max_width = S(max_width) if max_width else None
        self._window = self.canvas.create_window((0, 0), window=self.inner, anchor='nw')
        self.inner.bind('<Configure>', self._update_region)
        self.canvas.bind('<Configure>', self._fit_width)
        self._scroll_visible = False
        for widget in (self.canvas, self.inner):
            widget.bind('<Enter>', self._bind_wheel, add='+')
            widget.bind('<Leave>', self._unbind_wheel, add='+')

    def _on_scroll(self, first, last):
        self.scrollbar.set(first, last)
        needed = not (float(first) <= 0.0 and float(last) >= 1.0)
        if needed != self._scroll_visible:
            self._scroll_visible = needed
            if needed:
                self.scrollbar.pack(side='right', fill='y', before=self.canvas)
            else:
                self.scrollbar.pack_forget()

    def _update_region(self, _event=None):
        self.canvas.configure(scrollregion=self.canvas.bbox('all'))

    def _fit_width(self, event):
        width = event.width
        x = 0
        if self.max_width and width > self.max_width:
            x = (width - self.max_width) // 2
            width = self.max_width
        self.canvas.itemconfigure(self._window, width=width)
        self.canvas.coords(self._window, x, 0)

    def _bind_wheel(self, _event=None):
        # Scrolling the page must not turn the number or choice that happens to lie under the pointer.
        for kind in ('TSpinbox', 'TCombobox'):
            for sequence in ('<MouseWheel>', '<Button-4>', '<Button-5>'):
                self.canvas.unbind_class(kind, sequence)
        self.canvas.bind_all('<MouseWheel>', self._wheel)
        self.canvas.bind_all('<Button-4>', self._wheel)
        self.canvas.bind_all('<Button-5>', self._wheel)

    def _unbind_wheel(self, event=None):
        # Leaving into a child widget also fires <Leave>; only unbind when the
        # pointer has really left the scroll area.
        try:
            x, y = self.winfo_pointerxy()
            widget = self.winfo_containing(x, y)
        except (tk.TclError, KeyError):
            widget = None
        while widget is not None:
            if widget is self:
                return
            widget = getattr(widget, 'master', None)
        for sequence in ('<MouseWheel>', '<Button-4>', '<Button-5>'):
            self.canvas.unbind_all(sequence)

    def _wheel(self, event):
        widget = event.widget
        if isinstance(widget, str):  # e.g. a combobox drop-down
            return None
        if isinstance(widget, (tk.Text, ttk.Treeview, tk.Listbox)):
            return None  # these scroll themselves
        if not self._scroll_visible:
            return None
        if getattr(event, 'num', 0) == 4:
            steps = -3
        elif getattr(event, 'num', 0) == 5:
            steps = 3
        else:
            delta = event.delta
            steps = -int(delta / 40) if abs(delta) >= 40 else (-1 if delta > 0 else 1)
        self.canvas.yview_scroll(steps, 'units')
        return 'break'

    def scroll_to_top(self):
        self.canvas.yview_moveto(0)


class Dot(tk.Canvas):
    """A small coloured status dot."""
    def __init__(self, parent, size: int = 9, bg: str | None = None, kind: str = 'off'):
        size = S(size)
        super().__init__(parent, width=size + 2, height=size + 2, bg=bg or C.surface,
                         highlightthickness=0, bd=0)
        self._oval = self.create_oval(1, 1, size + 1, size + 1, outline='', fill=C.state(kind))

    def set(self, kind: str):
        self.itemconfigure(self._oval, fill=C.state(kind))


class StatusPill(tk.Frame):
    """Header status: ● Name  value."""
    def __init__(self, parent, name: str, bg: str):
        super().__init__(parent, bg=C.surface2, padx=S(10), pady=S(5),
                         highlightthickness=1, highlightbackground=C.border)
        self.dot = Dot(self, bg=C.surface2)
        self.dot.pack(side='left', padx=(0, S(7)))
        tk.Label(self, text=name, bg=C.surface2, fg=C.muted, font=F.small).pack(side='left')
        self.value = tk.Label(self, text='—', bg=C.surface2, fg=C.text, font=F.bold)
        self.value.pack(side='left', padx=(S(6), 0))

    def set(self, text: str, kind: str):
        self.value.configure(text=text)
        self.dot.set(kind)


class Switch(tk.Canvas):
    """iOS-style toggle bound to a BooleanVar. Calls ``command`` after a user toggle."""
    def __init__(self, parent, variable: tk.BooleanVar, command=None, bg: str | None = None,
                 on_colour: str | None = None):
        self.w, self.h = S(34), S(18)
        super().__init__(parent, width=self.w, height=self.h, bg=bg or C.surface,
                         highlightthickness=0, bd=0, cursor='hand2', takefocus=1)
        self.variable = variable
        self.command = command
        self.on_colour = on_colour or C.accent
        self.enabled = True
        self.bind('<Button-1>', self._toggle)
        self.bind('<space>', self._toggle)
        self.bind('<FocusIn>', lambda e: self._draw())
        self.bind('<FocusOut>', lambda e: self._draw())
        self._trace = variable.trace_add('write', lambda *_: self._draw())
        self.bind('<Destroy>', self._cleanup, add='+')
        self._draw()

    def _cleanup(self, _event=None):
        try:
            self.variable.trace_remove('write', self._trace)
        except (tk.TclError, ValueError):
            pass

    def set_enabled(self, enabled: bool):
        self.enabled = enabled
        self.configure(cursor='hand2' if enabled else 'arrow')
        self._draw()

    def _toggle(self, _event=None):
        if not self.enabled:
            return 'break'
        self.variable.set(not self.variable.get())
        if self.command:
            self.command()
        return 'break'

    def _draw(self):
        try:
            on = bool(self.variable.get())
        except tk.TclError:
            return
        self.delete('all')
        w, h, r = self.w, self.h, self.h / 2
        track = (self.on_colour if on else C.surface3) if self.enabled else C.surface2
        self.create_oval(0, 0, h, h, fill=track, outline=track)
        self.create_oval(w - h, 0, w, h, fill=track, outline=track)
        self.create_rectangle(r, 0, w - r, h, fill=track, outline=track)
        knob = C.on_accent if (on and self.enabled and not C.dark) else ('#ffffff' if self.enabled else C.faint)
        pad = S(3)
        x0 = w - h + pad if on else pad
        self.create_oval(x0, pad, x0 + h - 2 * pad, h - pad, fill=knob, outline='')
        try:
            focused = self.focus_get() is self
        except (tk.TclError, KeyError):
            focused = False
        if focused:
            self.create_rectangle(0, 0, w - 1, h - 1, outline=C.accent, dash=(1, 2))


class DraggableValue(ttk.Frame):
    """Numeric entry with a vertical drag grip and Up/Down arrow-key steps.

    Values are clamped to [low, high]. The mouse wheel is deliberately not
    captured, so scrolling the page never changes a value by accident.
    """
    def __init__(self, parent, variable: tk.StringVar, low, high, step=1, onchange=None,
                 width=7, unit: str = '', style_prefix: str = 'Card'):
        super().__init__(parent, style=f'{style_prefix}.TFrame')
        self.variable = variable
        self.low, self.high, self.step = low, high, step
        self.onchange = onchange
        self.drag_start = None
        self.grip = ttk.Label(self, text='⇕', cursor='sb_v_double_arrow', style=f'Muted.{style_prefix}.TLabel')
        self.grip.pack(side='left', padx=(0, S(3)))
        self.entry = ttk.Entry(self, textvariable=variable, width=width)
        self.entry.pack(side='left')
        if unit:
            ttk.Label(self, text=unit, style=f'Small.{style_prefix}.TLabel').pack(side='left', padx=(S(5), 0))
        self.grip.bind('<ButtonPress-1>', self._down)
        self.grip.bind('<B1-Motion>', self._move)
        self.grip.bind('<ButtonRelease-1>', self._up)
        self.entry.bind('<KeyRelease>', self._typed)
        self.entry.bind('<Up>', lambda e: self._nudge(1))
        self.entry.bind('<Down>', lambda e: self._nudge(-1))
        self.entry.bind('<Prior>', lambda e: self._nudge(10))
        self.entry.bind('<Next>', lambda e: self._nudge(-10))
        self._trace = variable.trace_add('write', lambda *_: self._validate_style())
        self.bind('<Destroy>', self._cleanup, add='+')
        self._validate_style()

    def _cleanup(self, _event=None):
        try:
            self.variable.trace_remove('write', self._trace)
        except (tk.TclError, ValueError):
            pass

    def _current(self) -> float | None:
        try:
            return float(self.variable.get().replace(',', '.'))
        except (ValueError, tk.TclError):
            return None

    def _validate_style(self):
        value = self._current()
        ok = value is not None and self.low <= value <= self.high
        try:
            self.entry.configure(style='TEntry' if ok else 'Invalid.TEntry')
        except tk.TclError:
            pass

    def _format(self, value: float) -> str:
        return str(int(round(value))) if self.step >= 1 else f'{value:.2f}'.rstrip('0').rstrip('.')

    def _set(self, value: float):
        value = max(self.low, min(self.high, value))
        display = self._format(value)
        if display != self.variable.get():
            self.variable.set(display)
            if self.onchange:
                self.onchange()

    def _typed(self, event):
        if event.keysym in ('Up', 'Down', 'Prior', 'Next', 'Tab', 'ISO_Left_Tab'):
            return
        if self.onchange:
            self.onchange()

    def _nudge(self, steps: int):
        current = self._current()
        self._set((current if current is not None else self.low) + steps * self.step)
        return 'break'

    def _down(self, event):
        current = self._current()
        self.drag_start = (event.y_root, current if current is not None else self.low)

    def _move(self, event):
        if self.drag_start is None:
            return
        start_y, start_val = self.drag_start
        self._set(start_val + round((start_y - event.y_root) / S(4)) * self.step)

    def _up(self, _event):
        self.drag_start = None


class Tooltip:
    """Hover help for any widget."""
    def __init__(self, widget, text: str, delay: int = 450):
        self.widget, self.text, self.delay = widget, text, delay
        self.tip = None
        self.job = None
        widget.bind('<Enter>', self._schedule, add='+')
        widget.bind('<Leave>', self._hide, add='+')
        widget.bind('<ButtonPress>', self._hide, add='+')

    def _schedule(self, _event=None):
        self._cancel()
        self.job = self.widget.after(self.delay, self._show)

    def _cancel(self):
        if self.job:
            try:
                self.widget.after_cancel(self.job)
            except tk.TclError:
                pass
            self.job = None

    def _show(self):
        if self.tip or not self.text:
            return
        try:
            x = self.widget.winfo_rootx() + S(8)
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + S(6)
        except tk.TclError:
            return
        self.tip = tk.Toplevel(self.widget)
        self.tip.wm_overrideredirect(True)
        self.tip.wm_geometry(f'+{x}+{y}')
        frame = tk.Frame(self.tip, bg=C.border, padx=1, pady=1)
        frame.pack()
        tk.Label(frame, text=self.text, bg=C.surface3, fg=C.text, font=F.small, justify='left',
                 wraplength=S(320), padx=S(9), pady=S(6)).pack()

    def _hide(self, _event=None):
        self._cancel()
        if self.tip is not None:
            try:
                self.tip.destroy()
            except tk.TclError:
                pass
            self.tip = None


class LevelBar(tk.Canvas):
    """Thin horizontal 0–100 % bar."""
    def __init__(self, parent, width: int = 120, height: int = 6, colour: str | None = None,
                 bg: str | None = None):
        super().__init__(parent, width=S(width), height=S(height), bg=bg or C.surface,
                         highlightthickness=0, bd=0)
        self.colour = colour or C.accent
        self.value = 0
        self.bind('<Configure>', lambda e: self._draw())
        self._draw()

    def set(self, percent: float, colour: str | None = None):
        self.value = max(0.0, min(100.0, float(percent)))
        if colour:
            self.colour = colour
        self._draw()

    def _draw(self):
        self.delete('all')
        w = max(self.winfo_width(), int(self['width']))
        h = max(self.winfo_height(), int(self['height']))
        self.create_rectangle(0, 0, w, h, fill=C.surface3, outline='')
        if self.value > 0:
            self.create_rectangle(0, 0, max(2, w * self.value / 100), h, fill=self.colour, outline='')


class Collapsible(ttk.Frame):
    """A "▸ Title" row that shows/hides ``self.body``."""
    def __init__(self, parent, title: str, open_: bool = False, style_prefix: str = 'Card'):
        super().__init__(parent, style=f'{style_prefix}.TFrame')
        self.title = title
        self.is_open = open_
        self.toggle = ttk.Label(self, cursor='hand2', style=f'Muted.{style_prefix}.TLabel')
        self.toggle.pack(anchor='w')
        self.toggle.bind('<Button-1>', lambda e: self.set_open(not self.is_open))
        self.body = ttk.Frame(self, style=f'{style_prefix}.TFrame')
        self.set_open(open_)

    def set_open(self, value: bool):
        self.is_open = value
        self.toggle.configure(text=('▾  ' if value else '▸  ') + self.title)
        if value:
            self.body.pack(fill='x', pady=(S(6), 0))
        else:
            self.body.pack_forget()


class NavButton(tk.Frame):
    """Sidebar navigation entry with an accent marker when selected."""
    def __init__(self, parent, icon: str, text: str, command):
        super().__init__(parent, bg=C.sidebar, cursor='hand2')
        self.command = command
        self.selected = False
        self.marker = tk.Frame(self, bg=C.sidebar, width=S(3))
        self.marker.pack(side='left', fill='y')
        self.icon = tk.Label(self, text=icon, bg=C.sidebar, fg=C.muted, font=F.h2, width=2)
        self.icon.pack(side='left', padx=(S(12), S(6)), pady=S(9))
        self.label = tk.Label(self, text=text, bg=C.sidebar, fg=C.muted, font=F.base, anchor='w')
        self.label.pack(side='left', fill='x', expand=True)
        self.badge = tk.Label(self, text='', bg=C.sidebar, fg=C.faint, font=F.tiny)
        self.badge.pack(side='right', padx=(0, S(12)))
        for widget in (self, self.icon, self.label, self.badge):
            widget.bind('<Button-1>', lambda e: self.command())
            widget.bind('<Enter>', lambda e: self._paint(hover=True))
            widget.bind('<Leave>', lambda e: self._paint(hover=False))

    def set_selected(self, selected: bool):
        self.selected = selected
        self._paint()

    def set_badge(self, text: str, kind: str = 'off'):
        self.badge.configure(text=text, fg=C.state(kind) if text else C.faint)

    def _paint(self, hover: bool = False):
        bg = C.surface if self.selected else (C.blend(C.text, .05, C.sidebar) if hover else C.sidebar)
        fg = C.text if self.selected or hover else C.muted
        self.configure(bg=bg)
        self.marker.configure(bg=C.accent if self.selected else bg)
        for widget in (self.icon, self.label, self.badge):
            widget.configure(bg=bg)
        self.icon.configure(fg=C.accent if self.selected else fg)
        self.label.configure(fg=fg)


class Chip(tk.Label):
    """Tiny rounded-ish tag label."""
    def __init__(self, parent, text: str = '', kind: str = 'off', bg: str | None = None):
        super().__init__(parent, text=text, font=F.tiny, padx=S(6), pady=S(1))
        self._parent_bg = bg or C.surface
        self.set(text, kind)

    def set(self, text: str, kind: str = 'off'):
        colour = C.state(kind) if kind in ('ok', 'busy', 'warn', 'error', 'off', 'info') else kind
        self.configure(text=text, fg=colour, bg=C.blend(colour, .16, self._parent_bg))


def section_label(parent, text: str, style_prefix: str = 'Card'):
    """Small upper-case group heading inside a card."""
    return ttk.Label(parent, text=text.upper(), style=f'Faint.{style_prefix}.TLabel')


def rounded_rect(canvas, x0, y0, x1, y1, r, **kw):
    """Rounded rectangle on a Tk canvas (smoothed polygon)."""
    r = max(0, min(r, (x1 - x0) / 2, (y1 - y0) / 2))
    points = (x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1,
              x1 - r, y1, x0 + r, y1, x0, y1, x0, y1 - r, x0, y0 + r, x0, y0)
    return canvas.create_polygon(*points, smooth=True, **kw)


class RoundButton(tk.Canvas):
    """Circular icon button ('−', '+') with press-and-hold auto-repeat."""
    def __init__(self, parent, text: str, command, size: int = 30, bg: str | None = None,
                 repeat: bool = True):
        self.size = S(size)
        super().__init__(parent, width=self.size, height=self.size, bg=bg or C.surface,
                         highlightthickness=0, bd=0, cursor='hand2')
        self.text, self.command, self.repeat = text, command, repeat
        self.enabled = True
        self.hover = False
        self._job = None
        self.bind('<ButtonPress-1>', self._press)
        self.bind('<ButtonRelease-1>', self._release)
        self.bind('<Enter>', lambda e: self._set_hover(True))
        self.bind('<Leave>', lambda e: (self._set_hover(False), self._release()))
        self._draw()

    def set_enabled(self, enabled: bool):
        self.enabled = enabled
        self.configure(cursor='hand2' if enabled else 'arrow')
        self._draw()

    def _set_hover(self, value):
        self.hover = value
        self._draw()

    def _draw(self):
        self.delete('all')
        s = self.size
        fill = (C.surface3 if self.hover else C.surface2) if self.enabled else C.surface
        self.create_oval(1, 1, s - 1, s - 1, fill=fill, outline=C.border)
        self.create_text(s / 2, s / 2, text=self.text, fill=C.accent if self.enabled else C.faint, font=F.h2)

    def _press(self, _event=None):
        if not self.enabled:
            return
        self.command()
        if self.repeat:
            self._job = self.after(420, self._tick)

    def _tick(self):
        if not self.enabled:
            return
        self.command()
        self._job = self.after(70, self._tick)

    def _release(self, _event=None):
        if self._job is not None:
            try:
                self.after_cancel(self._job)
            except tk.TclError:
                pass
            self._job = None


class Stepper(tk.Frame):
    """[−] value [+]: DG-LAB-style number control. Typing and ↑/↓ also work."""
    def __init__(self, parent, variable: tk.StringVar, low, high, step=1, onchange=None,
                 unit: str = '', width: int = 5, bg: str | None = None, fmt=None):
        bg = bg or C.surface
        super().__init__(parent, bg=bg)
        self.variable, self.low, self.high, self.step = variable, low, high, step
        self.onchange, self.fmt = onchange, fmt
        self.minus = RoundButton(self, '−', lambda: self.nudge(-1), size=26, bg=bg)
        self.minus.pack(side='left')
        box = tk.Frame(self, bg=bg)
        box.pack(side='left', padx=S(5))
        self.entry = ttk.Entry(box, textvariable=variable, width=width, justify='center')
        self.entry.pack(side='left')
        if unit:
            tk.Label(box, text=unit, bg=bg, fg=C.muted, font=F.small).pack(side='left', padx=(S(3), 0))
        self.plus = RoundButton(self, '+', lambda: self.nudge(1), size=26, bg=bg)
        self.plus.pack(side='left')
        self.entry.bind('<KeyRelease>', self._typed)
        self.entry.bind('<Up>', lambda e: self.nudge(1))
        self.entry.bind('<Down>', lambda e: self.nudge(-1))
        self.entry.bind('<Prior>', lambda e: self.nudge(10))
        self.entry.bind('<Next>', lambda e: self.nudge(-10))
        self._trace = variable.trace_add('write', lambda *_: self._validate_style())
        self.bind('<Destroy>', self._cleanup, add='+')
        self._validate_style()

    def _cleanup(self, _event=None):
        try:
            self.variable.trace_remove('write', self._trace)
        except (tk.TclError, ValueError):
            pass

    def set_enabled(self, enabled: bool):
        self.minus.set_enabled(enabled)
        self.plus.set_enabled(enabled)
        self.entry.state(['!disabled' if enabled else 'disabled'])

    def value(self):
        try:
            return float(self.variable.get().replace(',', '.'))
        except (ValueError, tk.TclError):
            return None

    def _validate_style(self):
        value = self.value()
        ok = value is not None and self.low <= value <= self.high
        try:
            self.entry.configure(style='TEntry' if ok else 'Invalid.TEntry')
        except tk.TclError:
            pass

    def _format(self, value):
        if self.fmt:
            return self.fmt(value)
        return str(int(round(value))) if self.step >= 1 else f'{value:.2f}'.rstrip('0').rstrip('.')

    def nudge(self, steps: int):
        current = self.value()
        value = max(self.low, min(self.high, (current if current is not None else self.low) + steps * self.step))
        text = self._format(value)
        if text != self.variable.get():
            self.variable.set(text)
            if self.onchange:
                self.onchange()
        return 'break'

    def _typed(self, event):
        if event.keysym in ('Up', 'Down', 'Prior', 'Next', 'Tab', 'ISO_Left_Tab'):
            return
        if self.onchange:
            self.onchange()


class Segmented(tk.Frame):
    """Row of mutually exclusive pill buttons (A/B tabs, theme choice...)."""
    def __init__(self, parent, options, value: str, command, bg: str | None = None, big: bool = False):
        bg = bg or C.bg
        super().__init__(parent, bg=bg)
        self.command = command
        self.value = value
        self.buttons = {}
        for key, text in options:
            label = tk.Label(self, text=text, font=F.bold if big else F.small, cursor='hand2',
                             padx=S(22 if big else 12), pady=S(8 if big else 4))
            label.pack(side='left', padx=(0, S(6)), fill='x', expand=big)
            label.bind('<Button-1>', lambda e, k=key: self.select(k))
            self.buttons[key] = label
        self._paint()

    def select(self, key, notify: bool = True):
        self.value = key
        self._paint()
        if notify and self.command:
            self.command(key)

    def _paint(self):
        for key, label in self.buttons.items():
            on = key == self.value
            label.configure(bg=C.accent if on else C.surface2, fg=C.on_accent if on else C.accent)
