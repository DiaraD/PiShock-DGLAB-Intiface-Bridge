"""DG-LAB channel envelopes, applied to the exact 25 ms BLE amplitude slots.

This is an intensity envelope, *not* a rendering of the physical electro-
stimulation waveform. Coyote's frequency byte configures the hardware's
carrier independently from these 25 ms amplitudes.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict, replace
from functools import lru_cache
import base64
import math

PATTERNS = ('Steady', 'Pulse', 'Sine', 'Ramp', 'Triangle', 'Breathing', 'Heartbeat', 'Stutter', 'Steps', 'Custom', 'Audio Clip')
SAMPLE_SECONDS = 0.025
INTERPOLATIONS = ('Step', 'Linear', 'Sine')


@dataclass(frozen=True)
class ChannelProfile:
    pattern: str = 'Steady'
    amplitude: int = 100           # max 25 ms waveform intensity (0..100)
    period: float = 1.0            # seconds per repeat
    frequency: int = 80            # Coyote V3 carrier code, 10..240
    strength: int = 20             # Coyote V3 100% channel strength in 0..200 units
    custom: str = '0,25,50,100,50,25'
    interpolation: str = 'Step'  # custom point-to-point interpolation; old profiles stay Step
    audio_data: str = ''          # base64 of 25ms unsigned normalized amplitude samples
    audio_name: str = ''          # basename for display; audio itself is never stored

    def validate(self):
        if self.pattern not in PATTERNS:
            raise ValueError('Unknown waveform pattern')
        if type(self.amplitude) is not int or not 0 <= self.amplitude <= 100:
            raise ValueError('Channel amplitude must be 0..100')
        if not 0.2 <= float(self.period) <= 10.0 or not math.isfinite(self.period):
            raise ValueError('Pattern period must be 0.2..10 seconds')
        if type(self.frequency) is not int or not 10 <= self.frequency <= 240:
            raise ValueError('Coyote carrier frequency must be 10..240')
        if type(self.strength) is not int or not 0 <= self.strength <= 200:
            raise ValueError('Coyote full-scale strength must be 0..200')
        if self.pattern == 'Audio Clip':
            samples = self.audio_values()
            if not 2 <= len(samples) <= 24000:
                raise ValueError('Audio clip needs 2..24000 25ms samples (up to 10 minutes)')
            if any(v > 100 for v in samples):
                raise ValueError('Audio intensity samples must be 0..100')
            if len(self.audio_name) > 150:
                raise ValueError('Audio display name too long')
        if self.interpolation not in INTERPOLATIONS:
            raise ValueError('Interpolation must be Step, Linear or Sine')
        values = self.custom_values()
        if len(values) < 2 or len(values) > 32:
            raise ValueError('Custom waveform needs 2..32 values')

    def custom_values(self) -> tuple[int, ...]:
        try:
            vals = tuple(int(p.strip()) for p in self.custom.split(','))
        except ValueError as exc:
            raise ValueError('Custom waveform needs comma-separated whole numbers') from exc
        if not all(0 <= p <= 100 for p in vals):
            raise ValueError('Custom waveform values must be 0..100')
        return vals

    def audio_values(self) -> bytes:
        return decode_audio_samples(self.audio_data)

    def duration_seconds(self) -> float:
        return len(self.audio_values()) * SAMPLE_SECONDS if self.pattern == 'Audio Clip' else self.period

    def serialize(self) -> dict:
        self.validate()
        return asdict(self)

    @classmethod
    def parse(cls, data: dict | None) -> 'ChannelProfile':
        if data is None:
            result = cls()
        else:
            result = cls(**{key: data[key] for key in cls.__dataclass_fields__ if key in data})
        result.validate()
        return result


@lru_cache(maxsize=32)
def decode_audio_samples(encoded: str) -> bytes:
    if len(encoded) > 35000:
        raise ValueError('Audio envelope is too large')
    try:
        return base64.b64decode(encoded, validate=True)
    except (ValueError, base64.binascii.Error) as exc:
        raise ValueError('Invalid embedded audio envelope') from exc


def envelope(profile: ChannelProfile, time_seconds: float) -> int:
    """Return 0..amplitude, the actual 25 ms slot intensity on the wire."""
    if profile.pattern == 'Audio Clip':
        samples = profile.audio_values()
        if not samples:
            return 0
        index = int(max(0.0, time_seconds) / SAMPLE_SECONDS) % len(samples)
        return max(0, min(100, round(profile.amplitude * samples[index] / 100)))
    cycle = (time_seconds % profile.period) / profile.period
    if profile.pattern == 'Steady':
        fraction = 1.0
    elif profile.pattern == 'Pulse':
        fraction = 1.0 if cycle < 0.5 else 0.0
    elif profile.pattern == 'Sine':
        fraction = (1.0 - math.cos(2 * math.pi * cycle)) / 2.0
    elif profile.pattern == 'Ramp':
        fraction = cycle
    elif profile.pattern == 'Triangle':
        fraction = 1.0 - abs(2.0 * cycle - 1.0)
    elif profile.pattern == 'Breathing':
        fraction = ((1.0 - math.cos(2 * math.pi * cycle)) / 2.0) ** 1.7
    elif profile.pattern == 'Heartbeat':
        # Two beats near the beginning of a cycle followed by a longer rest.
        fraction = (1.0 if 0.04 <= cycle < 0.14 else
                    0.65 if 0.23 <= cycle < 0.36 else 0.0)
    elif profile.pattern == 'Stutter':
        fraction = 1.0 if cycle < 0.55 and (cycle * 8) % 1 < 0.46 else 0.0
    elif profile.pattern == 'Steps':
        fraction = (0.25, 0.5, 0.75, 1.0)[min(3, int(cycle * 4))]
    else:
        vals = profile.custom_values()
        position = cycle * len(vals)
        index = min(len(vals) - 1, int(position))
        t = position - index
        if profile.interpolation == 'Step':
            fraction = vals[index] / 100.0
        else:
            if profile.interpolation == 'Sine':
                t = (1.0 - math.cos(math.pi * t)) / 2.0
            fraction = ((1.0 - t) * vals[index] + t * vals[(index + 1) % len(vals)]) / 100.0
    return max(0, min(100, round(profile.amplitude * fraction)))


def samples_for_frame(profile: ChannelProfile, frame_index: int) -> tuple[int, int, int, int]:
    return tuple(envelope(profile, (frame_index * 4 + slot) * SAMPLE_SECONDS) for slot in range(4))


def preview_samples(profile: ChannelProfile, count: int = 100) -> list[int]:
    """One complete period, at a display resolution independent from BLE writes."""
    return [envelope(profile, index * profile.duration_seconds() / count) for index in range(count)]


def move_custom_point(values: tuple[int, ...], index: int, value: float) -> tuple[int, ...]:
    """Pure, clamped model for the Tk point editor; never changes timing slots."""
    if not 0 <= index < len(values):
        raise IndexError(index)
    updated = list(values)
    updated[index] = max(0, min(100, round(value)))
    return tuple(updated)


def add_custom_point(values: tuple[int, ...], index: int, value: float) -> tuple[int, ...]:
    if len(values) >= 32:
        raise ValueError('Maximum 32 custom points')
    vals = list(values)
    vals.insert(max(0, min(len(vals), index)), max(0, min(100, round(value))))
    return tuple(vals)


def remove_custom_point(values: tuple[int, ...], index: int) -> tuple[int, ...]:
    if len(values) <= 2:
        raise ValueError('Minimum 2 custom points')
    vals = list(values)
    vals.pop(index)
    return tuple(vals)


def editable_points(profile: ChannelProfile, count: int = 16) -> tuple[int, ...]:
    """Control values for editing a preset without losing its visual shape.

    Non-audio presets convert to Custom *only when the user starts editing*.
    Imported audio is not reduced to a few points since that loses timing detail.
    """
    if profile.pattern == 'Audio Clip':
        raise ValueError('Audio clips use their full 25 ms samples and cannot be edited as 16 points')
    if profile.pattern == 'Custom':
        return profile.custom_values()
    base = replace(profile, amplitude=100)
    return tuple(envelope(base, i * base.period / count) for i in range(count))


def make_editable(profile: ChannelProfile) -> ChannelProfile:
    """Convert a preset into a user-editable Custom envelope with suitable interpolation."""
    if profile.pattern == 'Custom':
        return profile
    points = editable_points(profile)
    interp = ('Sine' if profile.pattern in ('Sine', 'Breathing', 'Triangle') else
              'Linear' if profile.pattern == 'Ramp' else 'Step')
    return replace(profile, pattern='Custom', custom=','.join(map(str, points)),
                   interpolation=interp)


def replace_pattern(profile: ChannelProfile, name: str) -> ChannelProfile:
    """Switch preset, picking the interpolation that matches the preset's shape.

    Used by both the waveform editor and the dashboard quick selector.
    """
    if name not in PATTERNS:
        raise ValueError('Unknown waveform pattern')
    interpolation = profile.interpolation
    if name in ('Sine', 'Breathing', 'Triangle'):
        interpolation = 'Sine'
    elif name == 'Ramp':
        interpolation = 'Linear'
    result = replace(profile, pattern=name, interpolation=interpolation)
    if name == 'Audio Clip' and not profile.audio_data:
        raise ValueError('Import an audio file first')
    result.validate()
    return result
