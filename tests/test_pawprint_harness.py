"""Harness: run order, fallbacks, and analysis of synthetic CSV logs."""
import asyncio

import pytest

from pishock_bridge import pawprint as pp
from pishock_bridge.pawprint_harness import analysis as an
from pishock_bridge.pawprint_harness import runner, status
from pishock_bridge.session_guard import Ceilings, SessionGuard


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
def test_order_k_first_slow_tests_last():
    assert status.ORDER[0] == "k"
    assert status.ORDER[-2:] == ("j", "h")
    assert len(status.ORDER) == 10
    assert set(status.NOT_TESTED) == {"d", "e"}


def test_fallbacks_stay_until_pass(status_file):
    assert len(status.active_fallbacks()) == 10
    status.record("k", "fail", "x")
    status.record("c", "inconclusive", "x")
    status.record("ab", "skipped", "x")
    assert {t for t, _ in status.active_fallbacks()} >= {"k", "c", "ab"}
    status.record("k", "pass", "ok")
    assert "k" not in {t for t, _ in status.active_fallbacks()}
    assert status.next_pending() == "c"
    status.record("stop", "fail", "x", {"short_pulse_honoured": True})
    assert status.passed_tests() == {"k", "short_pulse"}
    assert status.measured("stop", "short_pulse_honoured") is None   # only from passed tests


def test_guard_reads_the_harness_status(status_file):
    status.record("k", "pass", "ok")
    g = SessionGuard()
    g.begin(Ceilings(1, 1, 1))
    assert g.pulse_allowed and g.stop_late_bound_ms == 1000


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


# ---------------------------------------------------------------- c
def c_log(make_log, v_open=1.05, v10=0.82, v470=0.14):
    log, clock = make_log()
    t = 0.0
    for name, v in (("open", v_open), ("10k", v10), ("470", v470)):
        mark(log, clock, t, "segment_start", f"c:{name}")
        for i in range(40):
            t += 0.1
            rx(log, clock, t, "B6", "D0010100" "00000000" + f"{pp.voltage_to_byte(v):02x}")
        mark(log, clock, t, "segment_end", f"c:{name}")
        t += 1
    return rows_of(log)


def test_c_solves_the_divider(make_log):
    result = an.analyse_c(c_log(make_log))
    assert result.result == "pass", result.summary
    assert 2500 <= result.measured["r_th_ohm"] <= 4000
    assert result.measured["window_low_byte"] < pp.voltage_to_byte(1.05) < result.measured["window_high_byte"]
    assert an.analyse_c(c_log(make_log, v_open=0.0, v10=0.0, v470=0.0)).result == "inconclusive"
    assert an.analyse_c(c_log(make_log, v470=0.49)).result == "fail"


# ---------------------------------------------------------------- a/b
def test_ab_finds_the_shortest_reliable_pulse(make_log):
    log, clock = make_log()
    t = 0.0
    detected = {500: 50, 300: 50, 200: 50, 150: 50, 100: 41, 50: 22}
    for width in an.AB_WIDTHS_MS:
        mark(log, clock, t, "segment_start", f"ab:{width}")
        for i in range(detected[width]):
            t += 1.0
            rx(log, clock, t, "B6", "5A010200")
            rx(log, clock, t + width / 1000 + 0.02, "B6", "5B0102")
        t += 2
        mark(log, clock, t, "segment_end", f"ab:{width}")
        mark(log, clock, t, "tally", f"ab:{width}=50")
    result = an.analyse_ab(rows_of(log))
    assert result.result == "pass"
    assert result.measured["min_reliable_ms"] == 150 and result.measured["t_tick_ms"] == 450
    assert result.measured["cancel_delay_ms_estimate"] == 20


# ---------------------------------------------------------------- f
def f_log(make_log, jitter=0.05, gap_at=None):
    log, clock = make_log()
    mark(log, clock, 0, "segment_start", "f:run")
    t = 0.5
    for i in range(600):
        if gap_at == i:
            t += 1.0
        rx(log, clock, t, "B6", "5A010200")
        rx(log, clock, t + 0.3, "B6", "5B0102")
        t += 1.0 + (jitter if i % 2 else -jitter)
    mark(log, clock, 600.5, "segment_end", "f:run")
    return rows_of(log)


