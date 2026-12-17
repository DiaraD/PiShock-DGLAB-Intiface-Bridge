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


# Run order: k first (it gates the pulse and timing-based grading), then the
# built-in heartbeat, the two bridge tests, the Bluetooth capacity of this PC,
# and the slow battery test (2 h) last.
# Nothing is connected to any button: no tick box, no test plug.
TESTS: tuple[TestSpec, ...] = (
    TestSpec("k", "Press/release timing", "Does a button report both press and release, with timing?",
             "B2", 10, "Timing-based grading and the audit pulse",
             "Audits run without the pulse. A 100 ms poll can miss a quick tap, so a count that "
             "comes up short is graded fragmented, never contradiction."),
    TestSpec("ping", "Built-in heartbeat", "Does every re-sent 0x50 get a 0x51 reply, how fast, and does "
             "pinging ever disturb a press?",
             "B1 and B2", 10, "Pinging B1 and B2 as the link heartbeat (two missed replies -> stopped)",
             "B1 and B2 are not pinged; link loss is detected only from Bluetooth disconnect events "
             "and missed check-ins."),
    TestSpec("stop", "PiShock STOP", "Does STOP (m=e) cut a pulse that is already running? Is a 300 ms pulse honoured?",
             "PiShock shocker, NOT worn (vibration only)", 3, "How late a stop may land; the session pulse length",
             "A stop is assumed to land up to one pulse late; the thigh pulse uses 1000 ms."),
    TestSpec("crash", "Bridge crash", "Do the Opossum and the Coyote stop when the bridge process dies abruptly?",
             "Opossum and/or Coyote, nothing worn; the bridge app closed", 5, "Which controllers may be used in a session",
             "Any controller that keeps running after the bridge process dies is excluded from sessions."),
    TestSpec("cap", "Bluetooth capacity", "How many Bluetooth devices does this PC's adapter hold at once, and do "
             "they all keep working together?",
             "Every Bluetooth device a session uses switched on (PawPrints, Powerbox, Opossum, civet), nothing "
             "worn; the bridge app and the DG-LAB app closed", 8,
             "How many Bluetooth devices a session may use together",
             "A session uses at most as many Bluetooth devices as the last run held together "
             "(3 with the first, generic adapter). The advertised 7 is not trusted until measured."),
    TestSpec("j", "Battery scale", "What scale does the 0x51 battery byte use?",
             "All assigned buttons, fully charged (raw mode, 2 hours)", 125, "The 50 % low-battery threshold",
             "Every session starts with all buttons fully charged; the low-battery stop trigger acts on "
             "connection loss only."),
)
ORDER = tuple(t.id for t in TESTS)
SPECS = {t.id: t for t in TESTS}

NOT_TESTED = {
    "voltage": "External voltage input: not used. Nothing is connected to any button, so the tick box, "
               "the test plug and their questions are gone; timing comes from the console's clock.",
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
    passed = {tid for tid in ORDER if data["tests"][tid].get("result") == "pass"}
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
