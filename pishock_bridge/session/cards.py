"""Cards: the Master's own tasks, and the checks the bridge measures them with.

    card:"Hands flat on your thighs. Don't move."          a card the Master writes (shown and spoken)
    check:still=B2,30                                       measured by the bridge: no B2 press for 30 s
    check:hold=B2,20     hold B2 down for 20 s (start within 10 s)
    check:count=B2,6,30  press B2 6 times within 30 s
    check:quiet=30       nothing heard, and no loud sound, for 30 s        (needs the microphone)
    check:words=hold,3,60  say "hold" 3 times within 60 s                  (needs the microphone)
    check:motion=B3,30   B3 (or B4) not pulled for 30 s

A card with text waits for B2 ("ready") before its check starts, at most ``card_ready_s``; a check without a
card starts once the reply's spoken line has played. A card without a check is not measured: the Master
scores it with judge:pass|miss "reason", from the participant's answer to ask:yesno. A measured result
stands: judge: never overrides it.

Times are the session clock (seconds). Nothing here does I/O: StateCore feeds it events and the clock.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

CHECK_KINDS = ("still", "hold", "count", "quiet", "words", "motion")
NEEDS_MIC = ("quiet", "words")
MAX_CHECK_S = 120.0
HOLD_START_S = 10.0          # hold: the press must begin within this
QUIET_DB = -40.0             # quiet: louder than this ...
QUIET_MAX_LOUD_S = 2.0       # ... for this long in all is a miss
_BUTTON = re.compile(r"^b[1-4]$", re.I)
_WORD = re.compile(r"^[a-z']{2,20}$")


@dataclass
class CheckSpec:
    kind: str
    raw: str
    seconds: float
    label: str = ""          # still/hold/count: B2 (or B3/B4); motion: B3/B4; words: the word
    target: int = 0          # hold: seconds; count: presses; words: times

    def rule(self) -> str:
        """The bridge's own spoken instruction: fixed wording, so the rule is never in doubt."""
        b = self.label.upper()
        if self.kind == "still":
            return f"Don't press {b} for {self.seconds:g} seconds."
        if self.kind == "hold":
            return f"Hold {b} down for {self.target} seconds."
        if self.kind == "count":
            return f"Press {b} {self.target} times within {self.seconds:g} seconds."
        if self.kind == "quiet":
            return f"Stay quiet for {self.seconds:g} seconds."
        if self.kind == "words":
            return f"Say {self.label} {self.target} times within {self.seconds:g} seconds."
        return f"Don't pull {b} for {self.seconds:g} seconds."


def parse_check(value: str) -> CheckSpec | None:
    """'still=B2,30' -> CheckSpec, or None if it isn't a valid check."""
    kind, _, args = value.strip().lower().partition("=")
    parts = [p.strip() for p in args.split(",") if p.strip()] if args else []
    raw = f"{kind}={args}" if args else kind

    def number(text, low, high, whole=True):
        try:
            n = int(text) if whole else float(text)
        except ValueError:
            return None
        return n if low <= n <= high else None

    if kind in ("still", "motion") and len(parts) == 2 and _BUTTON.match(parts[0]):
        if kind == "motion" and parts[0] not in ("b3", "b4"):
            return None
        if kind == "still" and parts[0] == "b1":
            return None
        seconds = number(parts[1], 5, MAX_CHECK_S, whole=False)
        return CheckSpec(kind, raw, seconds, parts[0].upper()) if seconds else None
    if kind == "hold" and len(parts) == 2 and _BUTTON.match(parts[0]) and parts[0] != "b1":
        target = number(parts[1], 3, int(MAX_CHECK_S - HOLD_START_S))
        return CheckSpec(kind, raw, HOLD_START_S + target, parts[0].upper(), target) if target else None
    if kind == "count" and len(parts) == 3 and _BUTTON.match(parts[0]) and parts[0] != "b1":
        target, seconds = number(parts[1], 1, 50), number(parts[2], 5, MAX_CHECK_S, whole=False)
        return CheckSpec(kind, raw, seconds, parts[0].upper(), target) if target and seconds else None
    if kind == "quiet" and len(parts) == 1:
        seconds = number(parts[0], 5, MAX_CHECK_S, whole=False)
        return CheckSpec(kind, raw, seconds) if seconds else None
    if kind == "words" and len(parts) == 3 and _WORD.match(parts[0]):
        target, seconds = number(parts[1], 1, 20), number(parts[2], 5, MAX_CHECK_S, whole=False)
        return CheckSpec(kind, raw, seconds, parts[0], target) if target and seconds else None
    return None


