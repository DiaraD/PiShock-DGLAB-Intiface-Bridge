"""Combine level streams from several control sources into one per output.

Sources are e.g. ``intiface``, ``api:3`` (one per API connection), ``osc`` and
``scene``. The effective level is the highest level any source currently
holds. It is forwarded to the output when it changes, and also when the
source holding the maximum re-sends it: PiShock vibration repeats only while
fresh input arrives, so a stream from one source must keep flowing through.
"""
from __future__ import annotations

from typing import Awaitable, Callable, Hashable


class LevelMixer:
    def __init__(self, forward: Callable[[Hashable, int], Awaitable[None]]):
        self.forward = forward
        self.levels: dict[Hashable, dict[str, int]] = {}
        self.effective: dict[Hashable, int] = {}

    def sources(self, target) -> dict[str, int]:
        return dict(self.levels.get(target, {}))

    async def set(self, target, source: str, level: int) -> None:
        held = self.levels.setdefault(target, {})
        if level > 0:
            held[source] = level
        else:
            held.pop(source, None)
        new = max(held.values(), default=0)
        old = self.effective.get(target, 0)
        self.effective[target] = new
        if new != old or (new > 0 and level == new):
            await self.forward(target, new)

    def drop(self, target, source: str) -> None:
        """Forget a source's level without forwarding anything (session ended)."""
        held = self.levels.get(target, {})
        held.pop(source, None)
        self.effective[target] = max(held.values(), default=0)

    async def release_source(self, source: str) -> None:
        """A source went away (API client disconnected, scene stopped)."""
        for target, held in list(self.levels.items()):
            if source in held:
                await self.set(target, source, 0)
