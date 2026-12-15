"""Harness: run order, fallbacks, and analysis of synthetic CSV logs."""
import asyncio

import pytest

from pishock_bridge.pawprint_harness import protocol as pp
from pishock_bridge.pawprint_harness import analysis as an
from pishock_bridge.pawprint_harness import runner, status


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def at(self, t):
        self.t = t
        return self


@pytest.fixture
def make_log(tmp_path):
    counter = iter(range(10_000))

    def make(name=None):
        name = name or f"log{next(counter)}.csv"
        clock = Clock()
        log = pp.EventLog(tmp_path / name, clock=clock)
        return log, clock
    return make


def rx(log, clock, t, button, hexstr):
    clock.at(t)
    log.message(button, pp.parse(bytes.fromhex(hexstr)))


def mark(log, clock, t, kind, note):
    clock.at(t)
    log.marker(kind, note)


def rows_of(log):
    log.close()
    return pp.read_log(log.path)


@pytest.fixture
def status_file(tmp_path, monkeypatch):
    path = tmp_path / "status.json"
    monkeypatch.setattr(status, "status_path", lambda: path)
    monkeypatch.setattr(status, "logs_directory", lambda: tmp_path / "logs")
    return path


# ---------------------------------------------------------------- order and fallbacks
def test_order_k_first_slow_test_last():
    assert status.ORDER == ("k", "ping", "stop", "crash", "j")
    assert set(status.NOT_TESTED) == {"voltage"}


def test_fallbacks_stay_until_pass(status_file):
    assert len(status.active_fallbacks()) == 5
    status.record("k", "fail", "x")
    status.record("ping", "inconclusive", "x")
    status.record("crash", "skipped", "x")
    assert {t for t, _ in status.active_fallbacks()} >= {"k", "ping", "crash"}
    status.record("k", "pass", "ok")
    assert "k" not in {t for t, _ in status.active_fallbacks()}
    assert status.next_pending() == "ping"
    status.record("stop", "fail", "x", {"short_pulse_honoured": True})
    assert status.passed_tests() == {"k", "short_pulse"}
    assert status.measured("stop", "short_pulse_honoured") is None   # only from passed tests


# ---------------------------------------------------------------- k
RAW_PRESSED = "D00100" "01" "00000000" "78"     # colour, seq, pressed, accel/x/y/z, voltage
RAW_RELEASED = "D00100" "00" "00000000" "78"


def k_log(make_log, release=True, fast_missed=0):
    log, clock = make_log()
    t = 0.0
    for mode in ("trigger", "raw"):
        for name in an.K_SETS:
            seg = f"k:{mode}:{name}"
            mark(log, clock, t, "segment_start", seg)
            hold = {"slow": 1.0, "normal": 0.3, "fast": 0.12}[name]
            for i in range(20):
                t += 0.5
                if mode == "trigger":
                    if name == "fast" and i < fast_missed:
                        t += hold
                        continue
                    rx(log, clock, t, "B2", "5A010100")
                    t += hold
                    if release:
                        rx(log, clock, t, "B2", "5B0101")
                else:
                    for step in range(max(1, round(hold / 0.1))):
                        rx(log, clock, t + step * 0.1, "B2", RAW_PRESSED)
                    t += hold
                    rx(log, clock, t + 0.05, "B2", RAW_RELEASED)
            t += 1
            mark(log, clock, t, "segment_end", seg)
            mark(log, clock, t, "tally", f"{seg}=20")
    return rows_of(log)


def test_k_pass_fail_and_incomplete(make_log):
    result = an.analyse_k(k_log(make_log))
    assert result.result == "pass", result.summary
    assert result.measured["trigger_fast"]["press_ms_min"] == 120
    assert an.analyse_k(k_log(make_log, release=False)).result == "fail"
    missed = an.analyse_k(k_log(make_log, fast_missed=3))
    assert missed.result == "fail" and "17 of 20" in missed.summary
    log, clock = make_log("empty.csv")
    assert an.analyse_k(rows_of(log)).result == "inconclusive"


