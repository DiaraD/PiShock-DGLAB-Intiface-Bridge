"""Thread-safe publish/subscribe event bus.

Every event is ``(topic, data)``. Topics are dotted names such as
``pishock.broker``, ``dglab.device-status`` or ``pawprint.button``. A
subscriber is either a plain ``queue.Queue`` (UI thread, headless runner) or
an asyncio queue bound to a loop (API connections), filled thread-safely.
"""
from __future__ import annotations

import asyncio
import queue
import threading


class _AsyncSink:
    def __init__(self, loop: asyncio.AbstractEventLoop, q: asyncio.Queue):
        self.loop, self.q = loop, q

    def put(self, item):
        def push():
            if self.q.full():  # slow client: drop the oldest event, never block publishers
                try:
                    self.q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            self.q.put_nowait(item)
        try:
            self.loop.call_soon_threadsafe(push)
        except RuntimeError:
            pass  # loop closed


class EventBus:
    def __init__(self):
        self._lock = threading.Lock()
        self._subscribers: list = []

    def subscribe(self, sink=None) -> queue.Queue:
        sink = sink if sink is not None else queue.Queue(maxsize=5000)
        with self._lock:
            self._subscribers.append(sink)
        return sink

    def subscribe_async(self, loop: asyncio.AbstractEventLoop, maxsize: int = 1000) -> tuple[asyncio.Queue, object]:
        q: asyncio.Queue = asyncio.Queue(maxsize=maxsize)
        sink = _AsyncSink(loop, q)
        self.subscribe(sink)
        return q, sink

    def unsubscribe(self, sink) -> None:
        with self._lock:
            if sink in self._subscribers:
                self._subscribers.remove(sink)

    def publish(self, topic: str, data=None) -> None:
        with self._lock:
            subscribers = list(self._subscribers)
        for sink in subscribers:
            try:
                sink.put_nowait((topic, data)) if isinstance(sink, queue.Queue) else sink.put((topic, data))
            except queue.Full:
                pass

