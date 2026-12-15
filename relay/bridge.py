"""Bridge side of the relay.

``BridgeClient`` is what the runtime needs from the bridge. ``MockBridge``
records every command and lets tests (and dry runs) inject sensor events.
The real WebSocket client for the v0.5.0 hub is build step 3.
"""
from __future__ import annotations

import asyncio
from typing import Protocol

from .actions import Event


class BridgeClient(Protocol):
    events: "asyncio.Queue[Event]"

    async def connect(self) -> None: ...
    async def stop_all(self, reason: str) -> None: ...
    async def set_level(self, output: str, level: int) -> None: ...
    async def pulse(self, output: str, intensity: int, seconds: float) -> None: ...
    async def light(self, sensor: str, color: str, blink: str | None, speed: str | None) -> None: ...
    async def close(self) -> None: ...


class MockBridge:
    """Stand-in bridge: records commands; ``inject`` feeds events to the relay."""
    def __init__(self):
        self.events: asyncio.Queue[Event] = asyncio.Queue()
        self.commands: list[tuple] = []
        self.connected = False

    async def connect(self) -> None:
        self.connected = True
        await self.events.put(Event("bridge", {"connected": True}))

    async def stop_all(self, reason: str) -> None:
        self.commands.append(("stop_all", reason))

    async def set_level(self, output: str, level: int) -> None:
        self.commands.append(("set_level", output, level))

    async def pulse(self, output: str, intensity: int, seconds: float) -> None:
        self.commands.append(("pulse", output, intensity, seconds))

    async def light(self, sensor: str, color: str, blink: str | None = None, speed: str | None = None) -> None:
        self.commands.append(("light", sensor, color, blink, speed))

    async def close(self) -> None:
        self.connected = False

    def inject(self, kind: str, **data) -> None:
        self.events.put_nowait(Event(kind, data))
