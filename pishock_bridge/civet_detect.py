"""Civet clench detection that holds up over a long session.

The Civet only streams pressure (kPa, every 100 ms). Two things make a fixed
kPa threshold unreliable: the pressure slowly falls (the sensor loses air),
and the resting point shifts with position. So:

* **Calibration** (guided: relax, then clench/release three times) measures
  the resting level, the clench strength ("amplitude") and the resting noise.
* **Level** is measured *relative to a moving baseline*, in units of the
  clench strength: 0 % = relaxed, 100 % = a calibration-strength clench.
* The **baseline** follows falling pressure quickly and rising pressure only
  slowly, and is frozen while clenching and for a moment after release.
  A steady plateau (a shifted zone, not a clench) is taken as the new baseline.
* The **clench strength** adapts to the clenches actually seen (they get
  weaker as pressure drops), but never below a floor, and the trigger never
  gets closer to the noise than a safety margin.
* Short spikes are ignored (a clench must last ``min_on_s``).
* When the signal has faded too far, a 'recalibrate' status is raised.

Without a calibration the detector falls back to a fixed kPa threshold.
Everything is pure Python and time-stamped, so recordings can be replayed
with different settings (see :func:`evaluate` and ``civet_tune``).
"""
from __future__ import annotations

import datetime as dt
import math
import random
import statistics
from collections import deque
from dataclasses import asdict, dataclass, field, replace

SENSITIVITY = {   # (on, off) as a share of the clench strength
    'low': (0.65, 0.35),
    'medium': (0.5, 0.25),
    'high': (0.35, 0.18),
}
MIN_TRIGGER_KPA = 0.3       # never trigger on less than this rise …
NOISE_MARGIN = 4.0          # … or on less than 4 x the resting noise


@dataclass(frozen=True)
class Calibration:
    rest: float          # kPa at rest during calibration
    amplitude: float     # typical clench rise above rest, kPa (> 0)
    noise: float         # standard deviation at rest, kPa
    when: str = ''

    def as_dict(self) -> dict:
        return {k: (round(v, 4) if isinstance(v, float) else v) for k, v in asdict(self).items()}

    @staticmethod
    def from_dict(data: dict) -> 'Calibration':
        cal = Calibration(float(data['rest']), float(data['amplitude']), float(data['noise']),
                          str(data.get('when', ''))[:40])
        if not (-100 <= cal.rest <= 400 and 0.05 <= cal.amplitude <= 300 and 0 <= cal.noise <= 50):
            raise ValueError('Invalid Civet calibration')
        return cal


@dataclass(frozen=True)
class DetectorSettings:
    on: float = 0.5             # clench starts at this share of the clench strength
    off: float = 0.25           # … and ends below this share
    min_on_s: float = 0.2       # shorter rises are spikes
    min_off_s: float = 0.3
    down_tau_s: float = 4.0     # baseline follows falling pressure (leak, release) quickly
    up_tau_s: float = 40.0      # … and small rises (posture) only slowly
    refractory_s: float = 2.0   # baseline frozen this long after a release
    hold_limit_s: float = 45.0  # a 'clench' this long and steady is a shifted zone
    steady_s: float = 15.0      # relaxed and steady this long, away from the baseline → move it there
    adaptive: bool = True       # follow the clench strength actually seen
    adapt: float = 0.25
    adapt_floor: float = 0.35   # never below 35 % of the calibrated strength
    adapt_ceiling: float = 2.0
    weak_ratio: float = 0.5     # suggest recalibrating below 50 % of the calibrated strength
    absolute_on_kpa: float = 10.0   # without calibration only

    @staticmethod
    def for_options(options: dict) -> 'DetectorSettings':
        on, off = SENSITIVITY.get(options.get('sensitivity', 'medium'), SENSITIVITY['medium'])
        return DetectorSettings(on=on, off=off, adaptive=bool(options.get('adaptive', True)),
                                absolute_on_kpa=float(options.get('squeeze_kpa', 10)))


