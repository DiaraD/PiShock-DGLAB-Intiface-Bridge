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