class CheckRun:
    """One running check. It ends early as soon as the result is certain (a press during still, the
    target reached), so a lost check never runs on for nothing."""

    def __init__(self, spec: CheckSpec, starts_at: float, held: bool = False):
        self.spec = spec
        self.starts_at = starts_at
        self.ends_at = starts_at + spec.seconds
        self.count = 0
        self.hold_from: float | None = starts_at if (spec.kind == "hold" and held) else None
        self.loud_s = 0.0
        self._level_t: float | None = None
        self.result: dict | None = None

    def live(self, now: float) -> bool:
        return self.result is None and now >= self.starts_at

    def _done(self, now: float, passed: bool, why: str) -> dict:
        self.result = {"check": self.spec.raw, "result": "pass" if passed else "miss", "why": why,
                       "after_s": round(max(0.0, now - self.starts_at), 1)}
        return self.result

    # ------------------------------------------------------------ inputs
    def press(self, label: str, now: float) -> dict | None:
        if not self.live(now) or label != self.spec.label:
            return None
        at = f"{now - self.starts_at:.0f}"
        if self.spec.kind == "still":
            return self._done(now, False, f"{label} pressed at {at} s")
        if self.spec.kind == "motion":
            return self._done(now, False, f"{label} pulled at {at} s")
        if self.spec.kind == "count":
            self.count += 1
            if self.count >= self.spec.target:
                return self._done(now, True, f"{self.count} presses in {at} s")
        if self.spec.kind == "hold" and self.hold_from is None:
            self.hold_from = now
        return None

    def release(self, label: str, now: float) -> dict | None:
        if not self.live(now) or label != self.spec.label or self.spec.kind != "hold" or self.hold_from is None:
            return None
        held = now - self.hold_from
        if held >= self.spec.target:
            return self._done(now, True, f"held {self.spec.target} s")
        return self._done(now, False, f"released after {held:.0f} s of {self.spec.target}")

    def heard(self, now: float, text: str) -> dict | None:
        if not self.live(now):
            return None
        if self.spec.kind == "quiet":
            return self._done(now, False, f'heard "{text[:40]}" at {now - self.starts_at:.0f} s')
        if self.spec.kind == "words":
            self.count += sum(1 for w in re.findall(r"[a-z']+", text.lower()) if w == self.spec.label)
            if self.count >= self.spec.target:
                return self._done(now, True, f"said {self.spec.label} {self.count} times")
        return None

    def level(self, now: float, db: float, muted: bool) -> dict | None:
        if not self.live(now) or self.spec.kind != "quiet":
            self._level_t = now
            return None
        if self._level_t is not None and not muted and db > QUIET_DB:
            self.loud_s += min(0.5, now - self._level_t)
        self._level_t = now
        if self.loud_s > QUIET_MAX_LOUD_S:
            return self._done(now, False, f"loud for {self.loud_s:.1f} s")
        return None

    def tick(self, now: float) -> dict | None:
        if self.result is not None or now < self.starts_at:
            return None
        k = self.spec.kind
        if k == "hold":
            if self.hold_from is not None and now - self.hold_from >= self.spec.target:
                return self._done(now, True, f"held {self.spec.target} s")
            if self.hold_from is None and now - self.starts_at >= HOLD_START_S:
                return self._done(now, False, f"{self.spec.label} not pressed within {HOLD_START_S:g} s")
            if self.hold_from is not None:
                return None             # held: runs until the target or the release
        if now < self.ends_at:
            return None
        if k in ("still", "quiet", "motion"):
            return self._done(now, True, f"{self.spec.seconds:g} s kept")
        if k == "count":
            return self._done(now, False, f"{self.count} of {self.spec.target} presses")
        if k == "words":
            return self._done(now, False, f"said {self.spec.label} {self.count} of {self.spec.target} times")
        return self._done(now, False, "time up")

    def progress(self, now: float) -> str:
        if self.result is not None:
            return f"{self.result['result'].upper()}: {self.result['why']}"
        if now < self.starts_at:
            return ""
        k = self.spec.kind
        if k == "hold":
            if self.hold_from is None:
                return f"press and hold {self.spec.label} now"
            return f"held {now - self.hold_from:.0f} s of {self.spec.target}"
        left = max(0, int(self.ends_at - now + 0.99))
        if k == "count":
            return f"presses {self.count}/{self.spec.target}, {left} s left"
        if k == "words":
            return f"said {self.count}/{self.spec.target}, {left} s left"
        return f"{left} s left"


@dataclass
class Card:
    text: str                        # "" for a check without a card
    phase: str | None                # the template phase it belongs to (judge: never reaches past it)
    made_at: float
    check: CheckSpec | None = None
    game: str | None = None          # shown with this game's rules; the game's grade is its result
    speech_until: float = 0.0        # its spoken lines have played by then
    ready_until: float | None = None  # waiting for B2 "ready" until then
    run: CheckRun | None = None
    result: dict | None = None       # measured or judged
    ended: bool = False
    ended_at: float | None = None    # when a result came (the display shows it a few seconds)
    notes: list = field(default_factory=list)

    @property
    def measured(self) -> bool:
        return self.check is not None or self.game is not None

    def short(self) -> str:
        if self.text:
            return short(self.text)
        return f"check:{self.check.raw}" if self.check else (self.game or "card")


def short(text: str, words: int = 6) -> str:
    """The first words of a card or question, for log lines that must say which one they mean."""
    parts = text.split()
    return " ".join(parts[:words]) + ("…" if len(parts) > words else "")