class Detector:
    """Feed (time, kPa) samples; get events: ('squeeze'|'relax'|'status', data)."""

    def __init__(self, calibration: Calibration | None = None, settings: DetectorSettings = DetectorSettings()):
        self.calibration = calibration
        self.settings = settings
        self.baseline: float | None = None
        self.amplitude = calibration.amplitude if calibration else None
        self.squeezing = False
        self.level = 0.0
        self.kpa: float | None = None
        self._candidate: float | None = None
        self._release: float | None = None
        self._start = 0.0
        self._peak = 0.0
        self._last_release = -1e9
        self._last_t: float | None = None
        self._window: deque = deque()          # (t, kpa), last steady_s seconds
        self._next_check = 0.0
        self._history: deque = deque()         # (t, baseline) every 10 s, last 10 min
        self._first_baseline: float | None = None
        self._warned: set[str] = set()
        self.clenches = 0

    # ------------------------------------------------------------ thresholds
    @property
    def calibrated(self) -> bool:
        return self.calibration is not None

    def thresholds(self) -> tuple[float, float]:
        """(on, off) as a rise in kPa above the baseline (absolute kPa when uncalibrated)."""
        s = self.settings
        if not self.calibrated:
            return s.absolute_on_kpa, s.absolute_on_kpa * 0.8
        floor = max(MIN_TRIGGER_KPA, NOISE_MARGIN * self.calibration.noise)
        on = max(s.on * self.amplitude, floor)
        off = min(max(s.off * self.amplitude, floor / 2), on * 0.8)
        return on, off

    def reset_reference(self):
        """After zeroing the sensor: readings jump, so start the drop check and baseline afresh."""
        self.baseline = None
        self._first_baseline = None
        self._history.clear()
        self._window.clear()
        self._warned.discard('dropped')
        if self.squeezing:
            self.squeezing = False

    def configure(self, settings: DetectorSettings):
        """New sensitivity etc.; keeps the learned baseline and strength."""
        self.settings = settings

    # ------------------------------------------------------------ main
    def feed(self, t: float, kpa: float) -> list[tuple[str, dict]]:
        events: list[tuple[str, dict]] = []
        kpa = float(kpa)
        self.kpa = kpa
        dt_s = 0.1 if self._last_t is None else max(0.0, min(1.0, t - self._last_t))
        self._last_t = t
        if self.baseline is None:
            self.baseline = kpa if self.calibrated else 0.0
            self._first_baseline = self.baseline
        self._window.append((t, kpa))
        while self._window and t - self._window[0][0] > self.settings.steady_s:
            self._window.popleft()

        on, off = self.thresholds()
        rise = kpa - self.baseline
        self.level = rise / self.amplitude if self.calibrated else kpa / on
        s = self.settings

        if not self.squeezing:
            if rise >= on:
                self._candidate = t if self._candidate is None else self._candidate
                if t - self._candidate >= s.min_on_s - 1e-9:
                    self.squeezing, self._start, self._peak, self._release = True, self._candidate, rise, None
                    self.clenches += 1
                    events.append(('squeeze', {'kpa': kpa, 'level': round(self.level * 100, 1),
                                               'baseline': round(self.baseline, 3)}))
            else:
                self._candidate = None
            if self.calibrated and self._candidate is None and t - self._last_release >= s.refractory_s:
                if kpa < self.baseline:
                    self.baseline += (kpa - self.baseline) * (1 - math.exp(-dt_s / s.down_tau_s))
                elif rise < on * 0.5:
                    self.baseline += (kpa - self.baseline) * (1 - math.exp(-dt_s / s.up_tau_s))
                if t >= self._next_check:     # a steady plateau away from the baseline: the zone moved
                    self._next_check = t + 1.0
                    shift = self._steady_level(t)
                    if shift is not None and abs(shift - self.baseline) > on * 0.25:
                        events.append(('status', {'baseline_shift': round(shift - self.baseline, 3)}))
                        self.baseline = shift
        else:
            self._peak = max(self._peak, rise)
            if rise <= off:
                self._release = t if self._release is None else self._release
                if t - self._release >= s.min_off_s - 1e-9:
                    events.append(self._end(t, 'released'))
            else:
                self._release = None
                if self.calibrated and t - self._start > s.hold_limit_s and t >= self._next_check:
                    self._next_check = t + 1.0
                    plateau = self._steady_level(t)
                    if plateau is not None:   # held steady far too long: a shifted zone, not a clench
                        events.append(self._end(t, 'baseline shift', adapt=False))
                        events.append(('status', {'baseline_shift': round(plateau - self.baseline, 3)}))
                        self.baseline = plateau
        events += self._track(t)
        return events

    def _steady_level(self, t: float) -> float | None:
        if not self._window or t - self._window[0][0] < self.settings.steady_s * 0.95:
            return None
        values = [v for _t, v in self._window]
        noise = self.calibration.noise if self.calibration else 0.05
        if max(values) - min(values) > max(6 * noise, 0.15 * (self.amplitude or 1.0)):
            return None
        return statistics.fmean(values)

    def _end(self, t: float, reason: str, adapt: bool = True) -> tuple[str, dict]:
        self.squeezing = False
        self._last_release = t
        self._candidate = self._release = None
        s = self.settings
        if self.calibrated and adapt and s.adaptive and self._peak > 0:
            cal = self.calibration.amplitude
            self.amplitude += s.adapt * (self._peak - self.amplitude)
            self.amplitude = min(max(self.amplitude, s.adapt_floor * cal), s.adapt_ceiling * cal)
        return ('relax', {'kpa': self.kpa, 'reason': reason, 'seconds': round(t - self._start, 2),
                          'peak_level': round(self._peak / self.amplitude * 100, 1) if self.calibrated else None})

    def _track(self, t: float) -> list[tuple[str, dict]]:
        if not self.calibrated:
            return []
        if not self._history or t - self._history[-1][0] >= 10:
            self._history.append((t, self.baseline))
            while self._history and t - self._history[0][0] > 600:
                self._history.popleft()
        events = []
        cal = self.calibration.amplitude
        if self.amplitude < self.settings.weak_ratio * cal and 'weak' not in self._warned:
            self._warned.add('weak')
            events.append(('status', {'recalibrate': True,
                                      'reason': 'Clenches now read much weaker than at calibration'}))
        first = self._first_baseline
        dropped = first is not None and (first - self.baseline > 1.5 * cal
                                         or (first > 1.0 and self.baseline < 0.6 * first))
        if dropped and 'dropped' not in self._warned:
            self._warned.add('dropped')
            events.append(('status', {'recalibrate': True,
                                      'reason': 'Pressure has dropped a lot since calibration'}))
        return events

    def drift_per_minute(self) -> float | None:
        """Baseline change over the last ~5 minutes, kPa per minute."""
        if len(self._history) < 3:
            return None
        t1, b1 = self._history[-1]
        t0, b0 = next(((t, b) for t, b in self._history if t1 - t <= 300), self._history[0])
        return None if t1 - t0 < 20 else (b1 - b0) / (t1 - t0) * 60

    def snapshot(self) -> dict:
        return {'calibrated': self.calibrated, 'squeezing': self.squeezing,
                'level': round(self.level * 100, 1) if self.kpa is not None else None,
                'baseline': None if self.baseline is None else round(self.baseline, 3),
                'strength': round(self.amplitude / self.calibration.amplitude * 100) if self.calibrated else None,
                'drift_per_min': (lambda d: None if d is None else round(d, 3))(self.drift_per_minute()),
                'thresholds': [round(v, 3) for v in self.thresholds()],
                'recalibrate': bool(self._warned)}


