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
    result = an.analyse_crash(rows_of(log))
    assert result.result == "fail" and result.measured["excluded"] == ["coyote"]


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


# ---------------------------------------------------------------- check / assign (single-button quick test)
class _CheckClient:
    """Fake PawPrint: answers 0x50 with a battery report; in raw mode sends a press and a release."""
    def __init__(self, address, disconnected_callback=None, timeout=None):
        self.is_connected = False
        self.handler = None

    async def connect(self):
        self.is_connected = True

    async def start_notify(self, char, handler):
        self.handler = handler

    async def stop_notify(self, char):
        pass

    async def disconnect(self):
        self.is_connected = False

    async def write_gatt_char(self, char, data, response=True):
        if response:
            raise RuntimeError("GATT Protocol Error: Write Not Permitted")
        loop = asyncio.get_running_loop()
        if data[0] == 0x50 and self.handler:
            loop.call_later(0.01, self.handler, None, bytes.fromhex("51010357"))
            if data[2] == 0xD0:
                for i, pressed in enumerate((0, 1, 1, 0, 1, 0)):
                    loop.call_later(0.02 + i * 0.02, self.handler, None,
                                    bytes((0xD0, 1, i, pressed, 0, 0, 0, 0, 80)))


@pytest.mark.asyncio
async def test_check_reports_presses_battery_and_write_mode(tmp_path, monkeypatch, status_file):
    monkeypatch.setattr(runner, "load_buttons", lambda: {"B2": "AA:BB"})
    monkeypatch.setattr(pp, "PawPrintLink",
                        lambda *a, **k: pp_link_with(_CheckClient, *a, **k))
    lines = []
    ok = await runner.check(seconds=0.3, out=lines.append)
    text = "\n".join(lines)
    assert ok, text
    assert "Battery: 87%" in text and "PRESSED   (press 2)" in text
    assert "2 presses seen" in text and "writes without response" in text


def pp_link_with(factory, label, address, log, **kwargs):
    return _RealLink(label, address, log, client_factory=factory, **kwargs)


_RealLink = pp.PawPrintLink


@pytest.mark.asyncio
async def test_assign_explains_a_button_it_cannot_use(tmp_path, monkeypatch, status_file):
    class Unreachable(_CheckClient):
        async def connect(self):
            raise asyncio.TimeoutError()

    async def discover():
        return [pp.FoundButton("47L120300", "AA:BB", -50)]
    monkeypatch.setattr(pp, "discover", discover)
    monkeypatch.setattr(pp, "PawPrintLink", lambda *a, **k: pp_link_with(Unreachable, *a, **k))
    monkeypatch.setattr(runner, "buttons_path", lambda: tmp_path / "buttons.json")
    answers = iter(["", "1", "", "", "", ""])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    lines = []
    await runner.assign(out=lines.append)       # used to end in a traceback
    text = "\n".join(lines)
    assert "Could not use that button" in text and "powerbox" in text
    assert "Saved: " in text and "B2" not in text.split("Saved: ")[1]


# ---------------------------------------------------------------- connecting several buttons (test j)
class _Flaky(_CheckClient):
    """Fails the first N connects per address (address 'DEAD' never connects)."""
    tries: dict = {}

    def __init__(self, address, disconnected_callback=None, timeout=None):
        super().__init__(address, disconnected_callback, timeout)
        self.address = address

    async def connect(self):
        _Flaky.tries[self.address] = _Flaky.tries.get(self.address, 0) + 1
        if self.address == "DEAD" or _Flaky.tries[self.address] < 2:
            raise asyncio.TimeoutError()
        self.is_connected = True


def _harness(tmp_path, monkeypatch, buttons, answers=()):
    _Flaky.tries = {}
    monkeypatch.setattr(runner, "load_buttons", lambda: buttons)
    monkeypatch.setattr(pp, "PawPrintLink", lambda *a, **k: pp_link_with(_Flaky, *a, **k))
    replies = iter(answers)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(replies))
    lines = []
    log = runner.new_log("j")
    return runner.Harness(log, lines.append), lines


@pytest.mark.asyncio
async def test_connect_retries_a_slow_button(tmp_path, monkeypatch, status_file):
    h, lines = _harness(tmp_path, monkeypatch, {"B1": "AA", "B2": "BB"})
    assert await h.connect(("B1", "B2"), retry_pause=0) == ("B1", "B2")
    assert _Flaky.tries == {"AA": 2, "BB": 2}
    assert "B1 did not connect (timed out)" in "\n".join(lines) and "try 2 of 3" in "\n".join(lines)
    await h.close()


@pytest.mark.asyncio
async def test_a_button_that_never_answers_is_explained_and_can_be_left_out(tmp_path, monkeypatch, status_file):
    h, lines = _harness(tmp_path, monkeypatch, {"B1": "AA", "B4": "DEAD"})
    with pytest.raises(ConnectionError, match="B4 did not connect"):
        await h.connect(("B1", "B4"), retry_pause=0)
    text = "\n".join(lines)
    assert _Flaky.tries["DEAD"] == 3
    assert "simultaneous connections" in text and "check B4" in text     # found but never connects
    await h.close()
    h, lines = _harness(tmp_path, monkeypatch, {"B1": "AA", "B4": "DEAD"}, answers=["y"])
    assert await h.connect(("B1", "B4"), retry_pause=0, allow_partial=True) == ("B1",)
    await h.close()


@pytest.mark.asyncio
async def test_a_button_not_found_gets_the_other_hint_and_bad_answers_are_answered(tmp_path, monkeypatch, status_file):
    h, lines = _harness(tmp_path, monkeypatch, {"B1": "DEAD"})

    async def not_found():
        raise ConnectionError("B1 not found in 20 s of scanning")
    monkeypatch.setattr(_Flaky, "connect", lambda self: not_found())
    with pytest.raises(ConnectionError):
        await h.connect(("B1",), retry_pause=0)
    assert "close the bridge app" in "\n".join(lines)
    replies = iter(["", "maybe", "y"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(replies))
    assert await h.yes_no("Go on?") is True
    assert "\n".join(lines).count("Please type y or n") == 2
    await h.close()
