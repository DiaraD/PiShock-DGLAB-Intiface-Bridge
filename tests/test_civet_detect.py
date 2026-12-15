"""Civet detection over long, drifting sessions (simulated), calibration and the idle leak test."""
from __future__ import annotations

import math
import random

import pytest

from pishock_bridge.civet_detect import (Calibration, CalibrationRun, Detector, DetectorSettings, LeakRun, Prompt,
                                         compare, evaluate, make_schedule, recommend)

CAL = Calibration(rest=12.0, amplitude=8.0, noise=0.08)


def simulate(minutes, clenches=(), p0=12.0, tau_s=3600.0, amp0=8.0, noise=0.08, shift=None, spikes=(),
             seed=1, sensitivity_follows_pressure=True):
    """10 Hz samples: exponential leak, clenches whose strength falls with the pressure, optional
    position shift (start, kPa, ramp seconds), single-sample spikes."""
    rng = random.Random(seed)
    samples = []
    spike_at = {round(s * 10) for s in spikes}
    for i in range(int(minutes * 600)):
        t = i / 10
        base = p0 * math.exp(-t / tau_s)
        if shift and t > shift[0]:
            base += shift[1] * min(1.0, (t - shift[0]) / shift[2])
        amp = amp0 * (base / p0 if sensitivity_follows_pressure else 1.0)
        c = 0.0
        for start, dur, ramp in clenches:
            if start <= t <= start + dur:
                c = max(c, amp * min(1.0, (t - start) / ramp, (start + dur - t) / 0.4))
        value = base + c + rng.gauss(0, noise)
        if i in spike_at:
            value += 3.0
        samples.append((t, value))
    return samples


def squeezes(samples, calibration=CAL, settings=DetectorSettings()):
    detector = Detector(calibration, settings)
    found, statuses = [], []
    for t, kpa in samples:
        for kind, data in detector.feed(t, kpa):
            if kind == 'squeeze':
                found.append(t)
            elif kind == 'status':
                statuses.append(data)
    return found, statuses, detector


def prompted(minutes, seed=7, ramp=0.6):
    prompts = make_schedule(0.0, minutes, random.Random(seed))
    rng = random.Random(seed + 1)
    return prompts, [(p.t + rng.uniform(0.2, 0.8), p.seconds, ramp) for p in prompts]


def test_two_hours_of_leak_and_a_position_shift_with_adaptation():
    prompts, clenches = prompted(120)
    samples = simulate(120, clenches, shift=(2400, 2.0, 20))
    result = evaluate(samples, prompts, CAL, DetectorSettings())
    assert result['recall'] >= 0.98 and result['extra_per_hour'] <= 1
    fixed = evaluate(samples, prompts, CAL, DetectorSettings(adaptive=False))
    assert fixed['recall'] < 0.8      # without adaptation the fading clenches are missed


def test_idle_two_hours_never_triggers_and_follows_the_leak():
    samples = simulate(120, tau_s=2400)
    found, statuses, detector = squeezes(samples)
    assert found == []
    assert abs(detector.baseline - samples[-1][1]) < 0.3       # baseline kept up with the falling pressure
    assert detector.drift_per_minute() < 0                     # it reports the downward drift
    assert any(s.get('recalibrate') for s in statuses)         # and says when it has fallen a lot


def test_spikes_are_ignored_and_slow_clenches_are_caught():
    spikes = [30 + i * 20 for i in range(20)]
    samples = simulate(10, spikes=spikes, tau_s=1e9)
    assert squeezes(samples)[0] == []
    slow = [(60.0, 6.0, 3.0), (200.0, 5.0, 2.5)]       # a clench that takes 3 s to build
    found, _, _ = squeezes(simulate(5, slow, tau_s=1e9))
    assert len(found) == 2


def test_upward_shift_becomes_the_new_baseline():
    # A +3 kPa sustained shift (just under the trigger) is absorbed; later clenches still count.
    clenches = [(600.0, 3.0, 0.6), (700.0, 3.0, 0.6)]
    samples = simulate(14, clenches, tau_s=1e9, shift=(200, 3.0, 30))
    found, statuses, detector = squeezes(samples)
    assert len(found) == 2
    assert abs(detector.baseline - 15.0) < 0.5


def test_a_large_lasting_shift_ends_as_a_re_baseline_not_an_endless_clench():
    samples = simulate(6, tau_s=1e9, shift=(60, 6.0, 1))
    detector = Detector(CAL)
    relax = []
    for t, kpa in samples:
        relax += [d for k, d in detector.feed(t, kpa) if k == 'relax']
    assert relax and relax[0]['reason'] == 'baseline shift'
    assert not detector.squeezing and abs(detector.baseline - 18.0) < 0.5


def test_trigger_never_drops_into_the_noise():
    noisy = Calibration(rest=5.0, amplitude=1.0, noise=0.2)
    detector = Detector(noisy, DetectorSettings(on=0.35, off=0.18))
    on, off = detector.thresholds()
    assert on >= 4 * 0.2 and off < on


def test_uncalibrated_uses_the_fixed_threshold():
    detector = Detector(None, DetectorSettings(absolute_on_kpa=10))
    events = []
    for i, kpa in enumerate([2, 5, 11, 11, 11, 11, 7, 7, 7, 7, 7]):
        events += [k for k, _ in detector.feed(i / 10, kpa)]
    assert events == ['squeeze', 'relax']


