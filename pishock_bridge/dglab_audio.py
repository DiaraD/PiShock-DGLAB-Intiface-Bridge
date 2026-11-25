"""Convert mono/stereo MP3 or WAV to a timed DG-LAB intensity envelope.

The audio carrier is NOT transmitted to BLE hardware. Each 25 ms window is
converted to RMS amplitude, peak-normalized to 0..100; a stereo source is
averaged to mono RMS (channel assignment is controlled by the GUI). No
external FFmpeg executable is required; soundfile ships libsndfile wheels.
"""
from __future__ import annotations

import base64
from dataclasses import replace
from pathlib import Path

from .dglab_patterns import ChannelProfile, SAMPLE_SECONDS

MAX_SECONDS = 600


def _wav_rms_stdlib(filename: Path) -> list[float]:
    """PCM WAV fallback using only the standard library (no libsndfile needed)."""
    import array
    import math
    import sys
    import wave
    with wave.open(str(filename), 'rb') as wav:
        channels, width, rate, frames = (wav.getnchannels(), wav.getsampwidth(),
                                         wav.getframerate(), wav.getnframes())
        if width not in (1, 2, 4):
            raise ValueError('Unsupported WAV sample width; install soundfile for this file')
        duration = frames / rate
        if not 0 < duration <= MAX_SECONDS:
            raise ValueError('Audio clip must be between 0 and 10 minutes')
        code = {1: 'B', 2: 'h', 4: 'i'}[width]
        offset = 128 if width == 1 else 0
        rms = []
        for index in range(int(round(duration / SAMPLE_SECONDS))):
            start = round(index * SAMPLE_SECONDS * rate)
            end = min(round((index + 1) * SAMPLE_SECONDS * rate), frames)
            if end <= start:
                break
            data = array.array(code, wav.readframes(end - start))
            if width > 1 and sys.byteorder == 'big':
                data.byteswap()
            if not data:
                break
            scale = float(1 << (8 * width - 1))
            rms.append(math.sqrt(sum(((v - offset) / scale) ** 2 for v in data) / len(data)))
        return rms


def import_audio_file(filename: str | Path, base: ChannelProfile | None = None) -> ChannelProfile:
    filename = Path(filename)
    if filename.suffix.lower() not in ('.mp3', '.wav', '.flac', '.ogg'):
        raise ValueError('Supported audio formats: MP3, WAV, FLAC, OGG')
    try:
        import numpy as np
        import soundfile as sf
    except (ImportError, OSError) as exc:
        if filename.suffix.lower() == '.wav':
            return _finish(_wav_rms_stdlib(filename), filename, base)
        raise RuntimeError('MP3/FLAC/OGG import requires the soundfile and numpy packages') from exc
    rms = []
    with sf.SoundFile(str(filename)) as file:
        sample_rate = file.samplerate
        duration = file.frames / sample_rate
        if not 0 < duration <= MAX_SECONDS:
            raise ValueError('Audio clip must be between 0 and 10 minutes')
        for index in range(int(round(duration / SAMPLE_SECONDS))):
            start = round(index * SAMPLE_SECONDS * sample_rate)
            end = min(round((index + 1) * SAMPLE_SECONDS * sample_rate), file.frames)
            n = end - start
            if n <= 0:
                break
            chunk = file.read(n, dtype='float32', always_2d=True)
            if len(chunk) == 0:
                break
            rms.append(float(np.sqrt(np.mean(np.square(chunk.astype('float64'))))))
    return _finish(rms, filename, base)


def _finish(rms: list[float], filename: Path, base: ChannelProfile | None) -> ChannelProfile:
    if not rms or max(rms) < 1e-8:
        raise ValueError('The file contains no measurable audio signal')
    scale = max(rms)
    samples = bytes(min(100, max(0, round(value / scale * 100))) for value in rms)
    original = base or ChannelProfile()
    result = replace(original, pattern='Audio Clip',
                     audio_data=base64.b64encode(samples).decode('ascii'),
                     audio_name=filename.name)
    result.validate()
    return result
