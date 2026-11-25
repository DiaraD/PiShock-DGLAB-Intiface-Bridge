"""DG-LAB channel waveforms, applied to the exact 25 ms BLE slots.

A profile yields, for every 25 ms slot, an *intensity* (0..100, scaled by the
profile amplitude) and — for Coyote 3.0 — a *frequency code* (10..240). The
Intiface level is applied separately as the channel strength.

Pattern families:
- Basic shapes (Steady, Pulse, Sine, ...): computed curves; ``period`` sets the
  cycle length and the Coyote frequency is the profile's fixed ``frequency``.
- Official DG-LAB waveforms (keys ``dg:NAME`` for Coyote, ``ovc:NAME`` for the
  Opossum): played at their native 100 ms frame timing, with their own
  per-slot frequencies (see ``dglab_official``).
- Custom: 2..100 user steps spread evenly over ``period``; optional per-step
  frequency codes (``custom_freq``).
- Audio Clip: imported 25 ms loudness samples.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict, replace
from functools import lru_cache
import base64
import math

BASIC_PATTERNS = ('Steady', 'Pulse', 'Sine', 'Ramp', 'Triangle', 'Breathing', 'Heartbeat', 'Stutter', 'Steps')
PATTERNS = BASIC_PATTERNS + ('Custom', 'Audio Clip')
SAMPLE_SECONDS = 0.025
INTERPOLATIONS = ('Step', 'Linear', 'Sine')
MAX_STEPS = 100


@dataclass(frozen=True)
class OfficialWave:
    key: str             # 'dg:BREATHING' / 'ovc:ALARM'
    name: str            # English
    name_cn: str         # Chinese, as in the DG-LAB app
    family: str          # 'coyote' or 'opossum'
    frequencies: tuple   # one code per 25 ms slot
    intensities: tuple   # one 0..100 value per 25 ms slot

    @property
    def frames(self) -> int:
        return len(self.intensities) // 4


def _load_official() -> dict[str, OfficialWave]:
    try:
        from . import dglab_official
    except ImportError:  # module removed on purpose: built-in shapes only
        return {}
    result = {}
    for prefix, family, table in (('dg', 'coyote', dglab_official.COYOTE),
                                  ('ovc', 'opossum', dglab_official.OPOSSUM)):
        for key, name, name_cn, frames in table:
            freqs, ints = [], []
            for frame in frames:
                raw = bytes.fromhex(frame)
                freqs.extend(raw[:4])
                ints.extend(raw[4:])
            result[f'{prefix}:{key}'] = OfficialWave(f'{prefix}:{key}', name, name_cn, family,
                                                     tuple(freqs), tuple(ints))
    return result


OFFICIAL: dict[str, OfficialWave] = _load_official()


def official_for(kind_family: str) -> list[OfficialWave]:
    """Official waveforms for 'coyote' or 'opossum', in DG-LAB's order."""
    return [w for w in OFFICIAL.values() if w.family == kind_family]


def is_pattern(name: str) -> bool:
    return name in PATTERNS or name in OFFICIAL


def pattern_label(name: str) -> str:
    wave = OFFICIAL.get(name)
    return wave.name if wave else name


@dataclass(frozen=True)
class ChannelProfile:
    pattern: str = 'Steady'
    amplitude: int = 100           # max 25 ms waveform intensity (0..100)
    period: float = 1.0            # seconds per repeat (basic shapes and Custom)
    frequency: int = 80            # Coyote V3 frequency code 10..240 (when the pattern has none)
    strength: int = 20             # Coyote V3 channel strength at Intiface 100 %, 0..200
    custom: str = '0,25,50,100,50,25'
    interpolation: str = 'Step'    # Custom step-to-step interpolation
    audio_data: str = ''           # base64 of 25ms unsigned normalized amplitude samples
    audio_name: str = ''           # basename for display; audio itself is never stored
    custom_freq: str = ''          # optional per-step Coyote frequency codes for Custom

    def validate(self):
        if not is_pattern(self.pattern):
            raise ValueError('Unknown waveform pattern')
        if type(self.amplitude) is not int or not 0 <= self.amplitude <= 100:
            raise ValueError('Channel amplitude must be 0..100')
        if not math.isfinite(float(self.period)) or not 0.2 <= float(self.period) <= 10.0:
            raise ValueError('Pattern period must be 0.2..10 seconds')
        if type(self.frequency) is not int or not 10 <= self.frequency <= 240:
            raise ValueError('Coyote frequency must be 10..240')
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
        if not 2 <= len(values) <= MAX_STEPS:
            raise ValueError(f'Custom waveform needs 2..{MAX_STEPS} values')
        freqs = self.custom_freq_values()
        if freqs and len(freqs) != len(values):
            raise ValueError('Custom frequencies must match the number of steps')

    def custom_values(self) -> tuple[int, ...]:
        try:
            vals = tuple(int(p.strip()) for p in self.custom.split(','))
        except ValueError as exc:
            raise ValueError('Custom waveform needs comma-separated whole numbers') from exc
        if not all(0 <= p <= 100 for p in vals):
            raise ValueError('Custom waveform values must be 0..100')
        return vals

    def custom_freq_values(self) -> tuple[int, ...]:
        if not self.custom_freq.strip():
            return ()
        try:
            vals = tuple(int(p.strip()) for p in self.custom_freq.split(','))
        except ValueError as exc:
            raise ValueError('Custom frequencies need comma-separated whole numbers') from exc
        if not all(10 <= p <= 240 for p in vals):
            raise ValueError('Custom frequencies must be 10..240')
        return vals

    def audio_values(self) -> bytes:
        return decode_audio_samples(self.audio_data)

    def duration_seconds(self) -> float:
        if self.pattern == 'Audio Clip':
            return len(self.audio_values()) * SAMPLE_SECONDS
        wave = OFFICIAL.get(self.pattern)
        if wave is not None:
            return len(wave.intensities) * SAMPLE_SECONDS
        return float(self.period)

    def has_own_frequencies(self) -> bool:
        """True when the pattern supplies its own Coyote frequencies."""
        return self.pattern in OFFICIAL or (self.pattern == 'Custom' and bool(self.custom_freq_values()))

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


