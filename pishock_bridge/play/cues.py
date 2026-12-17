"""The four cue sounds, generated (``python -m pishock_bridge.play make-cues``)
and shipped as WAVs. Each differs in pitch and envelope from the others and
from speech:

* checkin: a bright two-tone rising beep (880 -> 1320 Hz), 0.4 s
* tick:    a very short high click (2.8 kHz), 25 ms
* count:   a low soft pip (520 Hz), 0.12 s
* stop:    a clean falling two-tone cut (660 -> 330 Hz) with a long fade, 0.6 s
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

RATE = 44100
CUE_DIR = Path(__file__).with_name("cues")


def _tone(freq: float, seconds: float, harmonics=(1.0,), attack=0.005, release=0.03) -> np.ndarray:
    t = np.arange(int(RATE * seconds)) / RATE
    wave = sum(a * np.sin(2 * np.pi * freq * (i * 2 + 1) * t) for i, a in enumerate(harmonics))
    env = np.ones_like(t)
    a, r = int(RATE * attack), int(RATE * release)
    env[:a] = np.linspace(0, 1, a)
    env[-r:] = np.linspace(1, 0, r)
    return (wave * env).astype(np.float32)


def checkin() -> np.ndarray:
    beep = (0.6, 0.2, 0.1)              # odd harmonics: a clear, slightly square beep
    gap = np.zeros(int(RATE * 0.05), dtype=np.float32)
    return np.concatenate([_tone(880, 0.15, beep), gap, _tone(1320, 0.2, beep)])


def tick() -> np.ndarray:
    t = np.arange(int(RATE * 0.025)) / RATE
    rng = np.random.default_rng(7)
    click = (np.sin(2 * np.pi * 2800 * t) + 0.3 * rng.standard_normal(len(t))) * np.exp(-t / 0.004)
    return click.astype(np.float32)


def count() -> np.ndarray:
    return _tone(520, 0.12, (0.8,), attack=0.02, release=0.06)


def stop() -> np.ndarray:
    soft = (0.9, 0.08)
    gap = np.zeros(int(RATE * 0.03), dtype=np.float32)
    return np.concatenate([_tone(660, 0.18, soft, release=0.04), gap,
                           _tone(330, 0.39, soft, attack=0.004, release=0.3)])


GENERATORS = {"checkin": checkin, "tick": tick, "count": count, "stop": stop}


def make_cues(directory: Path = CUE_DIR) -> list[Path]:
    import soundfile as sf
    directory.mkdir(parents=True, exist_ok=True)
    paths = []
    for name, generate in GENERATORS.items():
        samples = generate()
        samples = samples / float(np.max(np.abs(samples))) * 0.7
        path = directory / f"{name}.wav"
        sf.write(path, samples, RATE, subtype="PCM_16")
        paths.append(path)
    return paths


def load_cues(directory: Path = CUE_DIR) -> dict[str, tuple[np.ndarray, int]]:
    """The shipped WAVs; anything missing is generated in memory instead."""
    cues = {}
    for name, generate in GENERATORS.items():
        path = directory / f"{name}.wav"
        try:
            import soundfile as sf
            data, rate = sf.read(path, dtype="float32")
            cues[name] = (data if data.ndim == 1 else data.mean(axis=1), rate)
        except Exception:
            samples = generate()
            cues[name] = (samples / float(np.max(np.abs(samples))) * 0.7, RATE)
    return cues
