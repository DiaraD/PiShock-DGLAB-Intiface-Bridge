"""Where the voice environment, models, voices and the voice cache live."""
from __future__ import annotations

import os
from pathlib import Path


def voice_home() -> Path:
    """Large local data (several GB): %LOCALAPPDATA%\\PiShockIntifaceBridge\\voice on Windows."""
    base = os.environ.get("LOCALAPPDATA")
    if base:
        return Path(base) / "PiShockIntifaceBridge" / "voice"
    from ..models import config_directory
    return config_directory() / "voice"
