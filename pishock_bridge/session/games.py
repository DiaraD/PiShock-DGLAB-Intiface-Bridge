"""Games: what the bridge measures while one runs, and the grade it ends with.

A game comes from the session template. The bridge runs its mechanics
(window for B2 presses, pull permission, metronome, count-in, the words it
listens for) and grades it from machine events only. The Master chooses the
games and decides what a grade means for the participant; the bridge never
grades speech beyond the three game words and loudness.

Grade kinds:
* count    presses (B2) close to a target: |n - target| <= tolerance
* pulls    pulls (B3/B4) close to a target
* on_beat  share of presses within ±window of a metronome beat (every ``every``-th beat)
* timing   one press as close as possible to the end of the count-in ("zero")
* race     as many presses as possible; compared with the best earlier run
* gap      the longest time without a press must stay under ``max_gap_s``
* quiet    seconds louder than ``quiet_db`` (from the microphone) must stay under ``max_loud_s``
* cuts     civet cuts must stay at or under ``max_cuts``
* words    the participant reports with close / zero / hold at least ``target`` times
* none     no grade (free play)
"""
from __future__ import annotations

from dataclasses import dataclass, field

KINDS = ("count", "pulls", "on_beat", "timing", "race", "gap", "quiet", "cuts", "words", "none")


@dataclass
class GameSpec:
    name: str
    seconds: float = 60.0
    describe: str = ""                 # for the Master: what the participant does
    b2: bool = True                    # B2 presses are game input (not bursts)
    pulls: bool = False                # B3/B4 pulls are allowed and counted
    words: list[str] = field(default_factory=list)      # close / zero / hold
    metronome_bpm: float = 0.0
    countdown: int = 0                 # count-in before the game starts
    grade: str = "none"
    target: float = 0.0
    tolerance: float = 0.0
    every: int = 1                     # on_beat: every n-th beat
    window_s: float = 0.2              # on_beat: how close to a beat counts (after the measured delay)
    max_gap_s: float = 10.0
    quiet_db: float = -40.0
    max_loud_s: float = 2.0
    max_cuts: int = 0

    @classmethod
    def from_dict(cls, name: str, data: dict) -> "GameSpec":
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__ and k != "name"}
        spec = cls(name=name, **known)
        if spec.grade not in KINDS:
            raise ValueError(f"game {name}: grade must be one of {', '.join(KINDS)}")
        if not 5 <= float(spec.seconds) <= 900:
            raise ValueError(f"game {name}: seconds must be 5..900")
        if spec.metronome_bpm and not 20 <= spec.metronome_bpm <= 300:
            raise ValueError(f"game {name}: metronome_bpm must be 20..300")
        if not 0 <= spec.countdown <= 10:
            raise ValueError(f"game {name}: countdown must be 0..10")
        if set(spec.words) - {"close", "zero", "hold"}:
            raise ValueError(f"game {name}: words are close, zero and hold")
        return spec


