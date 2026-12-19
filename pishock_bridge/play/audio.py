"""Speaker backends. ``start`` never blocks; the player times sounds and stops them.

* ``MixerBackend`` (sounddevice): one always-open output stream that mixes
  every sound, so a metronome tick can play under speech. Output device by
  name or index.
* ``WinsoundBackend`` (Windows standard library): system default device, one
  sound at a time (a new sound replaces the one playing).
* ``NullBackend``: records what would have played (tests, or no sound card).
"""
from __future__ import annotations

import itertools
import os
import sys
import tempfile
import threading

import numpy as np

MIX_RATE = 48000


class NullBackend:
    name = "none"
    mixes = True

    def __init__(self):
        self.played: list[tuple[int, float]] = []    # (sample count, peak)
        self.stops = 0
        self._ids = itertools.count(1)

    def start(self, samples: np.ndarray, rate: int):
        self.played.append((len(samples), float(np.max(np.abs(samples))) if len(samples) else 0.0))
        return next(self._ids)

    def stop(self, handle=None) -> None:
        self.stops += 1

    def close(self) -> None:
        pass

    def describe(self) -> str:
        return "nowhere (no sound output could be opened)"


def resample(samples: np.ndarray, rate: int, target: int = MIX_RATE) -> np.ndarray:
    if rate == target or not len(samples):
        return samples.astype(np.float32)
    count = int(round(len(samples) * target / rate))
    positions = np.arange(count) * (rate / target)
    return np.interp(positions, np.arange(len(samples)), samples).astype(np.float32)


class MixerBackend:
    name = "sounddevice"
    mixes = True

    def __init__(self, device: str = "", stream_factory=None):
        self.device = None if device in ("", None) else (int(device) if str(device).isdigit() else device)
        self.sources: dict[int, list] = {}            # handle -> [samples, position]
        self.lock = threading.Lock()
        self._ids = itertools.count(1)
        if stream_factory is None:
            import sounddevice as sd

            def stream_factory(callback):
                return sd.OutputStream(samplerate=MIX_RATE, channels=1, dtype="float32",
                                       device=self.device, callback=callback, latency="low")
        self.stream = stream_factory(self._callback)
        self.stream.start()

    def describe(self) -> str:
        """The device's name, as Windows shows it."""
        try:
            import sounddevice as sd
            index = getattr(self.stream, "device", None)
            name = sd.query_devices(index)["name"] if isinstance(index, int) else None
        except Exception:
            name = None
        if self.device is None:
            return f"the Windows default device ({name})" if name else "the Windows default device"
        return name or str(self.device)

    def _callback(self, outdata, frames, _time, _status):
        mix = np.zeros(frames, dtype=np.float32)
        with self.lock:
            for handle in list(self.sources):
                samples, position = self.sources[handle]
                chunk = samples[position:position + frames]
                mix[:len(chunk)] += chunk
                position += len(chunk)
                if position >= len(samples):
                    del self.sources[handle]
                else:
                    self.sources[handle][1] = position
        outdata[:, 0] = np.clip(mix, -1.0, 1.0)

    def start(self, samples: np.ndarray, rate: int):
        handle = next(self._ids)
        data = resample(np.asarray(samples, dtype=np.float32), rate)
        with self.lock:
            self.sources[handle] = [data, 0]
        return handle

    def stop(self, handle=None) -> None:
        with self.lock:
            if handle is None:
                self.sources.clear()
            else:
                self.sources.pop(handle, None)

    def close(self) -> None:
        try:
            self.stream.stop()
            self.stream.close()
        except Exception:
            pass


class WinsoundBackend:
    name = "winsound"
    mixes = False

    def __init__(self):
        import winsound
        self.winsound = winsound
        self._dir = tempfile.mkdtemp(prefix="bridge-play-")
        self._n = 0
        self._ids = itertools.count(1)
        self.current = None

    def start(self, samples: np.ndarray, rate: int):
        import soundfile as sf
        self._n += 1
        path = os.path.join(self._dir, f"p{self._n % 8}.wav")
        sf.write(path, samples, rate, subtype="PCM_16")
        self.winsound.PlaySound(path, self.winsound.SND_FILENAME | self.winsound.SND_ASYNC
                                | self.winsound.SND_NODEFAULT)
        self.current = next(self._ids)
        return self.current

    def stop(self, handle=None) -> None:
        if handle is None or handle == self.current:
            self.winsound.PlaySound(None, 0)
            self.current = None

    def close(self) -> None:
        self.stop()

    def describe(self) -> str:
        return "the Windows default device (simple player: one sound at a time)"


