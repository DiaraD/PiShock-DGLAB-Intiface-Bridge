"""Pure analysis of PawPrint event logs (CSV rows from pawprint.read_log).

Every function takes only log rows: everything a result depends on (segment
boundaries, tallies, operator observations) is written into the log as marker
rows, so any run can be re-analysed later from its CSV alone.

Marker conventions (source = "marker"):
  segment_start / segment_end   note = segment name, e.g. "k:trigger:fast"
  tally                         note = "<segment>=<count>"
  observation                   note = "<key>=<value>"  (yes/no/number/text)
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field

K_SETS = ("slow", "normal", "fast")
PING_PRESS_SETS = ("B2", "B1")
PING_TIMEOUT_S = 1.5
MODE_SETTLE_S = 1.5      # a mode change makes the button report a phantom press (~0.07 s on, ~1 s off)
REARM_GAP_S = 0.05       # a ping while held: release and new press this close together
STOP_TRIALS = 3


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


# ------------------------------------------------------------------ ping
def mode_switch_windows(rows) -> dict[str, list[tuple[float, float]]]:
    """Per button: the MODE_SETTLE_S after each 0x50 that changed the mode.

    Re-sending the same mode (a ping) does not count as a change.
    """
    last, out = {}, {}
    for row in rows:
        hexstr = row.get("hex") or ""
        if row["source"] != "tx" or not hexstr.startswith("50") or len(hexstr) != 34:
            continue
        config = hexstr[4:]
        button = row["button"]
        if button in last and last[button] != config:
            out.setdefault(button, []).append((row["t_mono"], row["t_mono"] + MODE_SETTLE_S))
        last[button] = config
    return out


def ping_times(rows, button: str) -> list[float]:
    return sorted(r["t_mono"] for r in rows if r["source"] == "tx" and r["button"] == button
                  and r["note"] == "ping")


def merge_rearm_splits(events, pings, gap: float = REARM_GAP_S, after_ping: float = PING_TIMEOUT_S):
    """Drop release/press pairs a ping caused while the button was held.

    ``events`` are log rows (trigger/cancel) in log order. A cancel followed by a
    trigger within ``gap`` seconds, with a ping sent in the ``after_ping``
    seconds before, is one continuous press. Returns (kept rows, splits).
    """
    kept, splits, i = [], 0, 0
    while i < len(events):
        row = events[i]
        nxt = events[i + 1] if i + 1 < len(events) else None
        if (row["kind"] == "cancel" and nxt is not None and nxt["kind"] == "trigger"
                and 0 <= nxt["t_mono"] - row["t_mono"] <= gap
                and any(row["t_mono"] - after_ping <= p <= row["t_mono"] for p in pings)):
            splits += 1
            i += 2
            continue
        kept.append(row)
        i += 1
    return kept, splits


def ping_round_trips(rows, button: str, timeout: float = PING_TIMEOUT_S) -> tuple[int, list[float]]:
    """Pings sent to ``button`` and the round trips of those answered by a 0x51 in time."""
    pings = ping_times(rows, button)
    replies = sorted(r["t_mono"] for r in rows if r["source"] == "rx" and r["button"] == button
                     and r["kind"] == "battery")
    answered, used = [], set()
    for i, sent in enumerate(pings):
        nxt = pings[i + 1] if i + 1 < len(pings) else float("inf")
        reply = next((t for t in replies if sent <= t <= min(sent + timeout, nxt) and t not in used), None)
        if reply is not None:
            used.add(reply)
            answered.append(reply - sent)
    return len(pings), answered


def analyse_ping(rows) -> Analysis:
    segs, tallies = segments(rows), marker_values(rows, "tally")
    if not all(f"ping:press:{b}" in segs and _int(tallies.get(f"ping:press:{b}")) is not None
               for b in PING_PRESS_SETS) or "ping:idle" not in segs:
        return Analysis("inconclusive", "The ping test is incomplete (idle phase or a press set missing).")
    measured, problems = {}, []
    total_sent, all_rtt, total_splits = 0, [], 0
    for button in ("B1", "B2"):
        sent, rtt = ping_round_trips(rows, button)
        total_sent += sent
        all_rtt += rtt
        measured[f"pings_{button}"] = {"sent": sent, "answered": len(rtt),
                                       "rtt_ms_max": max(_ms(rtt)) if rtt else None}
        if len(rtt) < sent:
            problems.append(f"{button}: {sent - len(rtt)} of {sent} pings unanswered")
    if all_rtt:
        measured["rtt_ms_median"] = round(statistics.median(all_rtt) * 1000)
        measured["rtt_ms_max"] = max(_ms(all_rtt))
        # Twice the slowest reply seen, at least 1.5 s, rounded up to 100 ms.
        measured["recommended_timeout_ms"] = max(1500, -(-2 * measured["rtt_ms_max"] // 100) * 100)
    settle = mode_switch_windows(rows)
    inside = []
    for button in PING_PRESS_SETS:
        t0, t1 = segs[f"ping:press:{button}"]
        inside.append((t0, t1 + 1.0))
        tally = _int(tallies[f"ping:press:{button}"])
        events = [r for r in rows if r["source"] == "rx" and r["button"] == button
                  and r["kind"] in ("trigger", "cancel") and t0 <= r["t_mono"] <= t1 + 1.0]
        kept, splits = merge_rearm_splits(events, ping_times(rows, button))
        total_splits += splits
        trig = [r for r in kept if r["kind"] == "trigger" and r["t_mono"] <= t1]
        canc = [r for r in kept if r["kind"] == "cancel"]
        pairs, unpaired = _edge_pairs(trig, canc)
        measured[f"presses_{button}"] = {"tally": tally, "presses": len(trig), "releases": len(canc),
                                         "rearm_splits": splits, "reported_before_merge":
                                             sum(r["kind"] == "trigger" for r in events)}
        if len(trig) != tally:
            problems.append(f"{button}: {len(trig)} of {tally} presses reported while pinging"
                            + (f" (after merging {splits} ping splits)" if splits else ""))
        if canc and (len(canc) != len(trig) or unpaired):
            problems.append(f"{button}: {len(canc)} releases for {len(trig)} presses while pinging")
    spurious = [r for r in rows if r["source"] == "rx" and r["kind"] in ("trigger", "cancel")
                and not any(a <= r["t_mono"] <= b for a, b in inside)
                and not any(a <= r["t_mono"] <= b for a, b in settle.get(r["button"], []))]
    artifacts = [r for r in rows if r["source"] == "rx" and r["kind"] == "trigger"
                 and any(a <= r["t_mono"] <= b for a, b in settle.get(r["button"], []))]
    measured["spurious_events"] = len(spurious)
    measured["mode_switch_phantoms"] = len(artifacts)
    measured["rearm_splits"] = total_splits
    if spurious:
        problems.append(f"{len(spurious)} press event(s) outside the press sets that no mode change explains")
    if total_sent < 200:
        problems.append(f"only {total_sent} pings sent (at least 200 needed)")
    if problems:
        return Analysis("fail", "Ping heartbeat not reliable: " + "; ".join(problems) + ".", measured)
    split_note = (f" A ping that arrived while a button was held split that press into a release and a new "
                  f"press {total_splits} time(s); no press was lost. So the console must not ping a held "
                  "button, and must treat a release followed by a press within 50 ms as one press."
                  if total_splits else " Pinging never split a press.")
    return Analysis("pass", f"All {total_sent} pings answered (median {measured['rtt_ms_median']} ms, max "
                    f"{measured['rtt_ms_max']} ms; use a {measured.get('recommended_timeout_ms')} ms timeout)."
                    + split_note, measured)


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
def analyse_crash(rows, kinds=None) -> Analysis:
    obs = marker_values(rows, "observation")
    if kinds is None:
        # Every controller the run touched: from answers, and from segments with no answer at all.
        kinds = {key.split(":")[1] for key in obs if key.startswith("crash:") and key.count(":") == 2}
        kinds |= {name.split(":")[1] for name in segments(rows) if name.startswith("crash:")}
        kinds = sorted(kinds)
    if not kinds:
        return Analysis("inconclusive", "No controller was tested or recorded as not used.")
    measured, excluded, untested = {}, [], []
    for kind in kinds:
        if _yes(obs.get(f"crash:{kind}:not_used")):
            measured[kind] = "not used in sessions"
            continue
        failed = obs.get(f"crash:{kind}:connect_failed")
        if failed:
            measured[kind] = {"connect_failed": failed}
            untested.append(f"{kind} (could not connect: {failed[:120]})")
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


ANALYSERS = {"k": analyse_k, "ping": analyse_ping, "stop": analyse_stop, "crash": analyse_crash,
             "j": analyse_j}


def analyse(test_id: str, rows) -> Analysis:
    return ANALYSERS[test_id](rows)
