"""Debt and good-boy points: the Master decides how much, the bridge keeps the count.

Both carry over from one session to the next (``session_ledger.json`` next to the settings). Every change
carries the Master's reason, so the participant can always see why he owes, not only how much. Nothing goes
below zero: a change that would is clamped, and the Master is told.
"""
from __future__ import annotations

import datetime as _dt
import json
from dataclasses import dataclass, field
from pathlib import Path

KINDS = ("debt", "points")
MAX_ENTRIES = 60
MAX_STEP = 100


@dataclass
class Ledger:
    debt: int = 0
    points: int = 0
    entries: list = field(default_factory=list)     # {"when", "kind", "delta", "total", "reason"}
    path: Path | None = None

    @classmethod
    def load(cls, path: Path | None) -> "Ledger":
        ledger = cls(path=path)
        if path is None:
            return ledger
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            ledger.debt = max(0, int(data.get("debt", 0)))
            ledger.points = max(0, int(data.get("points", 0)))
            ledger.entries = [e for e in data.get("entries", []) if isinstance(e, dict)][-MAX_ENTRIES:]
        except (OSError, ValueError, TypeError):
            pass
        return ledger

    def save(self) -> None:
        if self.path is None:
            return
        try:
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
            Path(self.path).write_text(json.dumps({"debt": self.debt, "points": self.points,
                                                   "entries": self.entries[-MAX_ENTRIES:]}, indent=1),
                                       encoding="utf-8")
        except OSError:
            pass

    def total(self, kind: str) -> int:
        return self.debt if kind == "debt" else self.points

    def change(self, kind: str, delta: int, reason: str) -> tuple[int, int, bool]:
        """Apply a change. Returns (old total, new total, clamped)."""
        old = self.total(kind)
        new = old + int(delta)
        clamped = new < 0
        new = max(0, new)
        if kind == "debt":
            self.debt = new
        else:
            self.points = new
        self.entries.append({"when": _dt.datetime.now().strftime("%Y-%m-%d %H:%M"), "kind": kind,
                             "delta": new - old, "total": new, "reason": reason[:120]})
        self.entries = self.entries[-MAX_ENTRIES:]
        self.save()
        return old, new, clamped

    def reset(self) -> None:
        self.debt = self.points = 0
        self.entries = []
        self.save()

    def reasons(self, kind: str, limit: int = 8) -> list[str]:
        """The latest reasons for this kind, newest last: "+2 missed the count (2026-12-20 17:14)"."""
        items = [e for e in self.entries if e.get("kind") == kind][-limit:]
        return [f'{int(e.get("delta", 0)):+d} {e.get("reason") or "(no reason)"} ({e.get("when", "")})'
                for e in items]
