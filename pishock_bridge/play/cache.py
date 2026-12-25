"""Voice cache: every line made once is kept, so it plays instantly next time.

A line is identified by its text, the voice, the engine and the tone
parameters that change the sound (volume doesn't; it's applied at playback).
Each line may have several takes; Chatterbox says a line a little
differently each time, so repeats don't sound copied.

Chatterbox varies from take to take, and now and then a take is off (rushed, drawn out, a long
pause, trailing noise). Each take gets a score when it is made (lower is better, see
``take_score``) and ``pick`` plays the best one. A take that sounds wrong can be rejected; the
player then records a new one.

Files: ``<dir>/<key>-<take>.wav`` and ``<dir>/index.jsonl`` (one line per take).
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import re
import shutil
import threading
from pathlib import Path

import numpy as np

CHARS_PER_SECOND = 14.0          # typical speaking rate of the voices, at speed 1.0
DEFAULT_SCORE = 1.0


def take_score(samples, rate: int, text: str, speed: float = 1.0) -> float:
    """How far a take is from a clean reading: 0 is ideal; above ~1 it is probably off."""
    samples = np.asarray(samples, dtype=np.float32)
    if samples.ndim > 1:
        samples = samples.mean(axis=1)
    if not len(samples) or not rate:
        return 9.0
    peak = float(np.max(np.abs(samples)))
    if peak <= 1e-4:
        return 9.0
    frame = max(1, int(rate * 0.02))
    count = len(samples) // frame
    if count < 3:
        return 9.0
    energy = np.sqrt(np.mean(samples[:count * frame].reshape(count, frame) ** 2, axis=1))
    voiced = energy > peak * 0.05
    if not voiced.any():
        return 9.0
    first, last = int(np.argmax(voiced)), count - 1 - int(np.argmax(voiced[::-1]))
    spoken_s = (last - first + 1) * 0.02
    expected = max(0.4, len(clean_text(text)) / (CHARS_PER_SECOND * max(0.5, speed)))
    score = abs(float(np.log(spoken_s / expected)))                 # rushed or drawn out
    edges = first * 0.02 + (count - 1 - last) * 0.02
    score += max(0.0, edges - 0.6)                                   # long silence before or after
    gaps, run = [], 0
    for flag in voiced[first:last + 1]:
        run = 0 if flag else run + 1
        gaps.append(run)
    score += max(0.0, max(gaps, default=0) * 0.02 - 0.7)             # a long pause inside the line
    score += 4.0 * float(np.mean(np.abs(samples) > 0.995 * max(peak, 1.0)))   # clipping
    return round(score, 3)


def clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def voice_signature(engine: str, voice: dict) -> str:
    """What makes a voice sound the way it does; changes when its reference clip is re-made."""
    if engine == "chatterbox":
        path = voice.get("reference_wav") or ""
        try:
            stat = os.stat(path)
            return f"cb:{os.path.abspath(path)}:{stat.st_size}:{int(stat.st_mtime)}"
        except OSError:
            return f"cb:{path or 'builtin'}"
    return f"{engine}:{voice.get('voice', '')}"


def line_key(engine: str, signature: str, text: str, params: dict) -> str:
    blob = json.dumps([engine, signature, clean_text(text), params], sort_keys=True)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:20]


class VoiceCache:
    def __init__(self, directory: str | Path):
        self.dir = Path(directory)
        self.lock = threading.Lock()
        self.entries: dict[str, list[dict]] = {}      # key -> takes (meta with "file")
        self._last: dict[str, str] = {}
        self._load()

    def _load(self) -> None:
        index = self.dir / "index.jsonl"
        try:
            lines = index.read_text(encoding="utf-8").splitlines()
        except OSError:
            return
        for line in lines:
            try:
                meta = json.loads(line)
            except ValueError:
                continue
            if (self.dir / meta.get("file", "")).is_file():
                self.entries.setdefault(meta["key"], []).append(meta)

    def takes(self, key: str) -> int:
        with self.lock:
            return len(self.entries.get(key, ()))

    def best_score(self, key: str) -> float:
        with self.lock:
            return min((t.get("score", 0.0) for t in self.entries.get(key, ())), default=0.0)

    def pick(self, key: str, mode: str = "best") -> Path | None:
        """The best take of this line (lowest score). mode "vary": any take, not the one played last."""
        with self.lock:
            takes = self.entries.get(key) or []
            if not takes:
                return None
            if mode == "vary":
                choices = [t for t in takes if t["file"] != self._last.get(key)] or takes
                chosen = random.choice(choices)
            else:
                chosen = min(takes, key=lambda t: t.get("score", DEFAULT_SCORE))
            self._last[key] = chosen["file"]
            return self.dir / chosen["file"]

    def meta(self, key: str) -> dict | None:
        with self.lock:
            takes = self.entries.get(key) or []
            return dict(takes[0]) if takes else None

    def reject(self, key: str, file: str | None = None) -> bool:
        """Delete one take (the one played last when no file is given)."""
        with self.lock:
            file = file or self._last.get(key)
            takes = self.entries.get(key) or []
            keep = [t for t in takes if t["file"] != file]
            if not file or len(keep) == len(takes):
                return False
            try:
                (self.dir / file).unlink()
            except OSError:
                pass
            if keep:
                self.entries[key] = keep
            else:
                self.entries.pop(key, None)
            self._last.pop(key, None)
            self._rewrite()
            return True

    def _rewrite(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        with open(self.dir / "index.jsonl", "w", encoding="utf-8") as handle:
            for takes in self.entries.values():
                for take in takes:
                    handle.write(json.dumps(take) + "\n")

    def add(self, key: str, source: str | Path, meta: dict) -> Path:
        with self.lock:
            self.dir.mkdir(parents=True, exist_ok=True)
            take = len(self.entries.get(key, ()))
            name = f"{key}-{take}.wav"
            while (self.dir / name).exists():
                take += 1
                name = f"{key}-{take}.wav"
            shutil.move(str(source), self.dir / name)
            record = {**meta, "key": key, "file": name}
            with open(self.dir / "index.jsonl", "a", encoding="utf-8") as handle:
                handle.write(json.dumps(record) + "\n")
            self.entries.setdefault(key, []).append(record)
            return self.dir / name

    def listing(self, voice: str | None = None) -> list[dict]:
        """Ready lines: text, tone, voice, takes, seconds (of the first take)."""
        with self.lock:
            out = []
            for takes in self.entries.values():
                first = takes[0]
                if voice is not None and first.get("voice") != voice:
                    continue
                best = min(takes, key=lambda t: t.get("score", DEFAULT_SCORE))
                out.append({"text": first.get("text"), "tone": first.get("tone"), "voice": first.get("voice"),
                            "takes": len(takes), "seconds": best.get("seconds"),
                            "best_score": best.get("score")})
            return sorted(out, key=lambda e: (e["voice"] or "", e["tone"] or "", e["text"] or ""))

    def clear(self, voice: str | None = None) -> int:
        with self.lock:
            removed = 0
            keep = {}
            for key, takes in self.entries.items():
                if voice is None or takes[0].get("voice") == voice:
                    for take in takes:
                        try:
                            (self.dir / take["file"]).unlink()
                        except OSError:
                            pass
                    removed += 1
                else:
                    keep[key] = takes
            self.entries = keep
            self._rewrite()
            return removed

    def size_bytes(self) -> int:
        try:
            return sum(p.stat().st_size for p in self.dir.glob("*.wav"))
        except OSError:
            return 0