def test_compare_and_recommend_pick_the_variant_that_catches_everything():
    prompts, clenches = prompted(60)
    samples = simulate(60, clenches, tau_s=2400)
    rows = compare(samples, prompts, CAL)
    assert len(rows) == 6
    best = recommend(rows)
    assert best['recall'] == max(r['recall'] for r in rows) and best['adaptive']


# ---------------------------------------------------------------- calibration
def run_calibration(clench_kpa=8.0, rest=12.0, noise=0.08, drift=0.0, seed=3):
    rng = random.Random(seed)
    run = CalibrationRun(start=100.0)
    prompts, out = [], None
    t = 100.0
    while not run.done and t < 200:
        phase = run.prompt(t)['phase']
        value = rest + drift * (t - 100) + rng.gauss(0, noise) + (clench_kpa if phase.startswith('clench') else 0)
        for item in run.feed(t, value):
            if item['phase'] in ('done', 'failed'):
                out = item
            else:
                prompts.append(item['phase'])
        t += 0.1
    return run, prompts, out


def test_calibration_measures_rest_strength_and_noise():
    run, phases, out = run_calibration()
    assert phases == ['rest', 'clench1', 'release1', 'clench2', 'release2', 'clench3', 'release3']
    assert out['phase'] == 'done'
    cal = Calibration.from_dict(out['calibration'])
    assert abs(cal.rest - 12.0) < 0.1 and abs(cal.amplitude - 8.0) < 0.4 and 0.04 < cal.noise < 0.15


def test_calibration_tolerates_a_leak_while_calibrating():
    _run, _p, out = run_calibration(drift=-0.03)      # -1.8 kPa per minute
    assert out['phase'] == 'done'
    assert abs(Calibration.from_dict(out['calibration']).amplitude - 8.0) < 0.6


def test_calibration_refuses_a_clench_it_cannot_see():
    _run, _p, out = run_calibration(clench_kpa=0.2)
    assert out['phase'] == 'failed' and 'too small' in out['error']
    _run, _p, out = run_calibration(clench_kpa=-3.0)
    assert out['phase'] == 'failed' and 'did not rise' in out['error']


def test_calibration_fails_when_readings_stop():
    run = CalibrationRun(start=0.0)
    run.feed(0.0, 10.0)
    assert run.tick(2.0) == []
    assert run.tick(3.5)[0]['phase'] == 'failed'


def test_calibration_from_dict_validates():
    with pytest.raises(ValueError):
        Calibration.from_dict({'rest': 1, 'amplitude': 0, 'noise': 0.1})


# ---------------------------------------------------------------- idle leak test
def test_leak_run_reports_rate_and_slowing():
    run = LeakRun(start=0.0, minutes=30)
    samples = simulate(30.2, tau_s=1800, noise=0.03)
    out = []
    for t, kpa in samples:
        out += run.feed(t, kpa)
    result = out[-1]['leak']
    assert out[-1]['phase'] == 'done'
    assert 6.5 < result['drop_kpa'] < 8.0                 # 12 → ~4.4 kPa over 30 minutes
    assert result['rate_per_min'] < 0 and result['rate_end_per_min'] > result['rate_start_per_min']
    assert 0.25 < result['slowing'] < 0.5                 # an exponential leak slows down
    assert result['jumps'] == 0


def test_leak_run_flags_touches_and_can_stop_early():
    run = LeakRun(start=0.0, minutes=60)
    samples = simulate(5, tau_s=3600, noise=0.02, shift=(150, 2.0, 0.5))
    for t, kpa in samples:
        run.feed(t, kpa)
    out = run.stop_early(samples[-1][0])
    assert out[0]['phase'] == 'done' and out[0]['leak']['jumps'] >= 1
    short = LeakRun(start=0.0, minutes=60)
    short.feed(0.0, 10.0)
    assert short.stop_early(30.0)[0]['phase'] == 'failed'


# ---------------------------------------------------------------- recordings and the replay tool
def test_recording_round_trip_and_replay_tool(tmp_path):
    from pishock_bridge import civet_tune
    from pishock_bridge.civet_detect import load_recording, save_recording
    prompts, clenches = prompted(20)
    samples = simulate(20, clenches, tau_s=2400)
    path = tmp_path / 'test.csv'
    save_recording(path, samples, prompts, CAL, note='test')
    loaded, loaded_prompts, cal = load_recording(path)
    assert len(loaded) == len(samples) and len(loaded_prompts) == len(prompts) and cal == CAL
    lines = []
    assert civet_tune.describe(str(path), out=lines.append) == 0
    assert any(line.startswith('Recommended: sensitivity') for line in lines)
    assert sum(1 for line in lines if line.startswith(('low', 'medium', 'high'))) == 6

    leak = tmp_path / 'leak.csv'
    save_recording(leak, [(i, 10.0 - i * 0.002) for i in range(600)], [], None, note='leak')
    lines = []
    assert civet_tune.describe(str(leak), out=lines.append) == 0
    assert any('Idle leak' in line and '-0.12' in line for line in lines)
