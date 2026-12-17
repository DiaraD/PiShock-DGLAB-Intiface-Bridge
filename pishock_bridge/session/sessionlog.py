"""Session log: one JSON line per event, action and decision.

It is the audit's source of truth and the material for the bridge's context
lines to the Master. Timestamps use perf_counter (Windows monotonic is too
coarse) plus wall-clock time.
"""
from __future__ import annotations

import datetime as _dt
import json
import threading
import time
from collections import deque
from pathlib import Path
from typing import Callable


class SessionLog:
    def __init__(self, path: Path | None, clock: Callable[[], float] = time.perf_counter,
                 keep: int = 400):
        self.path = Path(path) if path else None
        self._clock = clock
        self._lock = threading.Lock()
        self._fh = None
        self.recent: deque[dict] = deque(maxlen=keep)
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._fh = open(self.path, "a", encoding="utf-8")

    def write(self, kind: str, **data) -> dict:
        entry = {"t": round(self._clock(), 4),
                 "wall": _dt.datetime.now().isoformat(timespec="milliseconds"),
                 "kind": kind, **data}
        with self._lock:
            self.recent.append(entry)
            if self._fh is not None and not self._fh.closed:
                self._fh.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
                self._fh.flush()
        return entry

    def since(self, t: float, kinds: set[str] | None = None) -> list[dict]:
        with self._lock:
            return [e for e in self.recent if e["t"] >= t and (kinds is None or e["kind"] in kinds)]

    def close(self) -> None:
        with self._lock:
            if self._fh is not None and not self._fh.closed:
                self._fh.close()