def _slot(time_seconds: float) -> int:
    # Round before flooring so 0.1 s * 4 slots lands on exact slot boundaries.
    return int(round(max(0.0, time_seconds) / SAMPLE_SECONDS, 6))


def envelope(profile: ChannelProfile, time_seconds: float) -> int:
    """Return 0..amplitude, the actual 25 ms slot intensity on the wire."""
    if profile.pattern == 'Audio Clip':
        samples = profile.audio_values()
        if not samples:
            return 0
        index = _slot(time_seconds) % len(samples)
        return max(0, min(100, round(profile.amplitude * samples[index] / 100)))
    wave = OFFICIAL.get(profile.pattern)
    if wave is not None:
        value = wave.intensities[_slot(time_seconds) % len(wave.intensities)]
        return max(0, min(100, round(profile.amplitude * value / 100)))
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


def frequency_at(profile: ChannelProfile, time_seconds: float) -> int:
    """Coyote frequency code for the 25 ms slot at ``time_seconds``."""
    wave = OFFICIAL.get(profile.pattern)
    if wave is not None:
        return wave.frequencies[_slot(time_seconds) % len(wave.frequencies)]
    if profile.pattern == 'Custom':
        freqs = profile.custom_freq_values()
        if freqs:
            cycle = (time_seconds % profile.period) / profile.period
            return freqs[min(len(freqs) - 1, int(cycle * len(freqs)))]
    return profile.frequency


def samples_for_frame(profile: ChannelProfile, frame_index: int) -> tuple[int, int, int, int]:
    return tuple(envelope(profile, (frame_index * 4 + slot) * SAMPLE_SECONDS) for slot in range(4))


def frequencies_for_frame(profile: ChannelProfile, frame_index: int) -> tuple[int, int, int, int]:
    return tuple(frequency_at(profile, (frame_index * 4 + slot) * SAMPLE_SECONDS) for slot in range(4))


def preview_samples(profile: ChannelProfile, count: int = 100) -> list[int]:
    """One complete period, at a display resolution independent from BLE writes."""
    return [envelope(profile, index * profile.duration_seconds() / count) for index in range(count)]


def move_custom_point(values: tuple[int, ...], index: int, value: float) -> tuple[int, ...]:
    """Pure, clamped model for the step editor; never changes timing slots."""
    if not 0 <= index < len(values):
        raise IndexError(index)
    updated = list(values)
    updated[index] = max(0, min(100, round(value)))
    return tuple(updated)


def add_custom_point(values: tuple[int, ...], index: int, value: float) -> tuple[int, ...]:
    if len(values) >= MAX_STEPS:
        raise ValueError(f'Maximum {MAX_STEPS} custom steps')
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

    Official waveforms convert one step per 100 ms frame (exact timing).
    Imported audio is not reduced to steps since that loses timing detail.
    """
    if profile.pattern == 'Audio Clip':
        raise ValueError('Audio clips use their full 25 ms samples and cannot be edited as steps')
    if profile.pattern == 'Custom':
        return profile.custom_values()
    wave = OFFICIAL.get(profile.pattern)
    if wave is not None:
        return tuple(round(sum(wave.intensities[i * 4:i * 4 + 4]) / 4) for i in range(wave.frames))[:MAX_STEPS]
    base = replace(profile, amplitude=100)
    return tuple(envelope(base, i * base.period / count) for i in range(count))


def make_editable(profile: ChannelProfile) -> ChannelProfile:
    """Convert a preset into an editable Custom waveform that sounds/feels the same."""
    if profile.pattern == 'Custom':
        return profile
    points = editable_points(profile)
    wave = OFFICIAL.get(profile.pattern)
    if wave is not None:
        freqs = tuple(wave.frequencies[i * 4] for i in range(len(points)))
        return replace(profile, pattern='Custom', custom=','.join(map(str, points)),
                       custom_freq=','.join(map(str, freqs)), interpolation='Step',
                       period=max(0.2, round(len(points) * 0.1, 3)))
    interp = ('Sine' if profile.pattern in ('Sine', 'Breathing', 'Triangle') else
              'Linear' if profile.pattern == 'Ramp' else 'Step')
    return replace(profile, pattern='Custom', custom=','.join(map(str, points)),
                   interpolation=interp, custom_freq='')


def resize_steps(profile: ChannelProfile, count: int) -> ChannelProfile:
    """Change a Custom waveform's step count, keeping its shape (and frequencies)."""
    count = max(2, min(MAX_STEPS, int(count)))
    values = profile.custom_values()
    freqs = profile.custom_freq_values()

    def resample(seq):
        return tuple(seq[min(len(seq) - 1, int(i * len(seq) / count))] for i in range(count))
    return replace(profile, custom=','.join(map(str, resample(values))),
                   custom_freq=','.join(map(str, resample(freqs))) if freqs else '')


def replace_pattern(profile: ChannelProfile, name: str) -> ChannelProfile:
    """Switch preset, picking the interpolation that matches the preset's shape.

    Used by both the waveform editor and the dashboard quick selector.
    """
    if not is_pattern(name):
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
