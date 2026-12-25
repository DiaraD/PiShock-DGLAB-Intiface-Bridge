"""Session Display: a large, read-only view of the running session, on a screen of its own.

It mirrors what the bridge already holds (the session snapshot and the microphone level) and drives
nothing: closing it, or never opening it, changes nothing in the session. B1, the safeword, a missed
check-in and a lost button stop everything whether it is open or not.

What it shows, readable at a distance and in dim light:

* the state and what to do now (open, play this game, check-in: press B2, stopped: how to go on);
* the tone as a WORD on its colour (the colour only reinforces the word);
* the Master's current line, verbatim, also when it was too long to be spoken;
* every button and the civet: name, connected or not, held down, and what it does right now;
* the session clock, each output's level, the cuts, the next check-in and the microphone level;
* with the template's ``display`` list: the phase and the last grade.
"""
from __future__ import annotations

import sys
import tkinter as tk
import tkinter.font as tkfont

from .theme import F

TONE_COLOURS = {
    "praise": ("#2fbf71", "#04140b"), "scold": ("#e5484d", "#ffffff"), "command": ("#f5a524", "#1a1000"),
    "tease": ("#f7d046", "#1a1600"), "playful": ("#f7d046", "#1a1600"), "cold": ("#8b8d98", "#0b0b0f"),
    "soft": ("#8e6bd8", "#ffffff"),
    "flat": ("#8b8d98", "#0b0b0f"), "neutral": ("#f2f2f2", "#111111"), "ooc": ("#3b82f6", "#ffffff"),
}
TONE_WORDS = {"ooc": "BRIDGE (OUT OF CHARACTER)"}
BG, PANEL, TEXT, MUTED = "#000000", "#141414", "#ffffff", "#a0a0a0"
ALERT, OK, OFF = "#ffd400", "#2fbf71", "#e5484d"


def list_screens(root: tk.Misc) -> list[tuple[int, int, int, int, bool]]:
    """[(x, y, width, height, primary)], primary first. Windows: every monitor; elsewhere the main screen."""
    screens: list[tuple[int, int, int, int, bool]] = []
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            class RECT(ctypes.Structure):
                _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                            ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

            class MONITORINFO(ctypes.Structure):
                _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", RECT), ("rcWork", RECT),
                            ("dwFlags", wintypes.DWORD)]

            proc_type = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,
                                           ctypes.POINTER(RECT), ctypes.c_void_p)

            def found(handle, _hdc, _rect, _data):
                info = MONITORINFO()
                info.cbSize = ctypes.sizeof(MONITORINFO)
                if ctypes.windll.user32.GetMonitorInfoW(ctypes.c_void_p(handle), ctypes.byref(info)):
                    r = info.rcMonitor
                    screens.append((r.left, r.top, r.right - r.left, r.bottom - r.top, bool(info.dwFlags & 1)))
                return 1
            ctypes.windll.user32.EnumDisplayMonitors(None, None, proc_type(found), None)
        except Exception:
            screens = []
    if not screens:
        screens = [(0, 0, root.winfo_screenwidth(), root.winfo_screenheight(), True)]
    return sorted(screens, key=lambda s: (not s[4], s[0], s[1]))


def screen_choices(root: tk.Misc) -> list[tuple[str, str]]:
    """[(setting value, label)] for the Session page."""
    out = [("auto", "Auto (second screen if there is one)"), ("window", "A window"), ("off", "Off")]
    for i, (_x, _y, w, h, primary) in enumerate(list_screens(root), start=1):
        out.append((str(i), f"Screen {i}, full screen ({w}×{h}{', main' if primary else ''})"))
    return out


def _clock(seconds) -> str:
    seconds = max(0, int(seconds or 0))
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