# ---------------------------------------------------------------- guided calibration
@dataclass
class CalibrationRun:
    """Relax, then clench/release ``reps`` times. Feed samples; read prompts and the result."""
    start: float
    reps: int = 3
    rest_s: float = 6.0
    clench_s: float = 3.0
    release_s: float = 5.0
    phases: list = field(init=False)
    samples: dict = field(init=False, default_factory=dict)
    index: int = field(init=False, default=-1)
    result: Calibration | None = field(init=False, default=None)
    error: str | None = field(init=False, default=None)
    warnings: list = field(init=False, default_factory=list)
    last_sample: float = field(init=False)

    def __post_init__(self):
        self.phases = [('rest', self.rest_s, 'Relax completely and stay still')]
        for rep in range(1, self.reps + 1):
            self.phases += [(f'clench{rep}', self.clench_s, f'Clench as hard as is comfortable and hold ({rep}/{self.reps})'),
                            (f'release{rep}', self.release_s, 'Release and relax')]
        self.last_sample = self.start
        self.ends = []
        t = self.start
        for _name, seconds, _prompt in self.phases:
            t += seconds
            self.ends.append(t)

    @property
    def done(self) -> bool:
        return self.result is not None or self.error is not None

    @property
    def total_s(self) -> float:
        return self.ends[-1] - self.start

    def phase_at(self, t: float) -> int:
        return next((i for i, end in enumerate(self.ends) if t < end), len(self.phases))

    def prompt(self, t: float) -> dict:
        i = min(self.phase_at(t), len(self.phases) - 1)
        name, _seconds, text = self.phases[i]
        return {'phase': name, 'prompt': text, 'seconds_left': round(max(0.0, self.ends[i] - t), 1),
                'step': i + 1, 'steps': len(self.phases), 'progress': round(min(1.0, (t - self.start) / self.total_s), 3)}

    def begin(self, t: float) -> dict:
        """The first prompt (announced once; feed() reports only later changes)."""
        self.index = self.phase_at(t)
        return self.prompt(t)

    def feed(self, t: float, kpa: float) -> list[dict]:
        """Returns prompt updates (on each phase change) and finally the result."""
        if self.done:
            return []
        self.last_sample = t
        out = []
        i = self.phase_at(t)
        if i != self.index:
            self.index = i
            if i < len(self.phases):
                out.append(self.prompt(t))
        if i < len(self.phases):
            self.samples.setdefault(self.phases[i][0], []).append((t, float(kpa)))
        else:
            self._finish()
            out.append(self.outcome())
        return out

    def tick(self, t: float) -> list[dict]:
        if not self.done and t - self.last_sample > 3.0:
            self.error = 'No pressure readings for 3 seconds (is the Civet still connected?)'
            return [self.outcome()]
        return []

    def cancel(self):
        if not self.done:
            self.error = 'Cancelled'

    def outcome(self) -> dict:
        if self.error:
            return {'phase': 'failed', 'error': self.error}
        return {'phase': 'done', 'calibration': self.result.as_dict(), 'warnings': list(self.warnings)}

    def _values(self, name: str, skip_s: float) -> list[float]:
        rows = self.samples.get(name, [])
        if not rows:
            return []
        t0 = rows[0][0]
        return [v for t, v in rows if t - t0 >= skip_s]

    def _finish(self):
        rest = self._values('rest', 1.5)
        if len(rest) < 10:
            self.error = 'Too few readings while relaxed'
            return
        rest_level = statistics.median(rest)
        noise = max(0.02, statistics.pstdev(rest))
        amplitudes, previous = [], rest_level
        for rep in range(1, self.reps + 1):
            clench = sorted(self._values(f'clench{rep}', 0.5))
            after = self._values(f'release{rep}', 1.5)
            if len(clench) < 5 or len(after) < 5:
                self.error = 'Too few readings during the clench/release steps'
                return
            peak = clench[int(len(clench) * 0.9) - 1]
            relaxed = statistics.median(after)
            amplitudes.append(peak - (previous + relaxed) / 2)   # local baseline: drift during calibration cancels
            previous = relaxed
        amplitude = statistics.median(amplitudes)
        if amplitude <= 0:
            self.error = 'Pressure did not rise when you clenched. Check how the Civet sits and try again.'
            return
        if amplitude < max(0.5, 6 * noise):
            self.error = (f'The clench ({amplitude:.2f} kPa) is too small to tell apart from resting noise '
                          f'({noise:.2f} kPa). Check the fit and try again.')
            return
        if min(amplitudes) <= 0 or max(amplitudes) / min(amplitudes) > 2.5:
            self.warnings.append('The three clenches were quite different; consider calibrating again.')
        if noise > 0.5:
            self.warnings.append('The resting reading was unsteady; stay still while relaxing.')
        self.result = Calibration(rest_level, amplitude, noise,
                                  dt.datetime.now().isoformat(timespec='minutes'))


