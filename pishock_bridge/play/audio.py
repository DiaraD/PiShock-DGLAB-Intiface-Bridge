"""Speaker backends. Playback is non-blocking; the player times it and stops it.

* ``sounddevice`` (if installed): choose the output device by name or index.
* ``winsound`` (Windows standard library): system default device only.
* ``NullBackend``: records what would have played (tests, or no sound card).
"""
from __future__ import annotations

import os
import sys
import tempfile

import numpy as np


class NullBackend:
    name = "none"

    def __init__(self):
        self.played: list[tuple[int, float]] = []    # (sample count, peak)
        self.stops = 0

    def start(self, samples: np.ndarray, rate: int) -> None:
        self.played.append((len(samples), float(np.max(np.abs(samples))) if len(samples) else 0.0))

    def stop(self) -> None:
        self.stops += 1


class SounddeviceBackend:
    name = "sounddevice"

    def __init__(self, device: str = ""):
        import sounddevice as sd
        self.sd = sd
        self.device = None if device in ("", None) else (int(device) if str(device).isdigit() else device)

    def start(self, samples: np.ndarray, rate: int) -> None:
        self.sd.play(samples, rate, device=self.device, blocking=False)

    def stop(self) -> None:
        self.sd.stop()


class WinsoundBackend:
    name = "winsound"

    def __init__(self):
        import winsound
        self.winsound = winsound
        self._dir = tempfile.mkdtemp(prefix="bridge-play-")
        self._n = 0

    def start(self, samples: np.ndarray, rate: int) -> None:
        import soundfile as sf
        self._n += 1
        path = os.path.join(self._dir, f"p{self._n % 8}.wav")
        sf.write(path, samples, rate, subtype="PCM_16")
        self.winsound.PlaySound(path, self.winsound.SND_FILENAME | self.winsound.SND_ASYNC
                                | self.winsound.SND_NODEFAULT)

    def stop(self) -> None:
        self.winsound.PlaySound(None, 0)


def make_backend(speaker: str = ""):
    try:
        return SounddeviceBackend(speaker)
    except Exception:
        pass
    if sys.platform == "win32":
        try:
            return WinsoundBackend()
        except Exception:
            pass
    return NullBackend()


def shape(samples: np.ndarray, volume: float) -> np.ndarray:
    """Peak-normalise to 0.5, then scale by the tone's volume (1.0 = normal), clipped."""
    samples = np.asarray(samples, dtype=np.float32)
    if samples.ndim > 1:
        samples = samples.mean(axis=1)
    peak = float(np.max(np.abs(samples))) if len(samples) else 0.0
    if peak > 0:
        samples = samples / peak * 0.5
    return np.clip(samples * float(volume), -1.0, 1.0).astype(np.float32)
