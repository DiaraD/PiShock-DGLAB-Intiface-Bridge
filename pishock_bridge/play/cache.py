"""Voice cache: every line made once is kept, so it plays instantly next time.

A line is identified by its text, the voice, the engine and the tone
parameters that change the sound (volume doesn't; it's applied at playback).
Each line may have several takes; Chatterbox says a line a little
differently each time, so repeats don't sound copied.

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

    def pick(self, key: str) -> Path | None:
        """A take of this line, not the same one as last time when there are several."""
        with self.lock:
            takes = self.entries.get(key) or []
            if not takes:
                return None
            choices = [t for t in takes if t["file"] != self._last.get(key)] or takes
            chosen = random.choice(choices)
            self._last[key] = chosen["file"]
            return self.dir / chosen["file"]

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
                out.append({"text": first.get("text"), "tone": first.get("tone"), "voice": first.get("voice"),
                            "takes": len(takes), "seconds": first.get("seconds")})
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
            self.dir.mkdir(parents=True, exist_ok=True)
            with open(self.dir / "index.jsonl", "w", encoding="utf-8") as handle:
                for takes in keep.values():
                    for take in takes:
                        handle.write(json.dumps(take) + "\n")
            return removed

    def size_bytes(self) -> int:
        try:
            return sum(p.stat().st_size for p in self.dir.glob("*.wav"))
        except OSError:
            return 0