# ---------------------------------------------------------------- prolonged test
@dataclass
class Prompt:
    t: float
    seconds: float


def make_schedule(start: float, minutes: float, rng: random.Random, gap=(20.0, 90.0),
                  clench_s: float = 3.0) -> list[Prompt]:
    prompts, t, end = [], start + 15.0, start + minutes * 60
    while t + clench_s < end:
        prompts.append(Prompt(t, clench_s))
        t += clench_s + rng.uniform(*gap)
    return prompts


def evaluate(samples: list[tuple[float, float]], prompts: list[Prompt], calibration: Calibration | None,
             settings: DetectorSettings) -> dict:
    """Replay samples through a fresh detector and score it against the prompts."""
    detector = Detector(calibration, settings)
    squeezes, shifts = [], 0
    for t, kpa in samples:
        for kind, data in detector.feed(t, kpa):
            if kind == 'squeeze':
                squeezes.append(t)
            elif kind == 'status' and 'baseline_shift' in data:
                shifts += 1
    hit, latencies, used = 0, [], set()
    for prompt in prompts:
        window = (prompt.t - 0.5, prompt.t + prompt.seconds + 2.0)
        match = next((i for i, st in enumerate(squeezes) if i not in used and window[0] <= st <= window[1]), None)
        if match is not None:
            used.add(match)
            hit += 1
            latencies.append(squeezes[match] - prompt.t)
    hours = max(1e-9, (samples[-1][0] - samples[0][0]) / 3600) if samples else 1e-9
    extra = len(squeezes) - len(used)
    return {'prompts': len(prompts), 'detected': hit,
            'recall': round(hit / len(prompts), 3) if prompts else None,
            'extra': extra, 'extra_per_hour': round(extra / hours, 2),
            'latency_s': round(statistics.median(latencies), 2) if latencies else None,
            'shifts': shifts, 'end_strength': (round(detector.amplitude / calibration.amplitude * 100)
                                               if calibration else None),
            'baseline_change': (round(detector.baseline - samples[0][1], 3) if samples and calibration else None)}


