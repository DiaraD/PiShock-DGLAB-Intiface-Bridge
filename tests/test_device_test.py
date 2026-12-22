"""The six-minute device test against a simulated person who does what the voice says (or doesn't)."""
import threading
import time
import types

import pytest

from pishock_bridge.session.devicetest import PARTS, angle_gap
from test_hub import wait_until
from test_session_runner import COYOTE, PAWS, configure, press, shub  # noqa: F401 (fixture)

PACE = 0.12


class Voice:
    """The audio player: lines take a moment, and the person hears them."""
    def __init__(self, hub, person, cut=()):
        self.hub, self.person, self.cut, self.n, self.lines = hub, person, cut, 0, []

    def speak(self, text, tone="neutral", voice=None):
        self.n += 1
        self.lines.append(text)
        threading.Thread(target=self._play, args=(self.n, text), daemon=True).start()
        return self.n

    def _play(self, n, text):
        self.hub.bus.publish("play.speaking", {"id": n, "text": text})
        time.sleep(0.4 if "river" in text and "Keep" in text else 0.03)
        self.hub.bus.publish("play.spoken", {"id": n, "interrupted": any(c in text for c in self.cut)})
        self.person.hear(text)

    def prepare(self, lines, voice=None, takes=None):
        return {}

    def line_file(self, text, tone="neutral"):
        return "voice.wav"

    def status(self):
        return {"mic": True}

    def stop_audio(self):
        return True

    def stop(self, wait=0):
        pass


class Person:
    UP, DOWN = (0, 0, 100), (0, 90, 10)

    def __init__(self, hub, deaf=False, one_handed=False, fidget=False, confused=False, first="tip"):
        self.hub, self.deaf, self.one_handed, self.fidget, self.confused = hub, deaf, one_handed, fidget, confused
        self.angle = {1: self.UP, 2: self.UP}
        self.motion, self.db, self.end, self.over = 4, -60.0, first, False
        threading.Thread(target=self._stream, daemon=True).start()

    def _stream(self):
        while not self.over:
            for n in (1, 2):
                self.hub._dg_event("pawprint", (PAWS[n], "raw", {"pressed": False, "acceleration": self.motion,
                                                                "angle": list(self.angle[n]), "voltage": 0,
                                                                "sequence": 0, "tilt": 0}))
            self.hub.bus.publish("hear.level", {"db": self.db, "muted": False})
            time.sleep(0.01)

    def tap(self, n, times=1):
        for _ in range(times):
            press(self.hub, n)
            time.sleep(0.09)
            press(self.hub, n, False)
            time.sleep(0.02)

    def hear(self, text):
        if self.deaf:
            return
        self.motion, self.db = 4, -60.0
        if text.startswith(("Press button two", "This is the last one", "Did ")):
            self.tap(2)
        elif "shake" in text:
            self.motion = 90
        elif "Lower only your left" in text:
            self.angle[1] = self.DOWN
        elif "Lower only your right" in text:
            self.angle[1 if self.one_handed else 2] = self.DOWN
        elif text.startswith(("Raise", "Hold them still")):
            self.angle = {1: self.UP, 2: self.UP}
        elif "three times, with a pause" in text:
            self.tap(2, 3)
        elif "don't press them" in text and self.fidget:
            self.tap(1, 2)
        elif "pull its ring" in text:
            self.tap(3, 3)
        elif "Is it the tip" in text:
            self.tap(2, 1 if self.end == "tip" or self.confused else 2)
            self.end = "base" if self.end == "tip" else "tip"
        elif "hello bridge" in text:
            self.hub.bus.publish("hear.text", {"text": "hello bridge", "confidence": 0.9})
        elif "hum or moan" in text:
            self.db = -30.0


@pytest.fixture
def run(shub, monkeypatch):  # noqa: F811
    monkeypatch.setattr("pishock_bridge.session.devicetest.config_directory", lambda: shub.settings_path.parent
                        if hasattr(shub, "settings_path") else __import__("pathlib").Path("."))
    configure(shub)
    monkeypatch.setattr(shub, "output_level_now", lambda _o: 6)
    patterns = []
    monkeypatch.setattr(shub, "session_pattern", lambda *a: patterns.append(a))
    people = []

    def go(parts=None, cut=(), **person):
        people.append(Person(shub, **person))
        shub.audio = Voice(shub, people[-1], cut)
        shub.start_device_test(parts, pace=PACE)
        return shub.device_test
    go.patterns = patterns
    yield go
    for p in people:
        p.over = True
    if shub.device_test is not None:
        shub.device_test.stop()
        shub.device_test.thread.join(3)


def states(test):
    return {k: v["state"] for k, v in test.results.items()}


