"""Pure analysis of PawPrint event logs (CSV rows from pawprint.read_log).

Every function takes only log rows: everything a result depends on (segment
boundaries, tallies, operator observations) is written into the log as marker
rows, so any run can be re-analysed later from its CSV alone.

Marker conventions (source = "marker"):
  segment_start / segment_end   note = segment name, e.g. "k:trigger:fast"
  tally                         note = "<segment>=<count>"
  observation                   note = "<key>=<value>"  (yes/no/number/text)
  release                       note = segment name (test g)
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field

from ..pawprint import byte_to_voltage, voltage_to_byte

DEFAULT_WINDOW_V = (0.77, 1.40)   # bytes 88..160, assumed until test c passes
K_SETS = ("slow", "normal", "fast")
AB_WIDTHS_MS = (500, 300, 200, 150, 100, 50)
STOP_TRIALS = 3
G_HOLDS = 10
I_COLORS = ("green", "white", "purple", "blue", "cyan", "red", "yellow")


@dataclass
class Analysis:
    result: str                    # pass | fail | inconclusive
    summary: str
    measured: dict = field(default_factory=dict)


# ------------------------------------------------------------------ helpers
def segments(rows) -> dict[str, tuple[float, float]]:
    starts, out = {}, {}
    for row in rows:
        if row["source"] != "marker":
            continue
        if row["kind"] == "segment_start":
            starts[row["note"]] = row["t_mono"]
        elif row["kind"] == "segment_end" and row["note"] in starts:
            out[row["note"]] = (starts.pop(row["note"]), row["t_mono"])
    return out


def marker_values(rows, kind: str) -> dict[str, str]:
    """``key=value`` notes of one marker kind; later markers override earlier ones."""
    values = {}
    for row in rows:
        if row["source"] == "marker" and row["kind"] == kind and "=" in (row["note"] or ""):
            key, value = row["note"].split("=", 1)
            values[key.strip()] = value.strip()
    return values


def marker_times(rows, kind: str) -> dict[str, float]:
    return {row["note"]: row["t_mono"] for row in rows
            if row["source"] == "marker" and row["kind"] == kind}


def window(rows, t0: float, t1: float, *, button: str | None = None, kind: str | None = None,
           source: str = "rx", event_id: int | None = None) -> list[dict]:
    out = []
    for row in rows:
        if row["source"] != source or not t0 <= row["t_mono"] <= t1:
            continue
        if button is not None and row["button"] != button:
            continue
        if kind is not None and row["kind"] != kind:
            continue
        if event_id is not None and row["event_id"] != event_id:
            continue
        out.append(row)
    return out


def _int(value, default=None):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _yes(value) -> bool | None:
    text = str(value or "").strip().lower()
    if text in ("y", "yes", "true", "1"):
        return True
    if text in ("n", "no", "false", "0"):
        return False
    return None


def _edge_pairs(triggers, cancels):
    """Pair each 0x5A with the first 0x5B after it and before the next 0x5A."""
    times_c = sorted(r["t_mono"] for r in cancels)
    times_t = sorted(r["t_mono"] for r in triggers)
    pairs, unpaired = [], 0
    for i, t in enumerate(times_t):
        nxt = times_t[i + 1] if i + 1 < len(times_t) else float("inf")
        match = next((c for c in times_c if t <= c < nxt), None)
        if match is None:
            unpaired += 1
        else:
            pairs.append(match - t)
    return pairs, unpaired


def _raw_presses(raw_rows) -> list[float]:
    """Press durations (s) from D0 rows: runs of consecutive 'pressed' samples."""
    durations, start, last = [], None, None
    for row in sorted(raw_rows, key=lambda r: r["t_mono"]):
        pressed = bool(row["pressed"])
        if pressed and start is None:
            start = row["t_mono"]
        if not pressed and start is not None:
            durations.append(max(row["t_mono"] - start, 0.1))
            start = None
        last = row["t_mono"]
    if start is not None and last is not None:
        durations.append(max(last - start + 0.1, 0.1))
    return durations


def _ms(values):
    return [round(v * 1000) for v in values]


# ------------------------------------------------------------------ test k
def analyse_k(rows, button: str = "B2") -> Analysis:
    segs, tallies = segments(rows), marker_values(rows, "tally")
    measured, problems = {}, []
    both_edges, no_misses, complete = True, True, True
    for name in K_SETS:
        seg, tally = f"k:trigger:{name}", _int(tallies.get(f"k:trigger:{name}"))
        if seg not in segs or tally is None:
            complete = False
            continue
        t0, t1 = segs[seg]
        trig = window(rows, t0, t1 + 1.0, button=button, kind="trigger")
        canc = window(rows, t0, t1 + 1.0, button=button, kind="cancel")
        trig = [r for r in trig if r["t_mono"] <= t1]
        pairs, unpaired = _edge_pairs(trig, canc)
        entry = {"tally": tally, "presses": len(trig), "releases": len(canc), "unpaired": unpaired,
                 "missed": tally - len(trig)}
        if pairs:
            entry["press_ms_min"] = min(_ms(pairs))
            entry["press_ms_median"] = round(statistics.median(pairs) * 1000)
        measured[f"trigger_{name}"] = entry
        if not trig or len(canc) < len(trig) or unpaired:
            both_edges = False
        if len(trig) != tally:
            no_misses = False
            problems.append(f"trigger mode, {name}: {len(trig)} of {tally} presses reported")
    for name in K_SETS:
        seg, tally = f"k:raw:{name}", _int(tallies.get(f"k:raw:{name}"))
        if seg not in segs or tally is None:
            complete = False
            continue
        t0, t1 = segs[seg]
        presses = _raw_presses(window(rows, t0, t1, button=button, kind="raw"))
        entry = {"tally": tally, "presses": len(presses), "missed": tally - len(presses)}
        if presses:
            entry["press_ms_min"] = min(_ms(presses))
        measured[f"raw_{name}"] = entry
    measured["both_edges_reported"] = both_edges if complete else None
    if not complete:
        return Analysis("inconclusive", "Test k is incomplete: a set or its tally is missing from the log.", measured)
    raw_missed = sum(measured[f"raw_{n}"]["missed"] for n in K_SETS if f"raw_{n}" in measured)
    raw_note = (f" Raw mode (100 ms poll) missed {raw_missed} press(es), as expected for quick taps."
                if raw_missed > 0 else "")
    if both_edges and no_misses:
        return Analysis("pass", "Press and release are both reported in trigger mode and no press was missed. "
                                "Timing-based grading and the audit pulse may be turned on." + raw_note, measured)
    if not both_edges:
        return Analysis("fail", "Trigger mode does not report every release (0x5B). Press length cannot be "
                                "measured from events; the fallback stays." + raw_note, measured)
    return Analysis("fail", "Trigger mode missed presses (" + "; ".join(problems) + "). The fallback stays."
                    + raw_note, measured)


# ------------------------------------------------------------------ test c
def recommend_window(v_open: float, v_low: float, margin: float = 0.2) -> tuple[int, int] | None:
    """Voltage-trigger window around the idle level, as protocol bytes, or None."""
    lo = voltage_to_byte(max(v_open - 0.28, 0.0))
    hi = voltage_to_byte(min(v_open + 0.35, 2.03))
    lo_v, hi_v = byte_to_voltage(lo), byte_to_voltage(hi)
    if v_open - lo_v < margin or hi_v - v_open < margin or lo_v - v_low < margin:
        return None
    return lo, hi


def analyse_c(rows, button: str = "B6") -> Analysis:
    segs = segments(rows)
    medians = {}
    for name in ("open", "10k", "470"):
        seg = f"c:{name}"
        if seg not in segs:
            return Analysis("inconclusive", f"Test c is incomplete: segment {seg} is missing.")
        t0, t1 = segs[seg]
        volts = [r["voltage"] for r in window(rows, t0, t1, button=button, kind="raw") if r["voltage"] is not None]
        if len(volts) < 10:
            return Analysis("inconclusive", f"Too few raw readings during {seg} ({len(volts)}); is B6 in raw mode?")
        medians[name] = statistics.median(volts)
    v_open, v10, v470 = medians["open"], medians["10k"], medians["470"]
    measured = {"v_open": round(v_open, 3), "v_10k": round(v10, 3), "v_470": round(v470, 3)}
    if v_open < 0.5:
        return Analysis("inconclusive", f"With nothing connected B6 reads {v_open:.2f} V in raw mode, so raw mode "
                        "does not seem to enable the pull-up. The documented values stay assumed.", measured)
    if not 0 < v10 < v_open:
        return Analysis("fail", "The 10 kΩ reading is not below the open reading; check the test plug wiring "
                        "(CC1 vs CC2 orientation).", measured)
    r_th = 10_000 * (v_open / v10 - 1)
    predicted_470 = v_open * 470 / (r_th + 470)
    tolerance = 0.07 + 0.05 * v_open
    measured.update({"r_th_ohm": round(r_th), "v_470_predicted": round(predicted_470, 3),
                     "i_short_ma": round(v_open / r_th * 1000, 3)})
    win = recommend_window(v_open, v470)
    if win is not None:
        measured.update({"window_low_byte": win[0], "window_high_byte": win[1],
                         "window_low_v": byte_to_voltage(win[0]), "window_high_v": byte_to_voltage(win[1])})
    checks = [
        (0.85 <= v_open <= 1.30, f"idle {v_open:.2f} V is outside 0.85–1.30 V"),
        (2000 <= r_th <= 5000, f"source resistance {r_th:.0f} Ω is outside 2–5 kΩ"),
        (abs(v470 - predicted_470) <= tolerance, f"470 Ω reading {v470:.2f} V differs from the predicted "
                                                 f"{predicted_470:.2f} V"),
        (v470 <= 0.30, f"470 Ω pulls the pin only to {v470:.2f} V (needs ≤ 0.30 V)"),
        (win is not None, "no voltage window leaves 0.2 V of margin on every side"),
    ]
    failed = [why for ok, why in checks if not ok]
    if failed:
        return Analysis("fail", "Pull-up check failed: " + "; ".join(failed) + ".", measured)
    return Analysis("pass", f"Idle {v_open:.2f} V, source {r_th / 1000:.2f} kΩ (short-circuit current "
                    f"{measured['i_short_ma']:.2f} mA), 470 Ω pulls to {v470:.2f} V. Window "
                    f"{measured['window_low_v']:.2f}–{measured['window_high_v']:.2f} V.", measured)


# ------------------------------------------------------------------ test a/b
def analyse_ab(rows, button: str = "B6") -> Analysis:
    segs, tallies = segments(rows), marker_values(rows, "tally")
    per_width = {}
    for width in AB_WIDTHS_MS:
        seg = f"ab:{width}"
        tally = _int(tallies.get(seg))
        if seg not in segs or tally is None:
            continue
        t0, t1 = segs[seg]
        trig = window(rows, t0, t1, button=button, kind="trigger")
        canc = window(rows, t0, t1 + 1.0, button=button, kind="cancel")
        pairs, unpaired = _edge_pairs(trig, canc)
        per_width[width] = {"tally": tally, "detected": len(trig), "unpaired": unpaired,
                            "rate": round(len(trig) / tally, 3) if tally else None,
                            "low_ms_median": round(statistics.median(pairs) * 1000) if pairs else None}
    if not per_width:
        return Analysis("inconclusive", "No pulse bursts in the log.")
    exact = {w for w, e in per_width.items() if e["detected"] == e["tally"] and e["unpaired"] == 0}
    tested = sorted(per_width)
    min_reliable = None
    for width in tested:
        if all(w in exact for w in tested if w >= width):
            min_reliable = width
            break
    measured = {"widths": {str(w): per_width[w] for w in tested}, "min_reliable_ms": min_reliable}
    partial = [w / per_width[w]["rate"] for w in tested
               if per_width[w]["rate"] and 0 < per_width[w]["rate"] < 1]
    if partial:
        measured["sampling_ms_estimate"] = round(statistics.median(partial))
    delays = [per_width[w]["low_ms_median"] - w for w in exact if per_width[w]["low_ms_median"] is not None]
    if delays:
        measured["cancel_delay_ms_estimate"] = round(statistics.median(delays))
    if min_reliable is None:
        return Analysis("fail", "Not even the longest tested pulse registered every time.", measured)
    t_tick = max(300, 3 * min_reliable)
    measured["t_tick_ms"] = t_tick
    if t_tick > 500:
        return Analysis("fail", f"Shortest reliable pulse {min_reliable} ms gives T_tick {t_tick} ms, too long "
                        "for 1 Hz ticks.", measured)
    return Analysis("pass", f"Shortest reliable pulse {min_reliable} ms; T_tick = {t_tick} ms.", measured)


# ------------------------------------------------------------------ test f
def analyse_f(rows, button: str = "B6", period: float = 1.0, tolerance: float = 0.2) -> Analysis:
    segs = segments(rows)
    if "f:run" not in segs:
        return Analysis("inconclusive", "Segment f:run is missing.")
    t0, t1 = segs["f:run"]
    trig = window(rows, t0, t1, button=button, kind="trigger")
    canc = window(rows, t0, t1 + 1.0, button=button, kind="cancel")
    times = sorted(r["t_mono"] for r in trig)
    if len(times) < 10:
        return Analysis("inconclusive", f"Only {len(times)} ticks seen; is the box plugged in and ticking?")
    intervals = [b - a for a, b in zip(times, times[1:])]
    deviations = [abs(i - period) for i in intervals]
    _, unpaired = _edge_pairs(trig, canc)
    missing = sum(1 for i in intervals if i > period * 1.5)
    measured = {"ticks": len(times), "duration_s": round(t1 - t0, 1),
                "mean_interval_ms": round(statistics.mean(intervals) * 1000, 1),
                "stdev_ms": round(statistics.pstdev(intervals) * 1000, 1),
                "max_deviation_ms": round(max(deviations) * 1000), "missing_ticks": missing,
                "unpaired": unpaired}
    expected = int((t1 - t0) / period)
    if missing or unpaired or max(deviations) > tolerance or len(times) < expected - 2:
        return Analysis("fail", f"Ticks are not even enough: max deviation {measured['max_deviation_ms']} ms, "
                        f"{missing} gap(s), {unpaired} tick(s) without 0x5B.", measured)
    return Analysis("pass", f"{len(times)} ticks, max deviation {measured['max_deviation_ms']} ms "
                    f"(limit {round(tolerance * 1000)} ms).", measured)


# ------------------------------------------------------------------ test g
def analyse_g(rows, button: str = "B6") -> Analysis:
    segs, releases = segments(rows), marker_times(rows, "release")
    holds = [f"g:hold{i}" for i in range(1, G_HOLDS + 1)]
    if not all(h in segs for h in holds):
        return Analysis("inconclusive", f"Test g is incomplete ({sum(h in segs for h in holds)} of {G_HOLDS} holds).")
    per_hold, repeats, missing_cancel, no_trigger = {}, 0, 0, 0
    for hold in holds:
        t0, t1 = segs[hold]
        trig = window(rows, t0, t1, button=button, kind="trigger")
        canc = window(rows, t0, t1, button=button, kind="cancel")
        released = releases.get(hold)
        cancel_after = [c for c in canc if released is None or c["t_mono"] >= released - 0.3]
        per_hold[hold] = {"triggers": len(trig), "cancels": len(canc)}
        repeats += len(trig) > 1
        no_trigger += len(trig) == 0
        missing_cancel += len(trig) >= 1 and not cancel_after
    measured = {"holds": per_hold, "holds_with_repeats": repeats, "holds_without_trigger": no_trigger,
                "holds_without_cancel": missing_cancel}
    if no_trigger:
        return Analysis("inconclusive", f"{no_trigger} hold(s) produced no trigger; check the switch and the window.",
                        measured)
    if repeats or missing_cancel:
        return Analysis("fail", f"{repeats} hold(s) gave repeated 0x5A, {missing_cancel} hold(s) had no 0x5B "
                        "on release.", measured)
    return Analysis("pass", "Each excursion gave exactly one 0x5A, and 0x5B arrived on every release.", measured)


# ------------------------------------------------------------------ test i
def analyse_i(rows, button: str = "B6") -> Analysis:
    segs, obs = segments(rows), marker_values(rows, "observation")
    measured, changed, quiet = {}, [], []
    for color in I_COLORS:
        seg = f"i:{color}"
        answer = _yes(obs.get(seg))
        if seg not in segs or answer is None:
            return Analysis("inconclusive", f"Test i is incomplete: no answer for {color}.", measured)
        t0, t1 = segs[seg]
        ticks = len(window(rows, t0, t1, button=button, kind="trigger"))
        measured[color] = {"light_unchanged": answer, "ticks": ticks}
        if ticks < 5:
            quiet.append(color)
        if not answer:
            changed.append(color)
    if quiet:
        return Analysis("inconclusive", "Too few ticks while showing " + ", ".join(quiet) + ".", measured)
    if changed:
        return Analysis("fail", "Ticks changed the light while showing " + ", ".join(changed)
                        + "; the console must resend the light state.", measured)
    return Analysis("pass", "Ticks never changed the light; no resend needed.", measured)


# ------------------------------------------------------------------ STOP
def analyse_stop(rows) -> Analysis:
    obs = marker_values(rows, "observation")
    trials = [_yes(obs.get(f"stop:trial{i}")) for i in range(1, STOP_TRIALS + 1)]
    short = _yes(obs.get("short:honoured"))
    measured = {"trials_cut_early": trials, "short_pulse_honoured": short}
    if any(t is None for t in trials):
        return Analysis("inconclusive", "Not every STOP trial has an answer.", measured)
    short_note = (" A 300 ms pulse was honoured, so the session pulse may be shortened." if short
                  else " A 300 ms pulse was not clearly honoured; the session pulse stays 1000 ms.")
    if all(trials):
        return Analysis("pass", "STOP cut a running pulse in every trial." + short_note, measured)
    return Analysis("fail", f"STOP cut the pulse in {sum(trials)} of {STOP_TRIALS} trials; a stop is still "
                    "assumed to land up to one pulse late." + short_note, measured)


# ------------------------------------------------------------------ crash
def analyse_crash(rows, kinds=("opossum", "coyote")) -> Analysis:
    obs = marker_values(rows, "observation")
    measured, excluded, untested = {}, [], []
    for kind in kinds:
        if _yes(obs.get(f"crash:{kind}:not_used")):
            measured[kind] = "not used in sessions"
            continue
        running = _yes(obs.get(f"crash:{kind}:running"))
        seconds = obs.get(f"crash:{kind}:seconds")
        if running is None or seconds is None:
            untested.append(kind)
            continue
        try:
            secs = float(seconds)
        except ValueError:
            secs = None          # "no": still running
        stopped = running and secs is not None and secs <= 2.0
        measured[kind] = {"was_running": running, "stop_seconds": secs, "ok": stopped}
        if not running:
            untested.append(kind)
        elif not stopped:
            excluded.append(kind)
    measured["excluded"] = excluded
    if untested:
        return Analysis("inconclusive", "Not tested yet: " + ", ".join(untested) + ".", measured)
    if excluded:
        return Analysis("fail", "Kept running after the crash: " + ", ".join(excluded)
                        + ". Exclude it from sessions.", measured)
    return Analysis("pass", "Every controller in use stopped within 2 s of the crash.", measured)


# ------------------------------------------------------------------ test j
def analyse_j(rows) -> Analysis:
    segs = segments(rows)
    if "j:run" not in segs:
        return Analysis("inconclusive", "Segment j:run is missing.")
    t0, t1 = segs["j:run"]
    per_button = {}
    for row in window(rows, t0, t1, kind="battery"):
        per_button.setdefault(row["button"], []).append(row["battery"])
    if not per_button:
        return Analysis("inconclusive", "No battery messages were logged.")
    measured, scales, moved = {}, set(), False
    for button, values in sorted(per_button.items()):
        values = [v for v in values if v is not None]
        changes = sum(1 for a, b in zip(values, values[1:]) if a != b)
        first, low, high = values[0], min(values), max(values)
        if high <= 100 and first >= 90:
            scale = "percent"
        elif 30 <= low and high <= 45:
            scale = "volts_x10"
        else:
            scale = "unknown"
        scales.add(scale)
        moved |= values[-1] < first
        measured[button] = {"first": first, "last": values[-1], "min": low, "max": high, "changes": changes,
                            "scale_guess": scale}
    if len(scales) != 1 or "unknown" in scales:
        return Analysis("inconclusive", "The battery byte's scale could not be identified: "
                        + ", ".join(sorted(scales)) + ".", measured)
    if not moved:
        return Analysis("inconclusive", "The battery byte did not fall during the run; a longer run is needed.",
                        measured)
    scale = scales.pop()
    measured["scale"] = scale
    measured["threshold_50pct"] = 50 if scale == "percent" else 37
    note = ("" if scale == "percent" else
            " The threshold 37 (3.7 V) is approximate; confirm it against a full discharge.")
    return Analysis("pass", f"The battery byte looks like {scale.replace('_x10', ' × 10')}; "
                    f"the 50 % threshold is {measured['threshold_50pct']}." + note, measured)


# ------------------------------------------------------------------ test h
def analyse_h(rows, button: str = "B6") -> Analysis:
    segs, obs = segments(rows), marker_values(rows, "observation")
    if "h:plugged" not in segs or "h:unplugged" not in segs:
        return Analysis("inconclusive", "Test h is incomplete (plugged and unplugged phases needed).")
    unchanged = _yes(obs.get("h:light_unchanged"))
    measured, problems = {}, []
    for phase in ("plugged", "unplugged"):
        t0, t1 = segs[f"h:{phase}"]
        battery = [r["battery"] for r in window(rows, t0, t1, button=button, kind="battery")
                   if r["battery"] is not None]
        disconnects = len(window(rows, t0, t1, button=button, kind="disconnected", source="state"))
        triggers = len(window(rows, t0, t1, button=button, kind="trigger"))
        measured[phase] = {"battery_first": battery[0] if battery else None,
                           "battery_last": battery[-1] if battery else None,
                           "disconnects": disconnects, "triggers": triggers,
                           "minutes": round((t1 - t0) / 60, 1)}
        if disconnects:
            problems.append(f"{disconnects} disconnect(s) while {phase}")
    plugged, unplugged = measured["plugged"], measured["unplugged"]
    if plugged["battery_first"] is not None and plugged["battery_last"] > plugged["battery_first"]:
        problems.append("the battery reading rose while the box was plugged in")
    if unplugged["triggers"]:
        problems.append(f"{unplugged['triggers']} trigger(s) with the box unplugged")
    if unchanged is None:
        return Analysis("inconclusive", "No answer recorded for the light.", measured)
    if not unchanged:
        problems.append("the light or behaviour changed while plugged in")
    measured["light_unchanged"] = unchanged
    if problems:
        return Analysis("fail", "The box affects B6: " + "; ".join(problems) + ".", measured)
    return Analysis("pass", "No effect seen: no disconnects, no battery rise, light unchanged.", measured)


ANALYSERS = {"k": analyse_k, "c": analyse_c, "ab": analyse_ab, "f": analyse_f, "g": analyse_g,
             "i": analyse_i, "stop": analyse_stop, "crash": analyse_crash, "j": analyse_j, "h": analyse_h}


def analyse(test_id: str, rows) -> Analysis:
    return ANALYSERS[test_id](rows)
