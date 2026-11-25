"""Colours, fonts, DPI scaling and ttk styles for the bridge window.

Everything visual is defined here so the rest of the UI only refers to
semantic names (``C.surface``, ``style='Card.TLabel'``...). Built on the
cross-platform ``clam`` theme so the app looks the same on every Windows
version instead of mixing native and custom widgets.
"""
from __future__ import annotations

import sys
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

_scale = 1.0


def S(px: float) -> int:
    """Scale a pixel size designed at 96 DPI to the current screen."""
    return max(1, int(round(px * _scale)))


class Palette:
    """Semantic colours. Two variants: dark (default) and light."""
    def __init__(self, dark: bool):
        self.dark = dark
        if dark:
            # Close to the DG-LAB app: near-black panels, warm gold accent.
            self.bg = '#121212'
            self.sidebar = '#0b0b0b'
            self.surface = '#1e1e1e'
            self.surface2 = '#2a2a2a'
            self.surface3 = '#383838'
            self.border = '#2c2c2c'
            self.text = '#ededed'
            self.muted = '#a8a8a8'
            self.faint = '#6e6e6e'
            self.accent = '#f2d27e'
            self.accent_hover = '#ffe29b'
            self.on_accent = '#1b1608'
            self.blue = '#7fb2ff'
            self.success = '#5fd39a'
            self.warning = '#f0b64a'
            self.danger = '#ff6470'
            self.violet = '#c3a6ff'
            self.graph_bg = '#181818'
            self.graph_grid = '#2a2a2a'
        else:
            self.bg = '#f3f2ef'
            self.sidebar = '#e8e6e1'
            self.surface = '#ffffff'
            self.surface2 = '#f4f3f0'
            self.surface3 = '#e7e5df'
            self.border = '#dcd9d2'
            self.text = '#1d1b17'
            self.muted = '#5f5b52'
            self.faint = '#908b80'
            self.accent = '#d9a826'
            self.accent_hover = '#e6b739'
            self.on_accent = '#1d1606'
            self.blue = '#2f6fde'
            self.success = '#1c9a60'
            self.warning = '#b7800a'
            self.danger = '#d63447'
            self.violet = '#7656d8'
            self.graph_bg = '#faf9f6'
            self.graph_grid = '#e6e3dc'

    def blend(self, colour: str, amount: float, base: str | None = None) -> str:
        """Mix ``colour`` into ``base`` (default: surface). Tk has no alpha."""
        base = base or self.surface
        a = [int(colour[i:i + 2], 16) for i in (1, 3, 5)]
        b = [int(base[i:i + 2], 16) for i in (1, 3, 5)]
        return '#' + ''.join(f'{round(x * amount + y * (1 - amount)):02x}' for x, y in zip(a, b))

    # Status colours used by pills, dots and log tags.
    def state(self, kind: str) -> str:
        return {'ok': self.success, 'busy': self.warning, 'warn': self.warning,
                'error': self.danger, 'off': self.faint, 'info': self.blue}.get(kind, self.faint)


C = Palette(dark=True)
MODE_COLOURS = {}


class Fonts:
    base = small = tiny = title = h1 = h2 = mono = bold = display = None


F = Fonts()


def _pick_family(root: tk.Misc, candidates: tuple[str, ...]) -> str:
    available = {name.lower() for name in tkfont.families(root)}
    for name in candidates:
        if name.lower() in available:
            return name
    return tkfont.nametofont('TkDefaultFont').actual('family')