# ---------------------------------------------------------------- ping
def ping_log(make_log, miss_every=0, eaten_press=False, spurious=False):
    log, clock = make_log()
    t = 0.0
    n = 0

    def pings_until(end, period):
        nonlocal t, n
        while t < end:
            for button in ("B1", "B2"):
                clock.at(t)
                log.command(button, pp.cmd_mode(pp.mode_press(1)), "ping")
                n += 1
                if not (miss_every and n % miss_every == 0):
                    rx(log, clock, t + 0.04, button, "51010364")
            t += period

    mark(log, clock, t, "segment_start", "ping:idle")
    pings_until(180, 1.0)
    mark(log, clock, t, "segment_end", "ping:idle")
    if spurious:
        rx(log, clock, t + 0.2, "B2", "5A010100")
    for button, count in (("B2", 30), ("B1", 20)):
        seg = f"ping:press:{button}"
        mark(log, clock, t, "segment_start", seg)
        start = t
        for i in range(count):
            press = start + 0.6 * i + 0.1
            if not (eaten_press and button == "B1" and i == 5):
                rx(log, clock, press, button, "5A010100")
                rx(log, clock, press + 0.3, button, "5B0101")
        pings_until(start + 0.6 * count + 1, 0.5)
        mark(log, clock, t, "segment_end", seg)
        mark(log, clock, t, "tally", f"{seg}={count}")
    return rows_of(log)


def test_ping_analysis(make_log):
    result = an.analyse_ping(ping_log(make_log))
    assert result.result == "pass", result.summary
    assert result.measured["rtt_ms_max"] == 40
    missed = an.analyse_ping(ping_log(make_log, miss_every=97))
    assert missed.result == "fail" and "unanswered" in missed.summary
    eaten = an.analyse_ping(ping_log(make_log, eaten_press=True))
    assert eaten.result == "fail" and "19 of 20" in eaten.summary
    assert an.analyse_ping(ping_log(make_log, spurious=True)).result == "fail"
    log, clock = make_log()
    assert an.analyse_ping(rows_of(log)).result == "inconclusive"


# ---------------------------------------------------------------- stop, crash
def test_stop_crash_from_observations(make_log):
    log, clock = make_log("stop.csv")
    for i in range(1, 4):
        mark(log, clock, i, "observation", f"stop:trial{i}=yes")
    mark(log, clock, 5, "observation", "short:honoured=no")
    result = an.analyse_stop(rows_of(log))
    assert result.result == "pass" and result.measured["short_pulse_honoured"] is False

    log, clock = make_log("crash.csv")
    mark(log, clock, 1, "observation", "crash:opossum:running=yes")
    mark(log, clock, 2, "observation", "crash:opossum:seconds=0.5")
    mark(log, clock, 3, "observation", "crash:coyote:running=yes")
    mark(log, clock, 4, "observation", "crash:coyote:seconds=no")
    mark(log, clock, 5, "observation", "crash:coyote2:not_used=yes")
    result = an.analyse_crash(rows_of(log))
    assert result.result == "fail" and result.measured["excluded"] == ["coyote"]
    assert result.measured["coyote2"] == "not used in sessions"


# ---------------------------------------------------------------- j
def test_j_identifies_percent_scale(make_log):
    log, clock = make_log()
    mark(log, clock, 0, "segment_start", "j:run")
    for minute, value in ((0, 100), (30, 98), (60, 95), (120, 91)):
        for button in ("B1", "B2"):
            rx(log, clock, minute * 60 + 1, button, f"510103{value:02x}")
    mark(log, clock, 7200, "segment_end", "j:run")
    result = an.analyse_j(rows_of(log))
    assert result.result == "pass" and result.measured["threshold_50pct"] == 50


# ---------------------------------------------------------------- runner
def test_analyse_and_record_uses_only_the_csv(status_file, make_log):
    log, clock = make_log("rec.csv")
    for i in range(1, 4):
        mark(log, clock, i, "observation", f"stop:trial{i}=yes")
    mark(log, clock, 5, "observation", "short:honoured=yes")
    log.close()
    rows_path = log.path
    out = []
    result = runner.analyse_and_record("stop", rows_path, out=out.append)
    assert result.result == "pass"
    assert {"stop", "short_pulse"} <= status.passed_tests()


@pytest.mark.asyncio
async def test_skip_keeps_the_fallback(status_file, monkeypatch):
    async def proc(h, **_):
        await h.ask("anything?")

    monkeypatch.setitem(runner.PROCEDURES, "k", proc)
    monkeypatch.setattr("builtins.input", lambda prompt="": "skip")
    out = []
    assert await runner.run_test("k", out=out.append) is None
    assert status.load_status()["tests"]["k"]["result"] == "skipped"
    assert ("k", status.SPECS["k"].fallback) in status.active_fallbacks()


