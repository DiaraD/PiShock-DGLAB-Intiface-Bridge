"""The Master's side: something that answers a context line with a reply.

``FakeConductor`` answers from a script (canned replies, a delay, or silence)
so every rule and default can be tested without a model. The Open WebUI
conductor is in chat.py.
"""
from __future__ import annotations

import asyncio
from typing import Callable, Protocol


class Conductor(Protocol):
    async def start(self) -> None: ...
    async def decide(self, line: str) -> str | None: ...
    async def poll(self) -> list[tuple[str, str]]: ...     # [("user"|"assistant", text)] new since last poll
    async def post(self, text: str) -> None: ...            # a bridge line in the chat, no model reply
    async def close(self) -> None: ...


class FakeConductor:
    """Canned replies. ``replies`` maps a decision kind (or "*") to a reply,
    or is a callable(line) -> reply. ``delay`` simulates model latency;
    ``None`` as a reply simulates silence."""
    def __init__(self, replies: dict[str, str | None] | Callable[[str], str | None] | None = None,
                 delay: float = 0.0):
        self.replies = replies or {}
        self.delay = delay
        self.lines: list[str] = []
        self.typed: list[str] = []          # what the participant "types" into the chat
        self.posts: list[str] = []

    async def start(self) -> None:
        return None

    def url(self) -> str | None:
        return None

    async def decide(self, line: str) -> str | None:
        self.lines.append(line)
        if self.delay:
            await asyncio.sleep(self.delay)
        if callable(self.replies):
            return self.replies(line)
        first = line.splitlines()[0] if line else ""
        kind = first.split("request=", 1)[1].split()[-1] if "request=" in first else "*"
        return self.replies.get(kind, self.replies.get("*"))

    async def poll(self) -> list[tuple[str, str]]:
        typed, self.typed = self.typed, []
        return [("user", t) for t in typed]

    async def post(self, text: str) -> None:
        self.posts.append(text)

    async def close(self) -> None:
        return None


# ------------------------------------------------------------------ dry run: a scripted Master
DRY_RUN_SCRIPT = {
    "brief": ['prelude:"Truth now."\nprepare:command "Begin."\nprepare:praise "Good. That\'s the one."\nprepare:scold "That\'s a miss."\n'
              'prepare:tease "Almost."\nprepare:neutral "Check-in. Press two."'],
    # The newest parts come first, so a dry run reaches them within a few minutes: a yes/no question at the
    # opening, a "still" card after the first game, a "hold" card after the third.
    "phase": ['tone:command | level:estim=10 | speak "Welcome. First a question." | ask:yesno "Are you ready to begin?"',
              'tone:neutral | level:hold | speak "Next part."'],
    "game_done": ['tone:command | card:"Hands flat on your thighs. Stay still." | check:still=B2,20',
                  'tone:praise | level:vibe=+5 | speak "Good. That\'s the one."',
                  'tone:command | card:"Hold the button down for me." | check:hold=B2,10',
                  'tone:scold | device:pulse | speak "That\'s a miss."',
                  'tone:neutral | ask:yesno "Did that card feel fair?"',
                  'tone:tease | countdown:3 | speak "Again. Almost."',
                  'tone:cold | level:down | next:Zero | speak "Next."',
                  'tone:playful | metronome:off | tts "You are doing well, and I can tell you are thinking about it."'],
    "truth": ['judge:pass "You said so." | tone:praise | speak "Thank you for telling me."'],
    "card_done": ['tone:neutral | level:hold | speak "That card is over."'],
    "checkin_answered": ['tone:neutral | speak "Thank you. Carry on."'],
    "stop": ['tone:neutral | speak "I am here. Take your time."'],
    "resume": ['tone:command | level:hold | speak "From zero. Slowly."'],
    "update": ["", 'tone:tease | speak "I am watching."', ""],
}


class ScriptedConductor:
    """A canned Master for dry runs: no Open WebUI, replies from a script after a pretend thinking time.

    It answers every decision by its kind, cycling through the script's lines, and exercises the grammar
    (named levels, pulse, countdown, metronome, every tone, tts and speak, prepare). With ``late_every`` = n,
    every n-th answer arrives after the decision timeout, to show the "too late" path. Its screen is the
    Session page: what the bridge posts and what is typed there."""

    def __init__(self, script: dict | None = None, latency_s: float = 3.0, late_every: int = 0,
                 late_s: float = 12.0):
        self.script = {k: list(v) for k, v in (script or DRY_RUN_SCRIPT).items()}
        self.latency_s = latency_s
        self.late_every = late_every
        self.late_s = late_s
        self.counts: dict[str, int] = {}
        self.answers = 0
        self.posts: list[str] = []
        self.asked: list[str] = []
        self.typed: list[str] = []
        self.last_latency = None
        self.notes: list[str] = []

    @staticmethod
    def kind_of(line: str) -> str:
        if "SESSION BRIEF" in line:
            return "brief"
        first = line.splitlines()[0] if line else ""
        if "request=" not in first:
            return "update"
        return first.split()[-1]          # the context line ends with "request=<what> <kind>"

    async def start(self) -> None:
        return None

    def url(self) -> str | None:
        return None

    async def decide(self, line: str) -> str | None:
        self.asked.append(line)
        kind = self.kind_of(line)
        replies = self.script.get(kind) or [""]
        reply = replies[self.counts.get(kind, 0) % len(replies)]
        self.counts[kind] = self.counts.get(kind, 0) + 1
        self.answers += 1
        delay = self.late_s if self.late_every and self.answers % self.late_every == 0 else self.latency_s
        await asyncio.sleep(delay)
        self.last_latency = delay
        return reply or None

    async def post(self, text: str) -> None:
        self.posts.append(text)

    async def poll(self) -> list[tuple[str, str]]:
        items = [("user", t) for t in self.typed]
        self.typed.clear()
        return items

    async def close(self) -> None:
        return None