class GameRun:
    """One running game. Times are the session clock (seconds)."""

    def __init__(self, spec: GameSpec, now: float, best: float | None = None):
        self.spec = spec
        self.armed_at = now
        self.starts_at = now + spec.countdown          # after the count-in
        self.ends_at = self.starts_at + spec.seconds
        self.best = best
        self.presses: list[float] = []
        self.pulls = 0
        self.words: list[tuple[float, str]] = []
        self.cuts = 0
        self.loud_s = 0.0
        self._last_level_t: float | None = None
        self._loud = False

    # ------------------------------------------------------------ inputs
    @property
    def started(self) -> bool:
        return True

    def live(self, now: float) -> bool:
        return self.starts_at <= now < self.ends_at

    def press(self, now: float) -> None:
        if self.spec.grade == "timing" and now >= self.armed_at:
            self.presses.append(now)          # the count-in is part of a timing game
        elif self.live(now):
            self.presses.append(now)

    def pull(self, now: float) -> None:
        if self.live(now):
            self.pulls += 1

    def word(self, now: float, word: str) -> bool:
        if word in self.spec.words and self.live(now):
            self.words.append((now, word))
            return True
        return False

    def cut(self, now: float) -> None:
        if self.live(now):
            self.cuts += 1

    def level(self, now: float, db: float, muted: bool) -> None:
        if self._last_level_t is not None and self.live(now) and self._loud and not muted:
            self.loud_s += min(0.5, now - self._last_level_t)
        self._last_level_t = now
        self._loud = db > self.spec.quiet_db and not muted

    def progress(self, now: float) -> str:
        """A live counter for the display ("presses 7/12"), from the same events the grade uses."""
        spec, kind = self.spec, self.spec.grade
        if now < self.starts_at and kind != "timing":
            return f"starts in {max(1, round(self.starts_at - now))}"
        if kind == "count":
            return f"presses {len(self.presses)}/{int(spec.target)}"
        if kind == "pulls":
            return f"pulls {self.pulls}/{int(spec.target)}"
        if kind == "words":
            return f"reports {len(self.words)}/{int(spec.target)}"
        if kind == "on_beat":
            beats = [b for b in self.beat_times() if b <= now + spec.window_s]
            hits = self._hits(beats)
            return f"on the beat {hits}/{len(beats)} · off {len(self.presses) - hits}"
        if kind == "timing":
            return "pressed" if self.presses else "press once, exactly at zero"
        if kind == "race":
            return f"presses {len(self.presses)}" + (f" · best {self.best:g}" if self.best is not None else "")
        if kind == "gap":
            last = max([self.starts_at] + self.presses)
            return f"{max(0.0, now - last):.0f} s since the last press (at most {spec.max_gap_s:g})"
        if kind == "quiet":
            return f"loud {self.loud_s:.1f} s of {spec.max_loud_s:g} allowed"
        if kind == "cuts":
            return f"cuts {self.cuts} (allowed {spec.max_cuts})"
        return ""

    # ------------------------------------------------------------ grading
    def beat_times(self) -> list[float]:
        if not self.spec.metronome_bpm:
            return []
        interval = 60.0 / self.spec.metronome_bpm
        beats, t, n = [], self.starts_at + 0.05, 0
        while t < self.ends_at:
            if n % max(1, self.spec.every) == 0:
                beats.append(t)
            t += interval
            n += 1
        return beats

    def beat_delay(self) -> float:
        """The steady delay between a beat and the participant's press: the tick's sound reaching him and
        the button's Bluetooth signal reaching the bridge. Measured from his own presses (the median of how
        late they are, near a beat), between 0 and 0.3 s, so a steady lateness isn't scored as a miss."""
        beats = self.beat_times()
        late = []
        for press in self.presses:
            nearest = min(beats, key=lambda b: abs(press - b)) if beats else None
            if nearest is not None and abs(press - nearest) <= 0.45:
                late.append(press - nearest)
        if len(late) < 4:
            return 0.0
        late.sort()
        return max(0.0, min(0.3, late[len(late) // 2]))

    def _hits(self, beats: list[float]) -> int:
        delay = self.beat_delay()
        return sum(1 for p in self.presses if beats and min(abs(p - delay - b) for b in beats) <= self.spec.window_s)

    def result(self) -> dict:
        spec = self.spec
        out: dict = {"game": spec.name, "grade": "done", "presses": len(self.presses)}
        if spec.pulls:
            out["pulls"] = self.pulls
        if spec.words:
            out["words"] = len(self.words)
        if self.cuts:
            out["cuts"] = self.cuts
        kind = spec.grade
        if kind == "count":
            off = abs(len(self.presses) - spec.target)
            out.update(target=int(spec.target), grade="pass" if off <= spec.tolerance else "miss")
        elif kind == "pulls":
            off = abs(self.pulls - spec.target)
            out.update(target=int(spec.target), grade="pass" if off <= spec.tolerance else "miss")
        elif kind == "on_beat":
            beats = self.beat_times()
            hits = self._hits(beats)
            wrong = len(self.presses) - hits
            share = hits / len(beats) if beats else 0.0
            out.update(beats=len(beats), on_beat=hits, off_beat=wrong, share=round(share, 2),
                       delay_ms=round(self.beat_delay() * 1000),
                       grade="pass" if share >= (spec.target or 0.7) and wrong <= spec.tolerance else "miss")
        elif kind == "timing":
            if self.presses:
                error = min(self.presses, key=lambda p: abs(p - self.starts_at)) - self.starts_at
                out.update(error_s=round(error, 2),
                           grade="pass" if abs(error) <= (spec.tolerance or 0.3) else "miss")
            else:
                out.update(grade="miss", error_s=None)
        elif kind == "race":
            count = len(self.presses)
            out.update(best_before=self.best, grade="pass" if self.best is None or count >= self.best else "miss")
        elif kind == "gap":
            times = [self.starts_at] + sorted(self.presses) + [self.ends_at]
            longest = max(b - a for a, b in zip(times, times[1:]))
            out.update(longest_gap_s=round(longest, 1), grade="pass" if longest <= spec.max_gap_s else "miss")
        elif kind == "quiet":
            out.update(loud_s=round(self.loud_s, 1), grade="pass" if self.loud_s <= spec.max_loud_s else "miss")
        elif kind == "cuts":
            out.update(grade="pass" if self.cuts <= spec.max_cuts else "miss", max_cuts=spec.max_cuts)
        elif kind == "words":
            out.update(target=int(spec.target),
                       grade="pass" if len(self.words) >= spec.target else "miss")
        return out

    @staticmethod
    def summary(result: dict) -> str:
        skip = {"game", "grade"}
        details = ", ".join(f"{k} {v}" for k, v in result.items() if k not in skip and v is not None)
        return f"{result['game']} {result['grade'].upper()}" + (f" ({details})" if details else "")