def test_f_evenness(make_log):
    assert an.analyse_f(f_log(make_log)).result == "pass"
    assert an.analyse_f(f_log(make_log, jitter=0.3)).result == "fail"
    assert an.analyse_f(f_log(make_log, gap_at=100)).result == "fail"


# ---------------------------------------------------------------- g
def test_g_one_trigger_per_excursion(make_log):
    def build(repeat_on=None):
        log, clock = make_log()
        t = 0.0
        for i in range(1, an.G_HOLDS + 1):
            seg = f"g:hold{i}"
            mark(log, clock, t, "segment_start", seg)
            rx(log, clock, t + 0.4, "B6", "5A010200")
            if repeat_on == i:
                rx(log, clock, t + 2.0, "B6", "5A010200")
            mark(log, clock, t + 5, "release", seg)
            rx(log, clock, t + 5.2, "B6", "5B0102")
            mark(log, clock, t + 7.5, "segment_end", seg)
            t += 8
        return rows_of(log)
    assert an.analyse_g(build()).result == "pass"
    assert an.analyse_g(build(repeat_on=4)).result == "fail"


# ---------------------------------------------------------------- i, stop, crash
def test_i_stop_crash_from_observations(make_log):
    log, clock = make_log()
    t = 0.0
    for color in an.I_COLORS:
        mark(log, clock, t, "segment_start", f"i:{color}")
        for k in range(10):
            rx(log, clock, t + k + 0.5, "B6", "5A010200")
        mark(log, clock, t + 10, "segment_end", f"i:{color}")
        mark(log, clock, t + 11, "observation", f"i:{color}={'no' if color == 'red' else 'yes'}")
        t += 12
    result = an.analyse_i(rows_of(log))
    assert result.result == "fail" and "red" in result.summary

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
    result = an.analyse_crash(rows_of(log))
    assert result.result == "fail" and result.measured["excluded"] == ["coyote"]


# ---------------------------------------------------------------- j, h
def test_j_identifies_percent_scale(make_log):
    log, clock = make_log()
    mark(log, clock, 0, "segment_start", "j:run")
    for minute, value in ((0, 100), (30, 98), (60, 95), (120, 91)):
        for button in ("B1", "B2"):
            rx(log, clock, minute * 60 + 1, button, f"510103{value:02x}")
    mark(log, clock, 7200, "segment_end", "j:run")
    result = an.analyse_j(rows_of(log))
    assert result.result == "pass" and result.measured["threshold_50pct"] == 50


def test_h_detects_battery_rise_while_plugged(make_log):
    def build(plugged_values, light="yes"):
        log, clock = make_log()
        mark(log, clock, 0, "segment_start", "h:plugged")
        for k, v in enumerate(plugged_values):
            rx(log, clock, 1 + k, "B6", f"510103{v:02x}")
        rx(log, clock, 5, "B6", "5A010200")
        mark(log, clock, 1800, "segment_end", "h:plugged")
        mark(log, clock, 1801, "segment_start", "h:unplugged")
        rx(log, clock, 1802, "B6", "51010350")
        mark(log, clock, 3600, "segment_end", "h:unplugged")
        mark(log, clock, 3601, "observation", f"h:light_unchanged={light}")
        return rows_of(log)
    assert an.analyse_h(build([90, 89])).result == "pass"
    assert an.analyse_h(build([80, 85])).result == "fail"
    assert an.analyse_h(build([90, 89], light="no")).result == "fail"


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

    monkeypatch.setitem(runner.PROCEDURES, "c", proc)
    result = await runner.run_test("c", out=lambda *_: None)
    assert result.result == "inconclusive"
    entry = status.load_status()["tests"]["c"]
    assert entry["result"] == "inconclusive" and "button not found" in entry["summary"]
    assert "c" in {t for t, _ in status.active_fallbacks()}