class SessionDisplay:
    """One Toplevel; ``show(snapshot)`` and ``mic(db)`` update it. Never sends anything to the session."""

    def __init__(self, root: tk.Misc, placement: str = "auto"):
        self.root = root
        self.win = tk.Toplevel(root, bg=BG)
        self.win.title("Session")
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        self.win.bind("<Escape>", lambda e: self.close())
        self.closed = False
        self._flash = False
        family = (F.display.actual("family") if F.display is not None
                  else tkfont.nametofont("TkDefaultFont").actual("family"))
        self.fonts = {k: tkfont.Font(self.win, family=family, size=s, weight=w) for k, s, w in (
            ("huge", 44, "bold"), ("big", 30, "bold"), ("line", 34, "bold"), ("mid", 20, "bold"),
            ("small", 15, "normal"), ("tiny", 12, "normal"))}
        self._build()
        self.place(placement)
        self.win.bind("<Configure>", self._rescale)
        self._tick()

    # ------------------------------------------------------------ layout
    def _label(self, parent, font, fg=TEXT, bg=BG, **kw):
        return tk.Label(parent, text="", font=self.fonts[font], fg=fg, bg=bg, **kw)

    def _build(self):
        w = self.win
        top = tk.Frame(w, bg=BG)
        top.pack(fill="x", padx=24, pady=(18, 6))
        self.state = self._label(top, "big", anchor="w")
        self.state.pack(side="left")
        self.clock = self._label(top, "huge", anchor="e")
        self.clock.pack(side="right")
        self.extra = self._label(w, "small", fg=MUTED, anchor="w")
        self.extra.pack(fill="x", padx=24)
        # what to do now: the biggest panel
        self.todo = tk.Label(w, text="", font=self.fonts["huge"], fg=TEXT, bg=PANEL, justify="center",
                             wraplength=1200, padx=20, pady=18)
        self.todo.pack(fill="x", padx=24, pady=(10, 10))
        # the two lines before the current one, dimmed
        self.older = [self._label(w, "small", fg="#6a6a6a", anchor="w", justify="left", wraplength=1100)
                      for _ in range(2)]
        for label in self.older:
            label.pack(fill="x", padx=(24 + 140, 24))
        # tone badge and the Master's line
        say = tk.Frame(w, bg=BG)
        say.pack(fill="x", padx=24, pady=(4, 4))
        self.badge = tk.Label(say, text="", font=self.fonts["mid"], width=10, padx=12, pady=10)
        self.badge.pack(side="left", anchor="n")
        self.line = tk.Label(say, text="", font=self.fonts["line"], fg=TEXT, bg=BG, justify="left",
                             anchor="w", wraplength=1000)
        self.line.pack(side="left", fill="x", expand=True, padx=(18, 0))
        self.line_note = self._label(w, "tiny", fg=MUTED, anchor="w")
        self.line_note.pack(fill="x", padx=24)
        # buttons
        self.buttons = tk.Frame(w, bg=BG)
        self.buttons.pack(fill="x", padx=24, pady=(8, 6))
        self._button_cells: dict[str, tuple[tk.Frame, tk.Label, tk.Label, tk.Label]] = {}
        tk.Label(w, text="Read-only view: closing it changes nothing. Esc closes it.", font=self.fonts["tiny"],
                 fg="#555555", bg=BG).pack(side="bottom", pady=(0, 6))
        # levels, cuts, check-in, microphone
        bottom = tk.Frame(w, bg=BG)
        bottom.pack(fill="both", expand=True, padx=24, pady=(6, 4))
        self.levels = tk.Canvas(bottom, bg=BG, highlightthickness=0, height=56)
        self.levels.pack(side="left", fill="both", expand=True)
        side = tk.Frame(bottom, bg=BG)
        side.pack(side="right", fill="y", padx=(20, 0))
        self.checkin = self._label(side, "mid", anchor="e")
        self.checkin.pack(anchor="e")
        # the shocker: connected or not, and every pulse with its result, so a zap is never silent
        self.pulse = self._label(side, "mid", anchor="e")
        self.pulse.pack(anchor="e")
        row = tk.Frame(side, bg=BG)
        row.pack(anchor="e", pady=(4, 0))
        self.cuts = self._label(row, "tiny", fg=MUTED, anchor="w")
        self.cuts.pack(side="left", padx=(0, 12))
        self.mic_text = self._label(row, "tiny", fg=MUTED, anchor="e", width=46)    # fixed width: no jumping
        self.mic_text.configure(text="Microphone")
        self.mic_text.pack(side="left", padx=(0, 6))
        self.mic_bar = tk.Canvas(row, bg=PANEL, highlightthickness=0, width=120, height=14)
        self.mic_bar.pack(side="left")
        # what the microphone heard, and what it was used for: a mishearing shows at once
        self.heard = self._label(side, "small", fg=MUTED, anchor="e", justify="right", wraplength=520)
        self.heard.pack(anchor="e", pady=(4, 0))

    def place(self, placement: str) -> None:
        """auto: full screen on a second screen if there is one, else a window; N: full screen on screen N."""
        screens = list_screens(self.root)
        index = None
        if placement == "auto" and len(screens) > 1:
            index = 1
        elif placement.isdigit() and 1 <= int(placement) <= len(screens):
            index = int(placement) - 1
        if index is None:
            self.win.overrideredirect(False)
            self.win.geometry("1100x760")
            return
        x, y, width, height, _primary = screens[index]
        self.win.overrideredirect(True)            # borderless, exactly covering that screen
        self.win.geometry(f"{width}x{height}+{x}+{y}")

    def _rescale(self, event=None):
        if event is not None and event.widget is not self.win:
            return
        width, height = max(600, self.win.winfo_width()), max(400, self.win.winfo_height())
        k = min(width / 1280, height / 800)
        for name, size in (("huge", 44), ("big", 30), ("line", 34), ("mid", 20), ("small", 15), ("tiny", 12)):
            self.fonts[name].configure(size=max(9, int(size * k)))
        self.todo.configure(wraplength=width - 100)
        self.line.configure(wraplength=width - 360)
        for label in self.older:
            label.configure(wraplength=width - 220)

    # ------------------------------------------------------------ updates
    def show(self, snap: dict) -> None:
        if self.closed:
            return
        self.snap = snap
        state = snap.get("state", "NONE")
        phase = snap.get("phase") or ""
        self.state.configure(text={"SETUP": "GET READY", "RUNNING": "RUNNING", "PAUSED": "PAUSED",
                                   "STOPPED": "STOPPED", "ENDED": "ENDED"}.get(state, "NO SESSION"),
                             fg={"STOPPED": OFF, "PAUSED": ALERT, "RUNNING": OK}.get(state, TEXT))
        self.clock.configure(text=_clock(snap.get("session_s")))
        extras = []
        if "phase" in (snap.get("display") or []) and phase:
            extras.append(phase)
        if "grade" in (snap.get("display") or []) and snap.get("results"):
            last = snap["results"][-1]
            extras.append("last: " + (f"{last.get('game')} {last.get('grade', '')}" if last.get("game")
                                      else f"{last.get('what', '')} {last.get('result', '')}"))
        ledger = snap.get("ledger")
        if ledger:
            extras.append(f"Debt {ledger['debt']}/{ledger['debt_threshold']}   ·   Points "
                          f"{ledger['points']}/{ledger['points_threshold']}")
        if snap.get("round"):
            extras.append(f"{str(snap['round']).upper()} ROUND")
        if snap.get("patterns"):
            extras.append("Pattern: " + ", ".join(f"{k} {v}" for k, v in snap["patterns"].items()))
        self.extra.configure(text="   ·   ".join(extras))
        todo = self._what_to_do(snap)
        # three or more lines (game, instruction, counter) in the smaller size, so the rest still fits
        self.todo.configure(text=todo, font=self.fonts["huge" if todo.count("\n") < 2 else "big"],
                            **self._todo_colours(snap))
        line = snap.get("line") or {}
        tone = (line.get("tone") or snap.get("tone") or "neutral") if line else (snap.get("tone") or "neutral")
        bg, fg = TONE_COLOURS.get(tone, TONE_COLOURS["neutral"])
        self.badge.configure(text=TONE_WORDS.get(tone, tone.upper()), bg=bg, fg=fg)
        self.line.configure(text=line.get("text", "") if line else "")
        self.line_note.configure(text=f"({line['note']})" if line and line.get("note") else
                                 ("" if not line or line.get("spoken", True) else "(shown here only)"))
        earlier = [l for l in (snap.get("lines") or [])][:-1][-2:]
        earlier = [None] * (2 - len(earlier)) + earlier
        for label, old in zip(self.older, earlier):
            label.configure(text="" if old is None else f"{TONE_WORDS.get(old.get('tone'), str(old.get('tone', '')).upper())}:"
                                                         f"  {old.get('text', '')}")
        self._show_buttons(snap.get("buttons") or [])
        self._show_levels(snap.get("levels") or {}, set(snap.get("offline") or ()))
        self._show_pulse(snap.get("pulse"))
        cuts = snap.get("cuts") or 0
        self.cuts.configure(text=f"Cuts: {cuts}")
        heard = snap.get("heard")
        self.heard.configure(text=f'Heard: "{heard["text"]}"  →  {heard["how"]}' if heard else
                             ("" if snap.get("mic_confirmed") else "Microphone not confirmed: answer on B2"))
        if snap.get("checkin_open"):
            self.checkin.configure(text="CHECK-IN: PRESS B2", fg=ALERT)
        elif snap.get("next_checkin_s") is not None:
            self.checkin.configure(text=f"Next check-in {_clock(snap['next_checkin_s'])}", fg=MUTED)
        else:
            self.checkin.configure(text="", fg=MUTED)

    def _what_to_do(self, snap: dict) -> str:
        state = snap.get("state")
        if state == "STOPPED":
            why = snap.get("stop_reason") or "stopped"
            return (f"STOPPED ({why}). Everything is off.\nTo go on: type 3 words or more with \"continue\"\n"
                    f"(you get a pause first). To finish: type \"end\".")
        if state == "PAUSED":
            return ("PAUSED. Everything is off.\nTo go on: hold B2 for 2 seconds,\nor say \"continue\" and press B2.")
        if state == "ENDED":
            return "Session ended. Everything is off."
        if state == "SETUP":
            if snap.get("mic_confirmed"):
                return "Microphone OK.\nGet into position. Press B2 when you are ready, and the session opens."
            return ("Get into position.\nSay \"ready\" to check the microphone.\n"
                    "Press B2 when you are ready, and the session opens.")
        if snap.get("checkin_open"):
            return "CHECK-IN\nPress B2 now."
        if snap.get("wish"):
            pressed = snap.get("yesno_presses") or 0
            items = "\n".join(f"{i}. {w}" for i, w in enumerate(snap["wish"], 1))
            return ("PRAISE ROUND: MAKE A WISH\n" + items + "\nPress B2 that many times, or say the number"
                    + (f"   (pressed {pressed})" if pressed else ""))
        if snap.get("yesno"):
            pressed = snap.get("yesno_presses") or 0
            return (f"QUESTION: {snap['question_open']}\nB2 once = YES, twice = NO"
                    + (f"\npressed {pressed}" if pressed else ""))
        if snap.get("question_open"):
            return f"QUESTION: {snap['question_open']}\nAnswer aloud, or type it."
        title = snap.get("title")
        if title:
            return "\n".join(x for x in (f"NEXT: {title.get('name', '')}   ({_clock(title.get('seconds'))})",
                                          title.get("describe") or "", "PRESS B2 WHEN READY") if x)
        card = snap.get("card")
        if card and card.get("state") != "game":
            if card.get("state") == "done":
                result = card.get("result") or {}
                return "\n".join(x for x in (f"CARD: {str(result.get('result', '')).upper()}",
                                              result.get("why") or "") if x)
            left = card.get("left_s")
            head = "CARD" + (f"   {_clock(left)} left" if left is not None else "")
            tail = "PRESS B2 WHEN READY" if card.get("state") == "ready" else (card.get("progress") or "").upper()
            return "\n".join(x for x in (head, card.get("text") or "", card.get("rule") or "", tail) if x)
        if snap.get("game"):
            left = snap.get("game_left_s")
            head = f"{snap['game']}" + (f"   {_clock(left)} left" if left is not None and left >= 0 else "")
            progress = snap.get("game_progress") or ""
            card_text = (card or {}).get("text") if (card or {}).get("state") == "game" else ""
            return "\n".join(x for x in (head, snap.get("game_describe") or "", card_text, progress.upper()) if x)
        if state == "RUNNING":
            nxt = snap.get("next_game")
            return "Wait for the next game." + (f"\nNext: {nxt}" if nxt else "")
        return "No session."

    def _todo_colours(self, snap: dict) -> dict:
        state = snap.get("state")
        if snap.get("checkin_open") or state == "PAUSED":
            hot = self._flash
            return {"bg": ALERT if hot else "#3a3000", "fg": "#000000" if hot else ALERT}
        if state == "STOPPED":
            return {"bg": "#3a0b0d", "fg": TEXT}
        if snap.get("question_open"):
            return {"bg": "#0b2a4a", "fg": TEXT}
        if (snap.get("card") or {}).get("state") == "ready" or snap.get("title"):
            hot = self._flash
            return {"bg": ALERT if hot else "#3a3000", "fg": "#000000" if hot else ALERT}
        return {"bg": PANEL, "fg": TEXT}

    def _show_buttons(self, buttons: list[dict]) -> None:
        labels = [b["label"] for b in buttons]
        for label in list(self._button_cells):
            if label not in labels:
                self._button_cells.pop(label)[0].destroy()
        for b in buttons:
            cell = self._button_cells.get(b["label"])
            if cell is None:
                frame = tk.Frame(self.buttons, bg=PANEL, padx=14, pady=10)
                frame.pack(side="left", fill="both", expand=True, padx=(0, 10))
                head = tk.Label(frame, font=self.fonts["mid"], bg=PANEL, fg=TEXT, anchor="w")
                head.pack(fill="x")
                role = tk.Label(frame, font=self.fonts["small"], bg=PANEL, fg=TEXT, anchor="w", justify="left",
                                wraplength=260)
                role.pack(fill="x")
                status = tk.Label(frame, font=self.fonts["tiny"], bg=PANEL, fg=MUTED, anchor="w")
                status.pack(fill="x")
                cell = self._button_cells[b["label"]] = (frame, head, role, status)
            frame, head, role, status = cell
            ago = b.get("pressed_ago")
            hot = b.get("held") or (ago is not None and ago < 0.4)     # a quick tap shows too
            urgent = b.get("role", "").startswith(("PRESS NOW", "PULL"))
            bg = "#ffffff" if hot else ("#3a3000" if urgent else PANEL)
            fg = "#000000" if hot else (ALERT if urgent else TEXT)
            name = "civet" if b["label"] == "civet" else b["label"]
            for widget in (frame, head, role, status):
                widget.configure(bg=bg)
            head.configure(text=f"{name}  {b.get('name', '')}", fg=fg)
            role.configure(text=b.get("role", ""), fg=fg)
            status.configure(text=("HELD DOWN" if b.get("held") else "PRESSED" if hot else "") or ("connected" if b.get("connected")
                                                                   else "NOT CONNECTED"),
                             fg="#000000" if hot else (MUTED if b.get("connected") else OFF))

    def _show_pulse(self, pulse: dict | None) -> None:
        if not pulse:
            self.pulse.configure(text="", fg=MUTED)
            return
        name = str(pulse.get("name", "shock")).upper()
        last = pulse.get("last")
        if not pulse.get("connected"):
            text, fg = f"{name}: NOT CONNECTED", OFF
        elif last is None:
            text, fg = f"{name}: ready", MUTED
        else:
            result = str(last.get("result", ""))
            text = f"{name}: {last.get('intensity')} % {last.get('seconds', 0):g} s, {last.get('ago_s', 0)} s ago, {result}"
            fg = OFF if result.startswith("failed") else (ALERT if (last.get("ago_s") or 0) < 4 else MUTED)
        if not pulse.get("connected") and last is not None and str(last.get("result", "")).startswith("failed") \
                and (last.get("ago_s") or 0) < 30:
            text += f"  (last pulse {last.get('intensity')} %: {last['result']})"
        self.pulse.configure(text=text, fg=fg)

    def _show_levels(self, levels: dict, offline: set = frozenset()) -> None:
        """Every output side by side: name and percent above a bar. One row, whatever their number."""
        c = self.levels
        c.delete("all")
        width = max(200, c.winfo_width())
        c.configure(height=56)
        if not levels:
            return
        cell = width / len(levels)
        for i, (name, level) in enumerate(levels.items()):
            x0, x1 = i * cell, (i + 1) * cell - 16
            c.create_text(x0, 12, text=name, fill=TEXT, anchor="w", font=self.fonts["small"])
            c.create_text(x1, 12, text="NOT CONNECTED" if name in offline else f"{level} %",
                          fill=OFF if name in offline else TEXT, anchor="e", font=self.fonts["small"])
            c.create_rectangle(x0, 30, x1, 48, fill=PANEL, outline="")
            c.create_rectangle(x0, 30, x0 + (x1 - x0) * max(0, min(100, level)) / 100, 48, fill="#f2d27e",
                               outline="")

    def mic(self, db: float, muted: bool = False) -> None:
        if self.closed:
            return
        c = self.mic_bar
        c.delete("all")
        width = int(c.cget("width"))
        share = max(0.0, min(1.0, (float(db) + 70) / 70))
        c.create_rectangle(0, 0, width * share, 14, fill="#555555" if muted else OK, outline="")
        self.mic_text.configure(text=f"Microphone {db:.0f} dB" + (" (muted while the bridge speaks)" if muted else ""))

    def _tick(self):
        if self.closed:
            return
        self._flash = not self._flash
        snap = getattr(self, "snap", None)
        if snap is not None:
            self.todo.configure(**self._todo_colours(snap))
        self.win.after(500, self._tick)

    def close(self) -> None:
        self.closed = True
        try:
            self.win.destroy()
        except tk.TclError:
            pass
