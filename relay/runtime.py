"""The relay's event loop: bridge events, chat messages and the clock in;
bridge commands, speech, chat lines and Master requests out.

StopAll is always executed first in a batch, before anything that could
wait on the network. The Master is called in the background; its reply comes
back as an event, and StateCore decides whether it still applies.
"""
from __future__ import annotations

import asyncio
import json
import time
import urllib.request
from typing import Callable

from .actions import (Alert, AskConductor, Cue, Event, Light, Post, Pulse, Say, SetLevel, StopAll)
from .config import RelayConfig
from .core import State, StateCore
from .sessionlog import SessionLog

TICK_S = 0.05


class NullSpeaker:
    def __init__(self, log: SessionLog):
        self.log = log

    async def say(self, text: str, tone: str) -> None:
        self.log.write("say", text=text, tone=tone)

    async def cue(self, name: str) -> None:
        self.log.write("cue", name=name)


def _post_alert(url: str, text: str) -> None:
    request = urllib.request.Request(url, data=text.encode("utf-8"), method="POST",
                                     headers={"Content-Type": "text/plain; charset=utf-8"})
    urllib.request.urlopen(request, timeout=10).read()


class Relay:
    def __init__(self, cfg: RelayConfig, bridge, conductor, speaker=None, log: SessionLog | None = None,
                 clock: Callable[[], float] = time.perf_counter, rng=None):
        self.cfg = cfg
        self.log = log or SessionLog(None, clock)
        self.core = StateCore(cfg, self.log, clock, rng)
        self.bridge = bridge
        self.conductor = conductor
        self.speaker = speaker or NullSpeaker(self.log)
        self._tasks: set[asyncio.Task] = set()
        self._stop = asyncio.Event()

    # ------------------------------------------------------------ execution
    async def _safe(self, what: str, coro) -> None:
        try:
            await coro
        except Exception as exc:
            self.log.write("error", where=what, error=f"{type(exc).__name__}: {str(exc)[:300]}")

    async def execute(self, actions: list) -> None:
        stops = [a for a in actions if isinstance(a, StopAll)]
        for action in stops:
            self.log.write("action", action="stop_all", reason=action.reason)
            await self._safe("stop_all", self.bridge.stop_all(action.reason))
        for action in actions:
            if isinstance(action, StopAll):
                continue
            self.log.write("action", action=type(action).__name__, detail=dict(vars(action)))
            if isinstance(action, SetLevel):
                await self._safe("set_level", self.bridge.set_level(action.output, action.level))
            elif isinstance(action, Pulse):
                await self._safe("pulse", self.bridge.pulse(action.output, action.intensity, action.seconds))
            elif isinstance(action, Light):
                await self._safe("light", self.bridge.light(action.sensor, action.color, action.blink, action.speed))
            elif isinstance(action, Say):
                self._spawn(self.speaker.say(action.text, action.tone))
            elif isinstance(action, Cue):
                self._spawn(self.speaker.cue(action.name))
            elif isinstance(action, Post):
                self._spawn(self._safe("post", self.conductor.post(action.text)))
            elif isinstance(action, AskConductor):
                self._spawn(self._ask(action))
            elif isinstance(action, Alert) and self.cfg.alert_url:
                self._spawn(self._safe("alert", asyncio.to_thread(_post_alert, self.cfg.alert_url, action.text)))

    def _spawn(self, coro) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _ask(self, ask: AskConductor) -> None:
        try:
            reply = await asyncio.wait_for(self.conductor.decide(ask.line),
                                           timeout=self.cfg.decision_timeout_s + 5)
        except Exception as exc:
            self.log.write("conductor_error", decision=ask.decision_id, error=f"{type(exc).__name__}: {exc}"[:300])
            return
        if reply is not None:
            await self.feed(Event("conductor_reply", {"decision_id": ask.decision_id, "text": reply}))

    async def feed(self, event: Event) -> None:
        try:
            await self.execute(self.core.handle(event))
        except Exception as exc:
            await self._fail_safe(f"{event.kind}: {type(exc).__name__}: {exc}")

    async def _fail_safe(self, what: str) -> None:
        """A bug must never leave outputs running: stop everything, then keep going."""
        self.log.write("internal_error", error=what[:500])
        await self._safe("stop_all", self.bridge.stop_all("relay internal error"))
        try:
            actions = self.core.stop("relay internal error")
            await self.execute([a for a in actions if not isinstance(a, StopAll)])
        except Exception as exc:
            self.log.write("internal_error", error=f"fail-safe: {type(exc).__name__}: {exc}"[:500])

    # ------------------------------------------------------------ loops
    async def _bridge_loop(self) -> None:
        while not self._stop.is_set():
            event = await self.bridge.events.get()
            await self.feed(event)

    async def _tick_loop(self) -> None:
        while not self._stop.is_set():
            try:
                await self.execute(self.core.tick())
            except Exception as exc:
                await self._fail_safe(f"tick: {type(exc).__name__}: {exc}")
            if self.core.state is State.ENDED:
                self._stop.set()
            await asyncio.sleep(TICK_S)

    async def _chat_loop(self) -> None:
        while not self._stop.is_set():
            try:
                items = await self.conductor.poll()
            except Exception as exc:
                self.log.write("chat_error", error=f"{type(exc).__name__}: {exc}"[:300])
                items = []
            for role, text in items:
                if role == "user":
                    await self.feed(Event("chat_user", {"text": text}))
                elif role == "assistant":
                    await self.feed(Event("conductor_reply", {"decision_id": None, "text": text}))
            await asyncio.sleep(self.cfg.chat_poll_s)

    async def run(self, duration: float | None = None) -> None:
        await self.bridge.connect()
        await self.conductor.start()
        await self.execute([Post("[relay] Session ready. Type a message (or use the open hotkey) to begin.")])
        loops = [asyncio.create_task(c) for c in (self._bridge_loop(), self._tick_loop(), self._chat_loop())]
        try:
            if duration is None:
                await self._stop.wait()
            else:
                await asyncio.wait_for(self._stop.wait(), timeout=duration)
        except asyncio.TimeoutError:
            pass
        finally:
            self._stop.set()
            for task in loops:
                task.cancel()
            await asyncio.gather(*loops, return_exceptions=True)
            if self.core.state is not State.ENDED:
                await self.execute(self.core.end("relay closed"))
            if self._tasks:   # let the last chat lines and speech go out
                await asyncio.wait(list(self._tasks), timeout=1.0)
            for task in list(self._tasks):
                task.cancel()
            await asyncio.gather(*self._tasks, return_exceptions=True)
            await self._safe("bridge close", self.bridge.close())
            await self._safe("conductor close", self.conductor.close())

    def request_stop(self) -> None:
        self._stop.set()