VARIANTS = [(name, adaptive) for name in ('low', 'medium', 'high') for adaptive in (True, False)]


def compare(samples, prompts, calibration, base: DetectorSettings | None = None) -> list[dict]:
    """Score every sensitivity × adaptive combination on the same recording."""
    base = base or DetectorSettings()
    rows = []
    for name, adaptive in VARIANTS:
        on, off = SENSITIVITY[name]
        result = evaluate(samples, prompts, calibration, replace(base, on=on, off=off, adaptive=adaptive))
        rows.append({'sensitivity': name, 'adaptive': adaptive, **result})
    return rows


def recommend(rows: list[dict]) -> dict | None:
    """Best variant: catches the most prompts, then the fewest extra triggers, then the least sensitive."""
    order = {'low': 0, 'medium': 1, 'high': 2}
    scored = [r for r in rows if r['recall'] is not None]
    if not scored:
        return None
    return min(scored, key=lambda r: (-r['recall'], r['extra_per_hour'], order[r['sensitivity']], not r['adaptive']))


# ---------------------------------------------------------------- idle leak test
def _slope(points: list[tuple[float, float]]) -> float | None:
    """Least-squares slope (kPa per second)."""
    if len(points) < 3:
        return None
    mt = statistics.fmean(t for t, _ in points)
    mv = statistics.fmean(v for _, v in points)
    den = sum((t - mt) ** 2 for t, _ in points)
    return None if den == 0 else sum((t - mt) * (v - mv) for t, v in points) / den