def enable_windows_dpi_awareness() -> None:
    """Crisp text on scaled Windows displays (must run before ``tk.Tk()``)."""
    if sys.platform != 'win32':
        return
    try:
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)  # per-monitor (system) aware
        except Exception:
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def apply_theme(root: tk.Tk, dark: bool = True) -> None:
    global _scale
    C.__init__(dark)  # update in place: other modules hold a reference to C
    MODE_COLOURS.clear()
    MODE_COLOURS.update({'vibration': C.blue, 'beep': C.warning, 'shock': C.danger})
    try:
        _scale = max(1.0, min(3.0, float(root.winfo_fpixels('1i')) / 96.0))
    except Exception:
        _scale = 1.0

    ui = _pick_family(root, ('Segoe UI Variable Text', 'Segoe UI', 'Inter', 'Helvetica Neue',
                             'Cantarell', 'DejaVu Sans', 'Arial'))
    display = _pick_family(root, ('Segoe UI Variable Display', 'Segoe UI Semibold', 'Segoe UI',
                                  'Inter', 'DejaVu Sans', 'Arial'))
    mono = _pick_family(root, ('Cascadia Mono', 'Consolas', 'JetBrains Mono', 'DejaVu Sans Mono',
                               'Courier New'))
    F.base = tkfont.Font(root, family=ui, size=10)
    F.bold = tkfont.Font(root, family=ui, size=10, weight='bold')
    F.small = tkfont.Font(root, family=ui, size=9)
    F.tiny = tkfont.Font(root, family=ui, size=8)
    F.h2 = tkfont.Font(root, family=display, size=11, weight='bold')
    F.h1 = tkfont.Font(root, family=display, size=15, weight='bold')
    F.title = tkfont.Font(root, family=display, size=12, weight='bold')
    F.display = tkfont.Font(root, family=display, size=28, weight='bold')
    F.mono = tkfont.Font(root, family=mono, size=9)
    for name in ('TkDefaultFont', 'TkTextFont', 'TkMenuFont'):
        try:
            tkfont.nametofont(name).configure(family=ui, size=10)
        except Exception:
            pass

    root.configure(bg=C.bg)
    # Combobox drop-down lists are classic Tk listboxes.
    root.option_add('*TCombobox*Listbox.background', C.surface2)
    root.option_add('*TCombobox*Listbox.foreground', C.text)
    root.option_add('*TCombobox*Listbox.selectBackground', C.accent)
    root.option_add('*TCombobox*Listbox.selectForeground', C.on_accent)
    root.option_add('*TCombobox*Listbox.font', F.base)
    root.option_add('*TCombobox*Listbox.borderWidth', 0)

    st = ttk.Style(root)
    st.theme_use('clam')
    pad_btn = (S(12), S(6))
    st.configure('.', background=C.bg, foreground=C.text, fieldbackground=C.surface2,
                 bordercolor=C.border, lightcolor=C.border, darkcolor=C.border,
                 troughcolor=C.surface2, selectbackground=C.accent, selectforeground=C.on_accent,
                 insertcolor=C.text, focuscolor=C.accent, font=F.base, relief='flat')
    st.map('.', foreground=[('disabled', C.faint)])

    # Frames / labels
    st.configure('TFrame', background=C.bg)
    st.configure('Card.TFrame', background=C.surface)
    st.configure('Inset.TFrame', background=C.surface2)
    st.configure('Header.TFrame', background=C.sidebar)
    st.configure('TLabel', background=C.bg, foreground=C.text)
    st.configure('Muted.TLabel', foreground=C.muted)
    st.configure('H1.TLabel', font=F.h1)
    st.configure('Sub.TLabel', foreground=C.muted, font=F.small)
    st.configure('Card.TLabel', background=C.surface, foreground=C.text)
    st.configure('Muted.Card.TLabel', foreground=C.muted)
    st.configure('Small.Card.TLabel', foreground=C.muted, font=F.small)
    st.configure('Faint.Card.TLabel', foreground=C.faint, font=F.small)
    st.configure('H2.Card.TLabel', font=F.h2)
    st.configure('Bold.Card.TLabel', font=F.bold)
    st.configure('Mono.Card.TLabel', font=F.mono, foreground=C.muted)
    st.configure('Error.Card.TLabel', foreground=C.danger, font=F.small)
    st.configure('Ok.Card.TLabel', foreground=C.success, font=F.small)
    st.configure('Warn.Card.TLabel', foreground=C.warning, font=F.small)
    st.configure('Inset.TLabel', background=C.surface2, foreground=C.text)
    st.configure('Muted.Inset.TLabel', foreground=C.muted, font=F.small)
    st.configure('Header.TLabel', background=C.sidebar, foreground=C.text)

    # Buttons
    st.configure('TButton', background=C.surface3, foreground=C.text, bordercolor=C.surface3,
                 lightcolor=C.surface3, darkcolor=C.surface3, padding=pad_btn, anchor='center',
                 focusthickness=0)
    st.map('TButton',
           background=[('disabled', C.surface2), ('pressed', C.border), ('active', C.blend(C.text, .14, C.surface3))],
           bordercolor=[('focus', C.accent)],
           foreground=[('disabled', C.faint)])
    st.configure('Accent.TButton', background=C.accent, foreground=C.on_accent, bordercolor=C.accent,
                 lightcolor=C.accent, darkcolor=C.accent, font=F.bold)
    st.map('Accent.TButton',
           background=[('disabled', C.surface3), ('pressed', C.accent), ('active', C.accent_hover)],
           bordercolor=[('focus', C.text)],
           foreground=[('disabled', C.faint)])
    st.configure('Danger.TButton', foreground=C.danger)
    st.configure('Ghost.TButton', background=C.surface, bordercolor=C.surface, lightcolor=C.surface,
                 darkcolor=C.surface, foreground=C.muted, padding=(S(8), S(4)))
    st.map('Ghost.TButton', background=[('active', C.surface2)], foreground=[('active', C.text)])
    st.configure('Small.TButton', padding=(S(9), S(3)), font=F.small)

    # Inputs
    st.configure('TEntry', fieldbackground=C.surface2, foreground=C.text, bordercolor=C.border,
                 lightcolor=C.surface2, darkcolor=C.surface2, padding=(S(7), S(4)), insertcolor=C.text)
    st.map('TEntry', bordercolor=[('focus', C.accent)], lightcolor=[('focus', C.accent)],
           fieldbackground=[('disabled', C.surface)])
    st.configure('Invalid.TEntry', bordercolor=C.danger, lightcolor=C.danger)
    st.map('Invalid.TEntry', bordercolor=[('focus', C.danger)], lightcolor=[('focus', C.danger)])
    st.configure('TCombobox', fieldbackground=C.surface2, background=C.surface2, foreground=C.text,
                 bordercolor=C.border, lightcolor=C.surface2, darkcolor=C.surface2, arrowcolor=C.muted,
                 padding=(S(7), S(3)), arrowsize=S(12))
    st.map('TCombobox', fieldbackground=[('readonly', C.surface2)], background=[('active', C.surface3)],
           bordercolor=[('focus', C.accent)], foreground=[('readonly', C.text)],
           selectbackground=[('readonly', C.surface2)], selectforeground=[('readonly', C.text)])
    st.configure('TCheckbutton', background=C.surface, foreground=C.text, indicatorbackground=C.surface2,
                 indicatorforeground=C.accent, upperbordercolor=C.border, lowerbordercolor=C.border)
    st.map('TCheckbutton', background=[('active', C.surface)],
           indicatorbackground=[('selected', C.surface2)])

    # Lists, scrollbars, separators, progress
    st.configure('Treeview', background=C.surface2, fieldbackground=C.surface2, foreground=C.text,
                 bordercolor=C.border, lightcolor=C.surface2, darkcolor=C.surface2,
                 rowheight=S(28), font=F.base)
    st.map('Treeview', background=[('selected', C.blend(C.accent, .28, C.surface2))],
           foreground=[('selected', C.text)])
    st.configure('Treeview.Heading', background=C.surface, foreground=C.muted, bordercolor=C.border,
                 lightcolor=C.surface, darkcolor=C.surface, relief='flat', font=F.small,
                 padding=(S(6), S(5)))
    st.map('Treeview.Heading', background=[('active', C.surface2)])
    st.configure('TScrollbar', background=C.surface3, troughcolor=C.bg, bordercolor=C.bg,
                 lightcolor=C.surface3, darkcolor=C.surface3, arrowcolor=C.muted, gripcount=0,
                 arrowsize=S(12))
    st.map('TScrollbar', background=[('active', C.faint)])
    st.configure('Card.Vertical.TScrollbar', troughcolor=C.surface, bordercolor=C.surface)
    st.configure('TSeparator', background=C.border)
    st.configure('Accent.Horizontal.TProgressbar', background=C.accent, troughcolor=C.surface2,
                 bordercolor=C.surface2, lightcolor=C.accent, darkcolor=C.accent, thickness=S(4))
