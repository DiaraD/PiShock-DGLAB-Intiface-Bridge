"""Test registry, run order, and the fallbacks that stay in force until each test passes.

The status file lives next to settings.json:
``%APPDATA%\\PiShockIntifaceBridge\\pawprint_tests\\status.json``.
Only a recorded ``pass`` lifts a test's fallback; fail, inconclusive and
skipped all leave it in force.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
from dataclasses import dataclass
from pathlib import Path

from ..models import config_directory

RESULTS = ("pending", "pass", "fail", "inconclusive", "skipped")


@dataclass(frozen=True)
class TestSpec:
    __test__ = False  # not a pytest test class
    id: str
    title: str
    question: str
    needs: str
    minutes: int
    gates: str
    fallback: str


# Run order: k first (it gates the pulse and timing-based grading), the two
# slow tests (j: 2 h battery, h: 30 + 30 min plugged/unplugged) last.
TESTS: tuple[TestSpec, ...] = (
    TestSpec("k", "Press/release timing", "Does a button report both press and release, with timing?",
             "B2", 10, "Timing-based grading and the audit pulse",
             "Audits run without the pulse. A 100 ms poll can miss a quick tap, so a count that "
             "comes up short is graded fragmented, never contradiction."),
    TestSpec("c", "Pull-up values", "What are the real pull-up values on B6's voltage input?",
             "B6 + test plug (open / 10 kΩ / 470 Ω to ground)", 5, "The tick box's pull-down and the voltage window",
             "The box pulls CC1 to ground through 470 Ω and never supplies voltage; the window is "
             "0.77–1.40 V, assumed from the documented 1.07 V idle."),
    TestSpec("ab", "Sampling and shortest pulse", "How fast does the input sample, and what is the shortest pulse that registers?",
             "B6 + tick box test mode (bursts of 50 pulses)", 10, "Tick length and spacing",
             "Ticks last 500 ms and are 1 s apart."),
    TestSpec("f", "Tick evenness", "How evenly do the box's ticks arrive?",
             "B6 + tick box (normal 1 Hz)", 11, "How much variation between ticks the console accepts",
             "The console rejects the box at setup if any interval between ticks is off by more than 200 ms."),
    TestSpec("g", "One trigger per excursion", "Does one excursion give one 0x5A, and is 0x5B always sent?",
             "B6 + test plug with a momentary switch", 3, "How ticks are counted",
             "Count only the first 0x5A per excursion, require a 0x5B before the next one counts, "
             "and stop using the box if a 0x5B is missing."),
    TestSpec("i", "Light vs trigger", "Does a voltage trigger change B6's shoulder light?",
             "B6 + tick box (normal 1 Hz)", 3, "Whether B6 can be beacon and trigger input at once",
             "The console resends B6's light state after every 0x5A and 0x5B."),
    TestSpec("stop", "PiShock STOP", "Does STOP (m=e) cut a pulse that is already running? Is a 300 ms pulse honoured?",
             "PiShock shocker, NOT worn (vibration only)", 3, "How late a stop may land; the session pulse length",
             "A stop is assumed to land up to one pulse late; the thigh pulse uses 1000 ms."),
    TestSpec("crash", "Bridge crash", "Do the Opossum and the Coyote stop when the bridge process dies abruptly?",
             "Opossum and/or Coyote, nothing worn; the bridge app closed", 5, "Which controllers may be used in a session",
             "Any controller that keeps running after the bridge process dies is excluded from sessions."),
    TestSpec("j", "Battery scale", "What scale does the 0x51 battery byte use?",
             "All assigned buttons, fully charged (raw mode, 2 hours)", 125, "The 50 % low-battery threshold",
             "Every session starts with all buttons fully charged; the low-battery stop trigger acts on "
             "connection loss only."),
    TestSpec("h", "Box plugged in", "Does a plugged-in box (no VBUS) affect charging, battery reporting or the light?",
             "B6 + tick box (30 min plugged, 30 min unplugged)", 62, "Whether the box can stay plugged in for a session",
             "Checked at every setup; if anything changes, run without the box (no heartbeat) and use console timing."),
)
ORDER = tuple(t.id for t in TESTS)
SPECS = {t.id: t for t in TESTS}

NOT_TESTED = {
    "d": "Negative voltage limit: not tested. The box only pulls to ground, so the pin never sees "
         "a voltage below 0 V or above its idle level, and a test would risk the button.",
    "e": "High-impedance input: not needed. The design uses pull-up mode only.",
}


def status_path() -> Path:
    return config_directory() / "pawprint_tests" / "status.json"


def logs_directory() -> Path:
    return config_directory() / "pawprint_tests" / "logs"


def load_status(path: Path | None = None) -> dict:
    path = path or status_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("tests"), dict):
            raise ValueError
    except (OSError, ValueError):
        data = {"version": 1, "tests": {}}
    for test_id in ORDER:
        entry = data["tests"].get(test_id)
        if not isinstance(entry, dict) or entry.get("result") not in RESULTS:
            data["tests"][test_id] = {"result": "pending"}
    return data


def save_status(data: dict, path: Path | None = None) -> None:
    path = path or status_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(temp, path)


def record(test_id: str, result: str, summary: str, measured: dict | None = None,
           log: str | None = None, path: Path | None = None) -> dict:
    if test_id not in SPECS:
        raise ValueError(f"unknown test {test_id}")
    if result not in RESULTS or result == "pending":
        raise ValueError(f"invalid result {result}")
    data = load_status(path)
    data["tests"][test_id] = {
        "result": result,
        "when": _dt.datetime.now().isoformat(timespec="seconds"),
        "summary": summary,
        "measured": measured or {},
        "log": log or "",
    }
    save_status(data, path)
    return data


def passed_tests(path: Path | None = None) -> set[str]:
    """Ids whose fallback is lifted, plus derived flags (e.g. ``short_pulse``)."""
    data = load_status(path)
    passed = {tid for tid, entry in data["tests"].items() if entry.get("result") == "pass"}
    stop = data["tests"].get("stop", {})
    if stop.get("measured", {}).get("short_pulse_honoured") is True:
        passed.add("short_pulse")
    return passed


def fallback_in_force(test_id: str, path: Path | None = None) -> bool:
    return test_id not in passed_tests(path)


def active_fallbacks(path: Path | None = None) -> list[tuple[str, str]]:
    passed = passed_tests(path)
    return [(t.id, t.fallback) for t in TESTS if t.id not in passed]


def next_pending(path: Path | None = None) -> str | None:
    data = load_status(path)
    for test_id in ORDER:
        if data["tests"][test_id]["result"] != "pass":
            return test_id
    return None


def measured(test_id: str, key: str, default=None, path: Path | None = None):
    """A measured value from a *passed* test, else ``default``."""
    data = load_status(path)
    entry = data["tests"].get(test_id, {})
    if entry.get("result") != "pass":
        return default
    return entry.get("measured", {}).get(key, default)
