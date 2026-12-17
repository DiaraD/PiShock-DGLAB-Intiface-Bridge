"""A session inside the bridge: device discovery, a run against the hub with fake devices and a scripted
Master, the stop path (B1 on the main thread, before any session code), the watchdog, and the API."""
import asyncio
import threading
import time

import pytest

from pishock_bridge.dglab_civet import CIVET
from pishock_bridge.dglab_connection import RememberedDevice
from pishock_bridge.dglab_output import COYOTE3, OPOSSUM
from pishock_bridge.dglab_pawprint import PAWPRINT
from pishock_bridge.hub import Hub
from pishock_bridge.models import Settings, Shocker
from pishock_bridge.session import setup
from pishock_bridge.session.conductor import FakeConductor
from pishock_bridge.session.core import State
from test_hub import FakeDG, FakeService, enable_api, free_port, hello, request, wait_until

COYOTE = "C0:00:00:00:00:01"
OPOSSUM_A = "C0:00:00:00:00:02"
CIVET_A = "C0:00:00:00:00:03"
PAWS = {n: f"C0:00:00:00:01:0{n}" for n in (1, 2, 3, 4, 6)}


class RecordingAudio:
    def __init__(self):
        self.calls = []
        self.cfg = None

    def __getattr__(self, name):
        def record(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            return {"voices": ["blend"], "current": "blend"} if name == "voices" else True
        return record

    def speak(self, text, tone="neutral", voice=None):
        self.calls.append(("speak", (text, tone), {}))
        return len(self.calls)

    def names(self, name):
        return [c for c in self.calls if c[0] == name]


@pytest.fixture
def shub(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setattr("pishock_bridge.models.config_directory", lambda: tmp_path)
    monkeypatch.setattr("pishock_bridge.session.runner.config_directory", lambda: tmp_path)
    monkeypatch.setattr("pishock_bridge.session.setup.config_directory", lambda: tmp_path)
    monkeypatch.setattr("pishock_bridge.hub.scenes.config_directory", lambda: tmp_path)
    settings = Settings(devices=[Shocker(11, 22, "Collar")])
    remembered = [RememberedDevice(COYOTE, COYOTE3, "Powerbox"), RememberedDevice(OPOSSUM_A, OPOSSUM, "Opossum"),
                  RememberedDevice(CIVET_A, CIVET, "Civet")]
    remembered += [RememberedDevice(addr, PAWPRINT, f"Paw {n}") for n, addr in PAWS.items()]
    settings.dglab_remembered_devices = [d.serialize() for d in remembered]
    settings.pawprint = {addr: {"color": n} for n, addr in PAWS.items()}
    settings.api_token = "secret-token"
    settings.api_port = free_port()
    h = Hub(settings, dg_factory=FakeDG, settings_path=tmp_path / "settings.json")
    h.service = FakeService()
    h.start()
    for address in [COYOTE, OPOSSUM_A, CIVET_A, *PAWS.values()]:
        h.dg_status[address] = "Connected"
    h.audio = RecordingAudio()
    monkeypatch.setattr(h, "audio_sync", lambda *a, **k: None)      # keep the recording audio
    yield h
    if h.session is not None:
        h.session.close(wait=2)
        time.sleep(0.2)                       # let the last release reach the fake PiShock loop
    service = h.service
    h.audio = None
    h.shutdown(wait=1)
    if service is not None:
        service.stop()


def sensor(n):
    return f"pawprint:{PAWS[n]}"


def configure(h, hints=None):
    found = setup.discover(h)
    h.settings.session = setup.auto_fill({}, found, hints or {})
    h.settings.session.update({"openwebui_url": "http://127.0.0.1:1", "master_model_id": "master",
                               "checkin_min_s": 1000, "checkin_max_s": 1001})
    h.save()
    return found


def press(h, n, pressed=True):
    h._dg_event("pawprint", (PAWS[n], "button", {"pressed": pressed}))


class Heartbeats:
    def __init__(self, h, buttons=(1, 2)):
        self.h, self.buttons, self.stop = h, buttons, threading.Event()
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while not self.stop.is_set():
            for n in self.buttons:
                self.h.bus.publish("pawprint.heartbeat", {"sensor": sensor(n), "source": "ping"})
            time.sleep(0.2)


def coyote_level(h, channel="A"):
    return h.ble_manager.managers[COYOTE.upper()].level(channel) if COYOTE.upper() in h.ble_manager.managers \
        else h.ble_manager.managers[COYOTE].level(channel)


# ---------------------------------------------------------------- discovery, auto-fill, checklist
def test_discovery_fills_every_output_and_button_without_typing(shub):
    found = configure(shub)
    session = shub.settings.session
    names = {o["name"]: o for o in session["outputs"]}
    assert set(names) == {"estim-a", "estim-b", "vibe-a", "vibe-b", "shock", "buzz"}
    assert names["shock"]["role"] == "pulse" and names["shock"]["use"] and names["shock"]["ceiling"] == 15
    assert not names["buzz"]["use"] and names["estim-a"]["ceiling"] == 30 and names["vibe-a"]["ceiling"] == 60
    assert session["buttons"] == {f"B{n}": sensor(n) for n in (1, 2, 3, 4)}       # from the colour numbers
    assert session["beacon"] == sensor(6) and session["civet"] == f"civet:{CIVET_A}"
    rows = setup.checklist(session, found, {"tts": True, "detail": "chatterbox ready"}, model_ready=True)
    assert all(ok for _item, ok, _detail in rows), rows
    # the harness's assignment wins over colours; saved choices win over both
    hints = {"B1": PAWS[2], "B2": PAWS[1]}
    swapped = setup.auto_fill({}, found, hints)
    assert swapped["buttons"]["B1"] == sensor(2) and swapped["buttons"]["B2"] == sensor(1)
    kept = setup.auto_fill({"buttons": {"B1": sensor(3)}, "outputs": [{**names["estim-a"], "ceiling": 12}]},
                           found, hints)
    assert kept["buttons"]["B1"] == sensor(3) and {o["name"]: o for o in kept["outputs"]}["estim-a"]["ceiling"] == 12
    shub.dg_status[PAWS[1]] = "Disconnected"
    found = setup.discover(shub)
    rows = dict((item, ok) for item, ok, _d in setup.checklist(session, found, {}, model_ready=False))
    assert not rows["B1 (stop)"] and not rows["Master (Open WebUI)"] and rows["B3 (pull)"]


def test_starting_needs_b1_b2_and_the_master(shub):
    configure(shub)
    shub.settings.session["buttons"].pop("B1")
    with pytest.raises(ValueError, match="B1 is not assigned"):
        shub.start_session(conductor=FakeConductor())
    configure(shub)
    with pytest.raises(ValueError, match="API key"):
        shub.start_session()                                   # no key stored: no real chat


# ---------------------------------------------------------------- a run
def test_a_session_runs_on_the_bridge_and_b1_stops_before_any_session_code(shub):
    configure(shub)
    brief_lines = []

    def master(line):
        if "SESSION BRIEF" in line:
            brief_lines.append(line)
            return 'prepare:scold "There\'s the pull."\nprepare:praise "Good."'
        if "request=DECIDE start" in line:
            return 'game:Count | level:estim=25,vibe=40 | tone:command | speak "Go."'
        return None
    fake = FakeConductor(master)
    beats = Heartbeats(shub)
    try:
        shub.start_session(conductor=fake)
        runner = shub.session
        assert wait_until(lambda: shub.audio.names("prepare"))
        assert "estim-a: level, ceiling 30" in brief_lines[0] and runner.cfg.chat_title[:2] == "20"
        assert any("Ready" in p for p in fake.posts)
        time.sleep(0.3)
        press(shub, 2)
        press(shub, 2, False)
        assert wait_until(lambda: runner.core.state is State.RUNNING)
        assert wait_until(lambda: coyote_level(shub) == 5)                   # 25 % = level 5 of 20
        assert any(c[1] == ("Go.", "command") for c in shub.audio.names("speak"))
        assert any("Game: Count" in p for p in fake.posts)
        snap = shub.session_status()
        assert snap["state"] == "RUNNING" and snap["game"] == "Count" and snap["levels"]["estim-a"] == 25
        # B1: the hub releases everything on the main thread, in the same call
        runner.core.handle = None                       # even if the session's own code were broken
        before = len(shub.service.stops)
        press(shub, 1)
        assert coyote_level(shub) == 0
        # the first STOP after the press is the hub's own, sent in the same call; the session's fail-safe
        # (its code is broken here on purpose) may add a second one at any moment after it
        assert len(shub.service.stops) > before and "B1" in shub.service.stops[before][1]
        assert shub.audio.names("stop_audio")
    finally:
        beats.stop.set()


def test_stop_resume_and_end_through_the_session(shub):
    configure(shub)
    fake = FakeConductor({"*": None})
    beats = Heartbeats(shub)
    try:
        shub.start_session(conductor=fake)
        runner = shub.session
        time.sleep(0.4)
        press(shub, 2)
        press(shub, 2, False)
        assert wait_until(lambda: runner.core.state is State.RUNNING)
        press(shub, 1)
        assert wait_until(lambda: runner.core.state is State.STOPPED)
        assert wait_until(lambda: any(c[1] == ("stop",) for c in shub.audio.names("sound")))
        assert wait_until(lambda: any(c[1][0] == runner.cfg.ooc_stop_line for c in shub.audio.names("speak")))
        fake.typed.append("I'm okay, let's continue with it")
        assert wait_until(lambda: runner.core.state is State.RUNNING, timeout=4)
        shub.release_all_external()                                   # the panic button stops the session too
        assert wait_until(lambda: runner.core.state is State.STOPPED)
        shub.session_hotkey("end")
        assert wait_until(lambda: not runner.thread.is_alive(), timeout=5)
        assert runner.core.state is State.ENDED
        logs = list((shub.settings_path.parent / "sessions").glob("*.jsonl"))
        assert logs and "B1 pressed" in logs[0].read_text()
    finally:
        beats.stop.set()


def test_a_bug_in_the_session_stops_everything_and_the_loop_keeps_going(shub):
    configure(shub)
    beats = Heartbeats(shub)
    try:
        shub.start_session(conductor=FakeConductor({"*": 'game:Count | level:estim=25'}))
        runner = shub.session
        time.sleep(0.4)
        press(shub, 2)
        press(shub, 2, False)
        assert wait_until(lambda: coyote_level(shub) == 5)
        original = runner.core.handle

        def broken(event):
            if event.kind == "button":
                raise RuntimeError("boom")
            return original(event)
        runner.core.handle = broken
        press(shub, 3)                                                # any press now hits the bug
        assert wait_until(lambda: runner.core.state is State.STOPPED)
        assert coyote_level(shub) == 0
        alive = runner.alive_at
        assert wait_until(lambda: runner.alive_at > alive)            # the loop still ticks
    finally:
        beats.stop.set()


def test_the_watchdog_releases_session_levels_when_the_loop_stalls(shub):
    configure(shub)
    beats = Heartbeats(shub)
    try:
        shub.start_session(conductor=FakeConductor({"*": None}))
        runner = shub.session
        shub.session_level(f"dglab:{COYOTE}:A", 40)
        assert wait_until(lambda: coyote_level(shub) == 8)
        runner.close(wait=2)                                          # the loop is gone, state not ENDED
        runner.core.state = State.RUNNING
        shub.tick()
        assert coyote_level(shub) == 0 and shub.service.stops
    finally:
        beats.stop.set()


def test_session_status_and_stop_through_the_api(shub):
    configure(shub)
    url = enable_api(shub)

    async def scenario():
        ws, _ = await hello(url)
        assert (await request(ws, type="session.status"))["state"] == "NONE"
        reply = await request(ws, type="session.stop")
        assert not reply["ok"]
        shub.start_session(conductor=FakeConductor({"*": None}))
        reply = await request(ws, type="session.status")
        assert reply["ok"] and reply["state"] == "SETUP" and reply["template"] == "30-minute session"
        reply = await request(ws, type="session.stop")
        assert reply["ok"]
        await ws.close()
    asyncio.run(scenario())


# ---------------------------------------------------------------- dry run: a scripted Master
def test_scripted_conductor_answers_by_kind_and_can_be_late():
    from pishock_bridge.session.conductor import ScriptedConductor

    async def scenario():
        c = ScriptedConductor(latency_s=0.01, late_every=3, late_s=0.02)
        assert c.kind_of("[bridge] SESSION BRIEF: x") == "brief"
        assert c.kind_of("[bridge] t=00:01:00 state=RUNNING request=DECIDE next game_done") == "game_done"
        first = await c.decide("[bridge] t=0 request=DECIDE next game_done")
        second = await c.decide("[bridge] t=0 request=DECIDE next game_done")
        assert first != second and "speak" in first
        await c.decide("[bridge] t=0 request=INFO update")
        assert c.last_latency == 0.02                       # the third answer was the late one
        c.typed.append("hello")
        assert await c.poll() == [("user", "hello")] and await c.poll() == []
    asyncio.run(scenario())


def test_a_dry_run_runs_the_real_session_with_a_scripted_master(shub, monkeypatch):
    from pishock_bridge.session import conductor as conductor_module
    configure(shub)
    real = conductor_module.ScriptedConductor
    monkeypatch.setattr(conductor_module, "ScriptedConductor",
                        lambda **kw: real(**{**kw, "latency_s": 0.05}))
    beats = Heartbeats(shub)
    try:
        shub.start_dry_run()
        runner = shub.session
        assert runner.dry_run and wait_until(lambda: shub.audio.names("prepare"))
        time.sleep(0.3)
        press(shub, 2)
        press(shub, 2, False)
        assert wait_until(lambda: runner.core.state is State.RUNNING)
        assert wait_until(lambda: coyote_level(shub) == 2)                   # phase reply: level:estim=10
        press(shub, 1)
        assert wait_until(lambda: runner.core.state is State.STOPPED)
        shub.session_typed("I'm okay, let's continue from here")
        assert wait_until(lambda: runner.core.state is State.RUNNING)
        screen = shub.session_status()["screen"]
        whos = {line["who"] for line in screen}
        assert {"bridge", "Master", "participant"} <= whos
        assert any("continue from here" in line["text"] for line in screen if line["who"] == "participant")
        assert shub.session_status()["dry_run"] is True
    finally:
        beats.stop.set()