def test_someone_who_does_what_the_voice_says_passes_every_part(run, shub):  # noqa: F811
    test = run()
    assert wait_until(lambda: not test.running, 60)
    assert states(test) == {p: "pass" for p, _t in PARTS}, {k: v["detail"] for k, v in test.results.items()}
    assert len(shub.service.pulses) == 2 and all(p[2] <= 10 and p[3] <= 300 for p in shub.service.pulses)
    assert set(test.results["vibe"]["numbers"]["ends"].values()) == {"tip", "base"}
    assert run.patterns and run.patterns[0][2] == "voice.wav"
    assert all(v["means"] for v in test.results.values())
    assert shub.device_test_status()["results"].keys() == test.results.keys()


def test_presses_count_on_a_clock_that_moves_in_steps(run, monkeypatch):
    # Diara's build, 2026-12-22: Windows' clock moves in 16 ms steps, a 90 ms press measured 78 ms and was dropped
    step = 0.015625
    monkeypatch.setattr("pishock_bridge.session.devicetest.time", types.SimpleNamespace(
        monotonic=lambda: int(time.monotonic() / step) * step, strftime=time.strftime))
    test = run(["voice", "press", "vibe"])
    assert wait_until(lambda: not test.running, 60)
    assert set(states(test).values()) == {"pass"}, {k: v["detail"] for k, v in test.results.items()}


def test_a_press_whose_readings_arrive_together_counts(run):
    test = run(["tug"])
    now = time.monotonic()
    test.presses.append(("B2", now, 0.0))
    assert test.pressed("B2", now) == [0.0]


def test_a_sleeve_loaded_the_other_way_round_passes_and_says_what_to_swap(run):
    test = run(["vibe"], first="base")
    assert wait_until(lambda: not test.running, 30)
    assert states(test) == {"vibe": "pass"} and "swap the two plugs" in test.results["vibe"]["detail"]


def test_faults_are_named(run):
    test = run(["voice", "zap", "hands", "press", "vibe"], cut=("window", "river"), one_handed=True, fidget=True,
               confused=True)
    assert wait_until(lambda: not test.running, 60)
    assert states(test) == {p: "fail" for p in ("voice", "zap", "hands", "press", "vibe")}
    detail = {k: v["detail"] for k, v in test.results.items()}
    assert "line 2 cut off" in detail["voice"] and "cut off" in detail["zap"]
    assert "lowering the right hand not noticed" in detail["hands"] and "accidental" in detail["press"]
    assert "not told apart" in detail["vibe"]


def test_silence_from_the_person_never_hangs_the_test(run):
    test = run(["voice", "tug"], deaf=True)
    assert wait_until(lambda: not test.running, 30)
    assert states(test) == {"voice": "fail", "tug": "fail"}


def test_b1_held_stops_everything_and_a_touch_does_not(run, shub):  # noqa: F811
    test = run()
    press(shub, 1)
    time.sleep(0.1)
    press(shub, 1, False)
    time.sleep(0.3)
    assert test.running
    press(shub, 1)
    assert wait_until(lambda: not test.running, 3) and test.error == "stopped with B1"
    assert shub.service.stops
    press(shub, 1, False)


def test_movement_mode_and_output_permission_last_only_as_long_as_the_test(run, shub):  # noqa: F811
    seen = []
    original = shub.ble_manager.configure_outputs

    def record(*args, **kwargs):
        seen.append(({a: o.get("detection") for a, o in (kwargs.get("pawprint") or {}).items()},
                     dict(kwargs.get("session") or {})))
        return original(*args, **kwargs)
    shub.ble_manager.configure_outputs = record
    saved = {a: dict(o) for a, o in shub.settings.pawprint.items()}
    test = run(["tug"])
    assert seen[0][0][PAWS[1]] == seen[0][0][PAWS[2]] == "raw" and seen[0][0].get(PAWS[3]) != "raw"
    assert COYOTE in seen[0][1]
    with pytest.raises(RuntimeError):
        shub.start_session(conductor=object())
    assert wait_until(lambda: not test.running and not seen[-1][1], 20)
    assert seen[-1][0][PAWS[1]] == seen[-1][0][PAWS[2]] == "trigger" and shub.settings.pawprint == saved


def test_one_part_can_be_repeated_without_losing_the_others(run):
    test = run(["tug"])
    assert wait_until(lambda: not test.running, 20)
    again = run(["press"])
    assert wait_until(lambda: not again.running, 20)
    assert set(again.results) == {"tug", "press"}


def test_missing_devices_are_skipped_and_said(run, shub):  # noqa: F811
    for address in list(shub.dg_status):
        if not address.endswith(("01:01", "01:02", "01:03", "01:04", "01:06")):
            shub.dg_status[address] = "Offline"
    test = run(["vibe", "estim"])
    assert wait_until(lambda: not test.running, 20)
    assert states(test) == {"vibe": "skipped", "estim": "skipped"}
    assert "not connected" in test.results["vibe"]["detail"]


def test_angles_wrap_around():
    assert angle_gap((127, 0, 0), (-128, 0, 0)) == 1 and angle_gap((0, 0, 0), (0, 60, -5)) == 60