@pytest.mark.asyncio
async def test_an_error_is_recorded_as_inconclusive(status_file, monkeypatch):
    async def proc(h, **_):
        raise ConnectionError("button not found")

    monkeypatch.setitem(runner.PROCEDURES, "ping", proc)
    result = await runner.run_test("ping", out=lambda *_: None)
    assert result.result == "inconclusive"
    entry = status.load_status()["tests"]["ping"]
    assert entry["result"] == "inconclusive" and "button not found" in entry["summary"]
    assert "ping" in {t for t, _ in status.active_fallbacks()}


# ---------------------------------------------------------------- findings from the first hardware run
def test_ping_splits_are_merged_and_mode_phantoms_ignored(make_log):
    log, clock = make_log()
    press_mode = pp.cmd_mode(pp.mode_press(1))
    clock.at(0.0)
    log.command("B1", pp.cmd_mode(pp.mode_none()), "init after connect")
    log.command("B2", pp.cmd_mode(pp.mode_none()), "init after connect")
    clock.at(1.0)
    log.command("B1", press_mode, "ping: press mode")
    log.command("B2", press_mode, "ping: press mode")
    rx(log, clock, 1.08, "B1", "5A010101")      # phantom press after the mode change
    rx(log, clock, 2.0, "B1", "5B0101")
    t = 3.0
    mark(log, clock, t, "segment_start", "ping:idle")
    while t < 113:
        for b in ("B1", "B2"):
            clock.at(t)
            log.command(b, press_mode, "ping")
            rx(log, clock, t + 0.17, b, "51010364")
        t += 0.5
    mark(log, clock, t, "segment_end", "ping:idle")
    for b, count in (("B2", 3), ("B1", 2)):
        seg = f"ping:press:{b}"
        mark(log, clock, t, "segment_start", seg)
        for i in range(count):
            clock.at(t)
            log.command(b, press_mode, "ping")
            rx(log, clock, t + 0.05, b, "5A010101")          # press
            rx(log, clock, t + 0.14, b, "5B0101")            # ping while held: release…
            rx(log, clock, t + 0.14, b, "5A010101")          # …and a new press at once
            rx(log, clock, t + 0.17, b, "51010364")
            rx(log, clock, t + 0.6, b, "5B0101")             # real release
            t += 1.0
        mark(log, clock, t, "segment_end", seg)
        mark(log, clock, t, "tally", f"{seg}={count}")
    result = an.analyse_ping(rows_of(log))
    assert result.result == "pass", result.summary
    assert result.measured["rearm_splits"] == 5 and result.measured["mode_switch_phantoms"] == 1
    assert result.measured["presses_B2"]["reported_before_merge"] == 6
    assert "must not ping a held button" in result.summary


def test_crash_segment_without_answers_is_not_a_pass(make_log):
    log, clock = make_log()
    mark(log, clock, 1, "segment_start", "crash:opossum")
    mark(log, clock, 2, "observation", "crash:opossum:running=yes")
    mark(log, clock, 3, "observation", "crash:opossum:seconds=0")
    mark(log, clock, 4, "segment_end", "crash:opossum")
    mark(log, clock, 5, "segment_start", "crash:coyote3")
    mark(log, clock, 6, "segment_end", "crash:coyote3")
    assert an.analyse_crash(rows_of(log)).result == "inconclusive"
    log, clock = make_log()
    mark(log, clock, 1, "observation", "crash:coyote3:connect_failed=BleakDeviceNotFoundError")
    result = an.analyse_crash(rows_of(log))
    assert result.result == "inconclusive" and "could not connect" in result.summary


def test_log_path_accepts_a_bare_name_or_environment_variables(status_file, tmp_path, monkeypatch):
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "ping-1.csv").write_text("x")
    assert runner.resolve_log_path("ping-1.csv") == logs / "ping-1.csv"
    monkeypatch.setenv("APPDATA", str(tmp_path))
    assert runner.resolve_log_path("%APPDATA%/logs/ping-1.csv").exists()
    assert runner.resolve_log_path("$APPDATA/logs/ping-1.csv").exists()
    with pytest.raises(SystemExit):
        runner.resolve_log_path("missing.csv")
