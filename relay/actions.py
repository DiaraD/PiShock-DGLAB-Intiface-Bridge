"""What the state machine asks the outside world to do, and what it is told.

StateCore never talks to the bridge, the chat or the speaker itself: it turns
events into actions, and the runtime executes them. That keeps every rule
testable without hardware or a model.
"""
from __future__ import annotations

from dataclasses import dataclass, field


# ------------------------------------------------------------------ events in
@dataclass
class Event:
    kind: str                 # button | frame | sensor | bridge | civet | chat_user | conductor_reply | hotkey
    data: dict = field(default_factory=dict)


# ------------------------------------------------------------------ actions out
@dataclass
class StopAll:
    """All outputs to zero, PiShock STOP. Always executed before anything else."""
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
class Light:
    sensor: str
    color: str
    blink: str | None = None
    speed: str | None = None


@dataclass
class Cue:
    name: str                 # checkin | stop | countdown | click | resume


@dataclass
class Say:
    text: str
    tone: str = "command"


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
