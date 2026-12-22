"""What the state machine asks the outside world to do, and what it is told.

StateCore never talks to the devices, the chat or the speaker itself: it turns
events into actions, and the runner executes them. That keeps every rule
testable without hardware or a model.
"""
from __future__ import annotations

from dataclasses import dataclass, field


# ------------------------------------------------------------------ events in
@dataclass
class Event:
    kind: str                 # button | frame | sensor | bridge | civet | chat_user | conductor_reply | hotkey
                              # | heard | heard_word | level
    data: dict = field(default_factory=dict)


# ------------------------------------------------------------------ actions out
@dataclass
class StopAll:
    """All outputs to zero, PiShock STOP, audio silenced. Always executed before anything else."""
    reason: str


@dataclass
class SetLevel:
    output: str
    level: int                # percent, already clamped to the ceiling


@dataclass
class Pulse:
    output: str
    intensity: int            # percent, already clamped
    seconds: float


@dataclass
class Pattern:
    """An e-stim (DG-LAB) channel's pattern: a library key, an audio file, or both None (back to saved)."""
    output: str
    key: str | None = None
    audio: str | None = None
    label: str = ""


@dataclass
class Light:
    sensor: str
    color: str
    blink: str | None = None
    speed: str | None = None


@dataclass
class Cue:
    name: str                 # checkin | stop | count | tick | resume


@dataclass
class Say:
    text: str
    tone: str = "command"
    ooc: bool = False         # the bridge's own out-of-character line (spoken in every state)
    tag: str = ""             # "title": the rules on a title card, skipped once B2 says ready


@dataclass
class Metronome:
    bpm: float                # 0 = off
    seconds: float = 0.0


@dataclass
class Countdown:
    start: int


@dataclass
class SkipSpeech:
    """Drop the lines with this tag that are still playing or waiting (nothing else is touched)."""
    tag: str


@dataclass
class Prepare:
    lines: list               # [(tone, text)]: made ahead of time, silent


@dataclass
class Voice:
    name: str


@dataclass
class GameNote:
    """A game starts: its rules go on screen."""
    name: str
    describe: str
    seconds: float


@dataclass
class Post:
    """A line in the session chat (relay voice, not the Master)."""
    text: str


@dataclass
class AskConductor:
    decision_id: int
    kind: str
    line: str


@dataclass
class Alert:
    """Notify a person outside the session (only if configured)."""
    text: str
