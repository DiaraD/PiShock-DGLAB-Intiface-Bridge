"""What a session can pick from besides the template: e-stim patterns (the standard library plus Diara's own
audio files) and the games the Master invented and kept.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from .. import models

AUDIO_SUFFIXES = (".wav", ".mp3", ".flac", ".ogg")


def wav_folder_path(setting: str = "") -> Path:
    """Diara's pattern folder: the one set on the Session page, else the bridge's own (created if missing)."""
    folder = Path(setting).expanduser() if str(setting or "").strip() else models.config_directory() / "patterns"
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return folder


def audio_files(folder: Path) -> dict[str, str]:
    """name -> path of every audio file in the folder (not its subfolders), by file name without extension."""
    found: dict[str, str] = {}
    try:
        for path in sorted(Path(folder).iterdir()):
            if path.is_file() and path.suffix.lower() in AUDIO_SUFFIXES:
                found.setdefault(path.stem, str(path))
    except OSError:
        pass
    return found


def norm(name: str) -> str:
    """Names compare without case, spaces, dashes or underscores: "Air Waves" = "air-waves" = "airwaves"."""
    return re.sub(r"[\s_\-]+", "", str(name or "").lower())


def find_pattern(library: dict, family: str, name: str) -> tuple[str, str | None, str | None] | None:
    """(label, pattern key or None, audio path or None) for a name the Master used, or None if unknown.
    "wav:rain" (or "audio:rain") names an audio file; a plain name is looked up in the library, then in the
    audio files."""
    text = str(name or "").strip()
    head, _, rest = text.partition(":")
    audio = library.get("audio") or {}
    if head.lower() in ("wav", "audio", "file") and rest:
        hit = next((n for n in audio if norm(n) == norm(rest)), None)
        return (hit, None, audio[hit]) if hit else None
    for label, key in library.get(family) or []:
        if norm(label) == norm(text) or norm(key) == norm(text):
            return label, key, None
    hit = next((n for n in audio if norm(n) == norm(text)), None)
    return (hit, None, audio[hit]) if hit else None


# ------------------------------------------------------------------ saved games
def games_path() -> Path:
    return models.config_directory() / "session_games.json"


class SavedGames:
    """The Master's games that were kept: name -> the fields of its game:new, saved across sessions."""

    def __init__(self, path: Path | None = None):
        self.path = path
        self.games: dict[str, dict] = {}
        if path is not None:
            try:
                data = json.loads(Path(path).read_text(encoding="utf-8"))
                self.games = {str(k): dict(v) for k, v in data.items() if isinstance(v, dict)}
            except (OSError, ValueError, TypeError, AttributeError):
                self.games = {}

    def save(self, name: str, fields: dict) -> bool:
        """True if this replaced a game of the same name."""
        replaced = name in self.games
        self.games[name] = {k: v for k, v in fields.items() if k != "save"}
        self._write()
        return replaced

    def _write(self) -> None:
        if self.path is None:
            return
        try:
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
            Path(self.path).write_text(json.dumps(self.games, indent=1), encoding="utf-8")
        except OSError:
            pass