def make_backend(speaker: str = "", problems: list[str] | None = None, mixer=MixerBackend, winsound=None):
    """The best output that opens: the chosen device, else the default device, else Windows' simple
    player, else silence. What failed on the way is added to `problems` (shown in the Activity log)."""
    problems = problems if problems is not None else []
    if speaker:
        try:
            return mixer(speaker)
        except Exception as exc:
            # Windows' device list is read once when the sound library starts: a headset switched on later
            # isn't in it. Read it again (only now, when nothing of ours is playing on it) and retry once.
            if "no output device matching" in str(exc).lower() or "not found" in str(exc).lower():
                if reread_devices():
                    try:
                        return mixer(speaker)
                    except Exception as again:
                        exc = again
            problems.append(f"the chosen device {speaker!r}: {type(exc).__name__}: {exc}"[:300])
    for device in [""]:
        try:
            return mixer(device)
        except Exception as exc:
            what = f"the chosen device {speaker!r}" if device else "the default device"
            problems.append(f"{what}: {type(exc).__name__}: {exc}"[:300])
    if winsound is not None or sys.platform == "win32":
        try:
            return (winsound or WinsoundBackend)()
        except Exception as exc:
            problems.append(f"the Windows simple player: {type(exc).__name__}: {exc}"[:300])
    return NullBackend()


def reread_devices() -> bool:
    """Make the sound library read Windows' device list again (sounddevice/PortAudio)."""
    try:
        import sounddevice as sd
        sd._terminate()
        sd._initialize()
        return True
    except Exception:
        return False


def output_devices() -> list[tuple[str, str]]:
    """[(value for play.speaker, name to show)] for every output device. Only the default device's
    host API is listed (on Windows MME), so each device appears once and takes any sample rate; the
    value names the host API too, so sounddevice finds exactly that device."""
    return _devices("output")


def input_devices() -> list[tuple[str, str]]:
    """[(value for play.mic_device, name to show)] for every microphone, listed like output_devices."""
    return _devices("input")


def fresh_devices(kind: str, python: str, worker: str, timeout: float = 15.0) -> list[tuple[str, str]] | None:
    """Like output_devices/input_devices, read by a short-lived process (the voice environment's Python), so
    devices switched on after the bridge started are included. None if that process can't run (then the
    caller uses the bridge's own, older list)."""
    import json
    import subprocess
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        done = subprocess.run([python, worker, "devices"], capture_output=True, text=True, timeout=timeout,
                              creationflags=flags)
        answer = next((json.loads(line) for line in done.stdout.splitlines() if line.startswith("{")), {})
    except Exception:
        return None
    if not answer.get("ok"):
        return None
    hostapi = answer["default_input" if kind == "input" else "default_output"]
    api_name = answer["hostapis"][hostapi]
    return [(f"{d['name'].strip()}, {api_name}", d["name"].strip()) for d in answer["devices"]
            if d["hostapi"] == hostapi and d[f"max_{kind}_channels"] > 0 and d["name"].strip()
            and "sound mapper" not in d["name"].lower()]


def _devices(kind: str) -> list[tuple[str, str]]:
    try:
        import sounddevice as sd
        hostapi = sd.query_devices(kind=kind)["hostapi"]
        api_name = sd.query_hostapis(hostapi)["name"]
        devices = sd.query_devices()
    except Exception:
        return []
    found = []
    for info in devices:
        name = str(info.get("name", "")).strip()
        if info.get("hostapi") == hostapi and info.get(f"max_{kind}_channels", 0) > 0 and name \
                and "sound mapper" not in name.lower():
            found.append((f"{name}, {api_name}", name))
    return found


def shape(samples: np.ndarray, volume: float) -> np.ndarray:
    """Peak-normalise to 0.5, then scale by the tone's volume (1.0 = normal), clipped."""
    samples = np.asarray(samples, dtype=np.float32)
    if samples.ndim > 1:
        samples = samples.mean(axis=1)
    peak = float(np.max(np.abs(samples))) if len(samples) else 0.0
    if peak > 0:
        samples = samples / peak * 0.5
    return np.clip(samples * float(volume), -1.0, 1.0).astype(np.float32)
