"""Replay a Civet recording and compare detector settings.

    python -m pishock_bridge.civet_tune <recording.csv>

Recordings come from the Civet's *Prolonged test* and *Idle leak test*
(saved in the 'civet_logs' folder next to settings.json). A prompted test is
scored for every sensitivity × adaptive combination; a leak recording is
summarised (drop, rate, whether it slows down).
"""
from __future__ import annotations

import argparse
import sys

from .civet_detect import LeakRun, compare, load_recording, recommend


def describe(path: str, out=print) -> int:
    samples, prompts, calibration = load_recording(path)
    if not samples:
        out('No samples in this recording.')
        return 1
    minutes = (samples[-1][0] - samples[0][0]) / 60
    out(f'{path}: {len(samples)} readings over {minutes:.1f} min, {len(prompts)} prompts.')
    if not prompts:
        run = LeakRun(start=samples[0][0], minutes=minutes + 1)
        for t, kpa in samples:
            run.feed(t, kpa)
        result = run.stop_early(samples[-1][0])[0]
        if result['phase'] != 'done':
            out(result['error'])
            return 1
        leak = result['leak']
        pct = '' if leak['drop_pct'] is None else ', {} %'.format(leak['drop_pct'])
        out(f"Idle leak: {leak['start_kpa']} → {leak['end_kpa']} kPa (drop {leak['drop_kpa']} kPa{pct}), "
            f"{leak['rate_per_min']} kPa/min on average.")
        out(f"Rate at the start {leak['rate_start_per_min']} kPa/min, at the end {leak['rate_end_per_min']} kPa/min"
            + (f" (it slows to {leak['slowing']:.0%})." if leak['slowing'] is not None else '.'))
        if leak['jumps']:
            out(f"{leak['jumps']} sudden jumps: it was probably touched or moved; the rate may be off.")
        return 0
    if calibration is None:
        out('This prompted recording has no calibration; it cannot be scored.')
        return 1
    rows = compare(samples, prompts, calibration)
    out(f"{'sensitivity':<12}{'adaptive':<10}{'caught':>8}{'extra/h':>9}{'latency':>9}{'end strength':>14}")
    for r in rows:
        adaptive = 'yes' if r['adaptive'] else 'no'
        latency = '' if r['latency_s'] is None else '{} s'.format(r['latency_s'])
        out(f"{r['sensitivity']:<12}{adaptive:<10}{r['detected']:>4}/{r['prompts']:<3}"
            f"{r['extra_per_hour']:>9}{latency:>9}{r['end_strength']:>13}%")
    best = recommend(rows)
    if best:
        out(f"Recommended: sensitivity {best['sensitivity']}, adaptive {'on' if best['adaptive'] else 'off'}.")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog='python -m pishock_bridge.civet_tune', description=__doc__.split('\n\n')[0])
    parser.add_argument('recording')
    args = parser.parse_args(argv)
    try:
        return describe(args.recording)
    except (OSError, ValueError, KeyError) as exc:
        print(f'Could not read {args.recording}: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