@dataclass
class LeakRun:
    """Inflated and left untouched: how fast does the pressure fall by itself?"""
    start: float
    minutes: float
    seconds_avg: list = field(default_factory=list)    # one averaged point per second: (t, kPa)
    _bucket: list = field(default_factory=list)
    _bucket_t: float = 0.0
    _progress_t: float = 0.0
    last_sample: float = 0.0
    result: dict | None = None
    error: str | None = None

    def __post_init__(self):
        self.last_sample = self.start
        self._bucket_t = self._progress_t = self.start

    def begin(self, t: float) -> dict:
        self._progress_t = t
        return self.progress(t)

    @property
    def done(self) -> bool:
        return self.result is not None or self.error is not None

    @property
    def end(self) -> float:
        return self.start + self.minutes * 60

    def progress(self, t: float) -> dict:
        return {'phase': 'leak', 'prompt': 'Leave the Civet inflated and untouched',
                'seconds_left': round(max(0.0, self.end - t)), 'progress': round(min(1.0, (t - self.start) / (self.end - self.start)), 3),
                'kpa': self.seconds_avg[-1][1] if self.seconds_avg else None}

    def feed(self, t: float, kpa: float) -> list[dict]:
        if self.done:
            return []
        self.last_sample = t
        if t - self._bucket_t >= 1.0 and self._bucket:
            self.seconds_avg.append((self._bucket_t + 0.5, statistics.fmean(self._bucket)))
            self._bucket, self._bucket_t = [], t
        self._bucket.append(float(kpa))
        if t >= self.end:
            self._finish()
            return [self.outcome()]
        if t - self._progress_t >= 10:
            self._progress_t = t
            return [self.progress(t)]
        return []

    def tick(self, t: float) -> list[dict]:
        if not self.done and t - self.last_sample > 60:
            self.error = 'No pressure readings for a minute (is the Civet still connected?)'
            return [self.outcome()]
        return []

    def stop_early(self, t: float) -> list[dict]:
        """Finish now with what was recorded (at least 2 minutes)."""
        if self.done:
            return []
        if len(self.seconds_avg) < 120:
            self.error = 'Stopped before 2 minutes were recorded'
        else:
            self._finish()
        return [self.outcome()]

    def cancel(self):
        if not self.done:
            self.error = 'Cancelled'

    def outcome(self) -> dict:
        if self.error:
            return {'phase': 'failed', 'error': self.error}
        return {'phase': 'done', 'leak': self.result}

    def _finish(self):
        pts = self.seconds_avg
        if len(pts) < 60:
            self.error = 'Too few readings'
            return
        n = len(pts)
        first, last = pts[: max(3, n // 5)], pts[-max(3, n // 5):]
        start_kpa, end_kpa = statistics.fmean(v for _, v in pts[:10]), statistics.fmean(v for _, v in pts[-10:])
        rate = _slope(pts) * 60
        rate_start, rate_end = _slope(first) * 60, _slope(last) * 60
        steps = [abs(b[1] - a[1]) for a, b in zip(pts, pts[1:])]
        typical = statistics.median(steps) if steps else 0.0
        jumps = sum(1 for s in steps if s > max(0.3, 10 * typical))
        minutes = (pts[-1][0] - pts[0][0]) / 60
        self.result = {
            'minutes': round(minutes, 1), 'start_kpa': round(start_kpa, 3), 'end_kpa': round(end_kpa, 3),
            'drop_kpa': round(start_kpa - end_kpa, 3),
            'drop_pct': round((start_kpa - end_kpa) / start_kpa * 100, 1) if start_kpa > 0.5 else None,
            'rate_per_min': round(rate, 4), 'rate_start_per_min': round(rate_start, 4),
            'rate_end_per_min': round(rate_end, 4),
            'slowing': (round(rate_end / rate_start, 2) if rate_start < -1e-4 else None),
            'per_hour': round(rate * 60, 3), 'jumps': jumps,
            'when': dt.datetime.now().isoformat(timespec='minutes')}


# ---------------------------------------------------------------- prompted test (prolonged)
@dataclass
class PromptedTest:
    """Prompts a clench at random times for ``minutes`` and records everything.

    At the end the recording is replayed with every sensitivity/adaptive
    combination (:func:`compare`) and the best one is recommended.
    """
    start: float
    minutes: float
    calibration: Calibration
    seed: int | None = None
    prompts: list = field(init=False)
    samples: list = field(init=False, default_factory=list)
    _announced: int = field(init=False, default=-1)
    _state: str = field(init=False, default='')
    last_sample: float = field(init=False, default=0.0)
    result: dict | None = field(init=False, default=None)
    error: str | None = field(init=False, default=None)

    def __post_init__(self):
        self.prompts = make_schedule(self.start, self.minutes, random.Random(self.seed))
        self.last_sample = self.start

    @property
    def done(self) -> bool:
        return self.result is not None or self.error is not None

    @property
    def end(self) -> float:
        return self.start + self.minutes * 60

    def _status(self, t: float) -> tuple[str, str, float]:
        for i, p in enumerate(self.prompts):
            if p.t <= t < p.t + p.seconds:
                return f'clench{i}', 'Clench now and hold', p.t + p.seconds - t
            if t < p.t:
                return f'wait{i}', 'Relax. Only clench when asked', p.t - t
        return 'wait-end', 'Relax. Almost done', self.end - t

    def _announce(self, t: float, force: bool = False) -> list[dict]:
        state, prompt, left = self._status(t)
        if state == self._state and not force:
            return []
        self._state = state
        done_prompts = sum(1 for p in self.prompts if p.t <= t)
        return [{'phase': 'clench' if state.startswith('clench') else 'wait', 'prompt': prompt,
                 'seconds_left': round(left, 1), 'prompt_number': done_prompts, 'prompts': len(self.prompts),
                 'progress': round((t - self.start) / (self.end - self.start), 3)}]

    def begin(self, t: float) -> dict:
        return self._announce(t, force=True)[0]

    def feed(self, t: float, kpa: float) -> list[dict]:
        if self.done:
            return []
        self.last_sample = t
        self.samples.append((t, float(kpa)))
        if t >= self.end:
            self._finish()
            return [self.outcome()]
        return self._announce(t)

    def tick(self, t: float) -> list[dict]:
        if not self.done and t - self.last_sample > 10:
            self.error = 'No pressure readings for 10 seconds (is the Civet still connected?)'
            return [self.outcome()]
        return []

    def stop_early(self, t: float) -> list[dict]:
        if self.done:
            return []
        given = [p for p in self.prompts if p.t + p.seconds <= t]
        if len(given) < 5:
            self.error = 'Stopped before 5 prompts were given'
        else:
            self.prompts = given
            self._finish()
        return [self.outcome()]

    def cancel(self):
        if not self.done:
            self.error = 'Cancelled'

    def outcome(self) -> dict:
        if self.error:
            return {'phase': 'failed', 'error': self.error}
        return {'phase': 'done', **self.result}

    def _finish(self):
        rows = compare(self.samples, self.prompts, self.calibration)
        self.result = {'rows': rows, 'recommended': recommend(rows),
                       'minutes': round((self.samples[-1][0] - self.start) / 60, 1) if self.samples else 0}


# ---------------------------------------------------------------- recordings
def save_recording(path, samples, prompts, calibration: Calibration | None, note: str = '') -> None:
    """CSV: a 'calibration' row (JSON), 'prompt' rows (t, seconds) and 'sample' rows (t, kPa)."""
    import csv
    import json
    from pathlib import Path
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    t0 = samples[0][0] if samples else 0.0
    with path.open('w', newline='', encoding='utf-8') as handle:
        writer = csv.writer(handle)
        writer.writerow(['kind', 't', 'value', 'extra'])
        writer.writerow(['calibration', '', json.dumps(calibration.as_dict()) if calibration else '', note])
        for p in prompts:
            writer.writerow(['prompt', f'{p.t - t0:.2f}', f'{p.seconds:.2f}', ''])
        for t, kpa in samples:
            writer.writerow(['sample', f'{t - t0:.2f}', f'{kpa:.3f}', ''])


def load_recording(path):
    """→ (samples, prompts, calibration or None)."""
    import csv
    import json
    samples, prompts, calibration = [], [], None
    with open(path, newline='', encoding='utf-8') as handle:
        for row in csv.DictReader(handle):
            kind = row.get('kind')
            if kind == 'sample':
                samples.append((float(row['t']), float(row['value'])))
            elif kind == 'prompt':
                prompts.append(Prompt(float(row['t']), float(row['value'])))
            elif kind == 'calibration' and row.get('value'):
                calibration = Calibration.from_dict(json.loads(row['value']))
    return samples, prompts, calibration
