"""Play/hear subsystem with a mocked speaker and fake speech/mic workers.

Covers the requirement's list: tone table, a cue interrupting TTS, TTS queue
order, mic mute/resume, word filtering, and graceful degradation. Also the
hub/API wiring and that StopAll never touches audio.
"""
import asyncio
import json
import queue
import threading
import time

import numpy as np
import pytest

from pishock_bridge.play.audio import NullBackend, shape
from pishock_bridge.play.config import CUES, DEFAULT_TONES, PlayConfig
from pishock_bridge.play.cues import CUE_DIR, GENERATORS, load_cues
from pishock_bridge.play.player import Player
from pishock_bridge.play.worker import match_word

RATE = 1000


# ---------------------------------------------------------------- fakes
class FakeStdin:
    def __init__(self, on_line):
        self.on_line = on_line
        self.lines = []

    def write(self, data: bytes):
        for line in data.decode().splitlines():
            self.lines.append(line)
            self.on_line(line)

    async def drain(self):
        pass


class FakeProc:
    """A worker subprocess: first line is the ready message, then replies."""

    def __init__(self, ready=True, respond=None):
        self.out: asyncio.Queue = asyncio.Queue()
        self.loop = asyncio.get_running_loop()
        self.respond = respond or (lambda proc, line: None)
        self.stdin = FakeStdin(lambda line: self.respond(self, line))
        self.stdout = self
        self.returncode = None
        self.send(ready if isinstance(ready, dict) else {"ready": ready, "error": "fake failure"})

    def send(self, obj):
        line = (json.dumps(obj) + "\n").encode() if obj is not None else b""
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self.loop:
            self.out.put_nowait(line)
        else:                                     # from the test thread
            self.loop.call_soon_threadsafe(self.out.put_nowait, line)

    async def readline(self):
        return await self.out.get()

    async def wait(self):
        self.returncode = 0
        return 0

    def terminate(self):
        self.send(None)


def tts_worker(seconds=0.05, fail_ids=(), requests=None):
    """Replies with a fake path that the fake WAV loader turns into samples."""
    def respond(proc, line):
        try:
            request = json.loads(line)
        except ValueError:
            return
        if request.get("op") == "quit":
            proc.send(None)
            return
        if requests is not None:
            requests.append(request)
        rid = request["id"]
        length = seconds(request) if callable(seconds) else seconds
        proc.send({"id": rid, "error": "synth failed"} if rid in fail_ids else {"id": rid, "path": f"{rid}:{length}"})
    return respond


def fake_wav(path):
    _rid, length = path.split(":")
    return np.ones(int(float(length) * RATE), dtype=np.float32), RATE


class Recorder:
    def __init__(self):
        self.events = queue.Queue()
        self.all = []
        self.logs = []

    def publish(self, topic, data):
        self.events.put((topic, data))
        self.all.append((topic, data))

    def log(self, text, level="info"):
        self.logs.append((level, text))

    def wait_for(self, predicate, timeout=3.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if any(predicate(t, d) for t, d in self.all):
                return True
            time.sleep(0.01)
        return False

    def topics(self, prefix):
        return [(t, d) for t, d in self.all if t.startswith(prefix)]


def make_player(cfg=None, tts=None, mic=None, backend=None, spawn_error=None, **cfg_kw):
    cfg = cfg or PlayConfig(enabled=True, unmute_delay_s=0.1, **cfg_kw)
    rec = Recorder()
    procs = {}

    async def spawn(argv):
        if spawn_error is not None:
            raise spawn_error
        mode = argv[2]
        factory = tts if mode == "tts" else mic
        if factory is None:
            raise FileNotFoundError("no worker")
        procs[mode] = factory()
        return procs[mode]

    cues = {name: (np.ones(int(0.05 * RATE), dtype=np.float32), RATE) for name in CUES}
    player = Player(cfg, rec.publish, rec.log, backend=backend or NullBackend(), spawn=spawn,
                    cues=cues, load_wav=fake_wav)
    player.start()
    return player, rec, procs


@pytest.fixture
def stoppers():
    players = []
    yield players
    for player in players:
        player.stop(wait=2)


# ---------------------------------------------------------------- config
def test_tone_table_defaults_and_overrides():
    cfg = PlayConfig()
    assert cfg.voice == "bm_fable,bm_george" and cfg.engine == "kokoro" and not cfg.enabled and not cfg.mic_enabled
    assert (cfg.tones["scold"]["speed"], cfg.tones["scold"]["volume"]) == (1.15, 1.2)
    assert (cfg.tones["praise"]["speed"], cfg.tones["praise"]["volume"]) == (0.9, 0.5)
    for tone in ("command", "tease", "neutral"):
        assert (cfg.tones[tone]["speed"], cfg.tones[tone]["volume"]) == (1.0, 1.0)
    assert cfg.tone("cold")[0] == "neutral" and cfg.tone("playful")[0] == "tease"
    assert cfg.tone("whatever")[0] == "neutral" and cfg.tone("SCOLD")[0] == "scold"
    custom = PlayConfig.from_dict({"voice": "bf_emma", "tones": {"scold": {"volume": 1.5}}})
    assert custom.voice == "bf_emma" and custom.tones["scold"] == {**DEFAULT_TONES["scold"], "volume": 1.5}
    assert PlayConfig().tones["scold"]["volume"] == 1.2          # defaults are not shared
    for bad in ({"engine": "piper"}, {"colour": 1}, {"tones": {"angry": {}}},
                {"tones": {"praise": {"speed": 9}}}, {"unmute_delay_s": 30}):
        with pytest.raises(ValueError):
            PlayConfig.from_dict(bad)


def test_tone_parameters_reach_the_engine_and_volume_the_speaker(stoppers):
    requests = []
    backend = NullBackend()
    player, rec, _ = make_player(tts=lambda: FakeProc(respond=tts_worker(requests=requests)), backend=backend)
    stoppers.append(player)
    ids = [player.speak("a", "scold"), player.speak("b", "praise"), player.speak("c", "cold")]
    assert rec.wait_for(lambda t, d: t == "play.spoken" and d["id"] == ids[-1])
    assert [(r["speed"], r["exaggeration"]) for r in requests] == [
        (1.15, DEFAULT_TONES["scold"]["exaggeration"]), (0.9, DEFAULT_TONES["praise"]["exaggeration"]),
        (1.0, DEFAULT_TONES["neutral"]["exaggeration"])]
    peaks = [round(peak, 3) for _n, peak in backend.played]
    assert peaks == [0.6, 0.25, 0.5]           # normalised to 0.5, then the tone's volume
    speaking = [d["tone"] for t, d in rec.all if t == "play.speaking"]
    assert speaking == ["scold", "praise", "neutral"]


def test_shape_normalises_and_clips():
    loud = shape(np.array([0.0, 2.0, -4.0]), 3.0)
    assert np.max(np.abs(loud)) == 1.0
    assert shape(np.zeros(5), 1.0).max() == 0.0
    assert shape(np.ones((4, 2)), 1.0).shape == (4,)


# ---------------------------------------------------------------- queue and cues
def test_lines_are_spoken_in_order(stoppers):
    player, rec, _ = make_player(tts=lambda: FakeProc(respond=tts_worker(0.05)))
    stoppers.append(player)
    ids = [player.speak(f"line {n}", "command") for n in range(5)]
    assert rec.wait_for(lambda t, d: t == "play.spoken" and d["id"] == ids[-1])
    order = [(t, d["id"]) for t, d in rec.all if t in ("play.speaking", "play.spoken")]
    expected = []
    for i in ids:
        expected += [("play.speaking", i), ("play.spoken", i)]
    assert order == expected
    assert all(not d["interrupted"] and "error" not in d for t, d in rec.all if t == "play.spoken")


def test_a_cue_interrupts_the_line_and_the_queue_continues(stoppers):
    backend = NullBackend()
    lengths = {1: 2.0}
    player, rec, _ = make_player(tts=lambda: FakeProc(respond=tts_worker(lambda r: lengths.get(r["id"], 0.05))),
                                 backend=backend)
    stoppers.append(player)
    first, second = player.speak("a long line", "tease"), player.speak("next", "neutral")
    assert rec.wait_for(lambda t, d: t == "play.speaking" and d["id"] == first)
    started = time.monotonic()
    assert player.sound("checkin")
    assert rec.wait_for(lambda t, d: t == "play.spoken" and d["id"] == first, timeout=1.0)
    assert time.monotonic() - started < 1.0
    spoken = [d for t, d in rec.all if t == "play.spoken"]
    assert spoken[0] == {"id": first, "interrupted": True}
    assert backend.stops >= 1
    assert rec.wait_for(lambda t, d: t == "play.spoken" and d["id"] == second)
    # played: the long line, the cue, then the next line (the cue before it)
    lengths_played = [n for n, _peak in backend.played]
    assert lengths_played[:3] == [2000, 50, 50]
    with pytest.raises(ValueError):
        player.sound("gong")


def test_shipped_cues_exist_and_differ():
    cues = load_cues()
    assert set(cues) == set(CUES) == set(GENERATORS)
    for name in CUES:
        assert (CUE_DIR / f"{name}.wav").is_file()

    def signature(samples, rate):
        spectrum = np.abs(np.fft.rfft(samples))
        return round(len(samples) / rate, 3), int(np.argmax(spectrum) * rate / len(samples) / 50)
    signatures = {name: signature(*cues[name]) for name in CUES}
    assert len(set(signatures.values())) == 3
    durations = {name: sig[0] for name, sig in signatures.items()}
    assert durations["tick"] < 0.05 < durations["count"] < durations["checkin"] <= 0.5


# ---------------------------------------------------------------- microphone
def test_word_filter_accepts_one_word_only():
    words = ("close", "zero", "hold")
    assert match_word(" Close.", words) == "close"
    assert match_word("ZERO!", words) == "zero"
    assert match_word("hold", words) == "hold"
    for text in ("close the door", "hello", "", "hold on", "zero zero", "closer"):
        assert match_word(text, words) is None


def test_mic_is_muted_while_speaking_and_resumes_after(stoppers):
    mic_proc = {}

    def mic():
        mic_proc["p"] = FakeProc()
        return mic_proc["p"]
    player, rec, _ = make_player(tts=lambda: FakeProc(respond=tts_worker(0.3)), mic=mic, mic_enabled=True)
    stoppers.append(player)
    assert rec.wait_for(lambda t, d: t == "play.state" and d["mic"])
    assert player.mic("state") == {"enabled": True, "running": True, "muted": False}
    line = player.speak("Hold. Don't let go.", "command")
    assert rec.wait_for(lambda t, d: t == "play.speaking" and d["id"] == line)
    proc = mic_proc["p"]
    assert proc.stdin.lines[-1] == "mute" and player.muted
    proc.send({"hear": "hold"})                 # the speaker's own voice: dropped
    assert rec.wait_for(lambda t, d: t == "play.spoken" and d["id"] == line)
    time.sleep(0.03)
    assert player.muted                         # still inside the 100 ms resume delay
    assert wait(lambda: not player.muted, 1.0)
    assert proc.stdin.lines[-1] == "unmute"
    assert not rec.topics("hear.")
    proc.send({"hear": "banana"})               # not one of the words: ignored
    proc.send({"hear": "zero"})
    assert rec.wait_for(lambda t, d: t == "hear.zero")
    assert rec.topics("hear.") == [("hear.zero", {"word": "zero"})]
    assert player.mic("disable")["running"] is False
    assert wait(lambda: "quit" in proc.stdin.lines, 1.0)


def test_mic_enable_later_and_unavailable_mic(stoppers):
    player, rec, _ = make_player(tts=lambda: FakeProc(respond=tts_worker()), mic=lambda: FakeProc(ready=False))
    stoppers.append(player)
    assert player.mic("state")["enabled"] is False
    state = player.mic("enable")
    assert state["enabled"] is True and state["running"] is False      # unavailable: silent, logged
    assert any("microphone unavailable" in text for _lvl, text in rec.logs)
    with pytest.raises(ValueError):
        player.mic("louder")


def wait(check, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.01)
    return check()


# ---------------------------------------------------------------- degradation
def test_missing_speech_environment_degrades_to_silence(stoppers):
    player, rec, _ = make_player(spawn_error=FileNotFoundError(r"G:\AI\piper\Scripts\python.exe"))
    stoppers.append(player)
    assert rec.wait_for(lambda t, d: t == "play.state")
    line = player.speak("Check-in. Press two.", "neutral")
    assert rec.wait_for(lambda t, d: t == "play.spoken" and d["id"] == line)
    spoken = [d for t, d in rec.all if t == "play.spoken"][0]
    assert "error" in spoken and not player.tts_ready
    assert player.sound("checkin")              # cues still play without speech
    assert any("speech unavailable" in text for _lvl, text in rec.logs)


def test_engine_errors_and_a_dying_worker(stoppers):
    procs = []

    def tts():
        procs.append(FakeProc(respond=tts_worker(fail_ids=(2,))))
        return procs[-1]
    player, rec, _ = make_player(tts=tts)
    stoppers.append(player)
    a, b, c = player.speak("one"), player.speak("two"), player.speak("three")
    assert rec.wait_for(lambda t, d: t == "play.spoken" and d["id"] == c)
    spoken = {d["id"]: d for t, d in rec.all if t == "play.spoken"}
    assert "error" not in spoken[a] and "synth failed" in spoken[b]["error"] and "error" not in spoken[c]
    procs[0].send(None)                         # worker process ends
    assert wait(lambda: not player.tts_ready, 1.0)
    d = player.speak("four")
    assert rec.wait_for(lambda t, dd: t == "play.spoken" and dd["id"] == d and "error" in dd)


def test_playback_failure_is_reported_not_raised(stoppers):
    class Broken(NullBackend):
        def start(self, samples, rate):
            raise OSError("no output device")
    player, rec, _ = make_player(tts=lambda: FakeProc(respond=tts_worker()), backend=Broken())
    stoppers.append(player)
    line = player.speak("Good.", "praise")
    assert rec.wait_for(lambda t, d: t == "play.spoken" and d["id"] == line)
    assert "no output device" in [d for t, d in rec.all if t == "play.spoken"][0]["error"]
    player.sound("tick")                        # still no exception


def test_publish_errors_never_reach_the_caller(stoppers):
    player = Player(PlayConfig(enabled=True, engine="none"), lambda *_: 1 / 0, lambda *_: 1 / 0,
                    backend=NullBackend(), cues={n: (np.ones(10, dtype=np.float32), RATE) for n in CUES})
    player.start()
    stoppers.append(player)
    assert player.speak("x") and player.sound("count")
    assert player.status()["tts"] is False


def test_stopped_player_refuses_quietly():
    rec = Recorder()
    player = Player(PlayConfig(enabled=True), rec.publish, rec.log)
    assert player.sound("tick") is False
    line = player.speak("hello")
    assert [d for t, d in rec.all if t == "play.spoken"] == [{"id": line, "interrupted": False,
                                                              "error": "audio not running"}]


# ---------------------------------------------------------------- hub and API
from test_hub import enable_api, hello, hub, request   # noqa: E402,F401  (fixture reuse)


class FakePlayer:
    def __init__(self, cfg, publish, log):
        self.cfg, self.publish, self.log = cfg, publish, log
        self.spoken, self.sounds, self.stopped = [], [], threading.Event()

    def start(self):
        pass

    def stop(self, wait=3.0):
        self.stopped.set()

    def speak(self, text, tone):
        self.spoken.append((text, tone))
        return len(self.spoken)

    def sound(self, name):
        self.sounds.append(name)
        return True

    def mic(self, action):
        return {"enabled": action == "enable", "running": False, "muted": False}

    def status(self):
        return {"tts": True}


def test_hub_audio_follows_settings_and_bad_config_is_only_logged(hub, monkeypatch):
    monkeypatch.setattr("pishock_bridge.play.player.Player", FakePlayer)
    assert hub.audio is None
    assert hub.play_speak("hello")["queued"] is False
    hub.settings.play = {"enabled": True, "voice": "bm_george"}
    assert hub.save()
    first = hub.audio
    assert isinstance(first, FakePlayer) and first.cfg.voice == "bm_george"
    hub.save()
    assert hub.audio is first                       # unchanged settings: no restart
    hub.settings.play = {"enabled": True, "engine": "piper"}
    assert hub.save()                               # saved; audio off; nothing else reset
    assert hub.audio is None and first.stopped.wait(1)
    hub.settings.play = {"enabled": True}
    hub.save()
    assert isinstance(hub.audio, FakePlayer)
    hub.settings.play = {}
    hub.save()
    assert hub.audio is None


def test_settings_keep_a_play_section(tmp_path):
    from pishock_bridge.models import Settings, load_settings, save_settings
    settings = Settings(play={"enabled": True, "engine": "chatterbox", "tones": {"scold": {"exaggeration": 1.1}}})
    save_settings(settings, tmp_path / "s.json")
    assert load_settings(tmp_path / "s.json").play["engine"] == "chatterbox"
    with pytest.raises(ValueError):
        Settings(play=["x"]).validate()


def test_play_requests_through_the_api(hub, monkeypatch):
    monkeypatch.setattr("pishock_bridge.play.player.Player", FakePlayer)
    hub.settings.play = {"enabled": True}
    url = enable_api(hub)

    async def scenario():
        ws, _ = await hello(url)
        reply = await request(ws, type="play.speak", text="Good. That's the one.", tone="praise")
        assert reply["ok"] and reply == {**reply, "queued": True, "speech": 1}
        reply = await request(ws, type="play.sound", name="checkin")
        assert reply["ok"] and reply["played"]
        reply = await request(ws, type="play.sound", name="gong")
        assert not reply["ok"] and "checkin" in reply["error"]
        reply = await request(ws, type="play.mic", action="enable")
        assert reply["ok"] and reply["enabled"]
        reply = await request(ws, type="play.mic", action="loud")
        assert not reply["ok"]
        reply = await request(ws, type="play.speak", text="")
        assert not reply["ok"]
        reply = await request(ws, type="play.status")
        assert reply["ok"] and reply["tts"]
        await ws.close()
    asyncio.run(scenario())
    assert hub.audio.spoken == [("Good. That's the one.", "praise")] and hub.audio.sounds == ["checkin"]


def test_stop_all_never_waits_on_audio(hub, monkeypatch):
    class Stuck(FakePlayer):
        def speak(self, text, tone):
            time.sleep(10)

        def stop(self, wait=3.0):
            time.sleep(10)
    monkeypatch.setattr("pishock_bridge.play.player.Player", Stuck)
    hub.settings.play = {"enabled": True}
    hub.save()
    started = time.monotonic()
    hub.release_all_external()
    hub.settings.play = {}
    hub.save()                                   # stopping a stuck player happens off-thread
    assert time.monotonic() - started < 1.0
    assert hub.service.stops
    time.sleep(0.2)


# ---------------------------------------------------------------- the real worker, stub engine
STUB_KOKORO = '''
import numpy as np
class KPipeline:
    def __init__(self, lang_code, **kw):
        assert lang_code == "b", lang_code
    def __call__(self, text, voice, speed):
        assert voice == "bm_fable,bm_george"
        yield text, "", np.full(int(2400 / speed), 0.1, dtype="float32")
'''


def test_real_worker_subprocess_with_a_stub_engine(tmp_path, monkeypatch, stoppers):
    import sys
    (tmp_path / "kokoro").mkdir()
    (tmp_path / "kokoro" / "__init__.py").write_text(STUB_KOKORO)
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    backend = NullBackend()
    rec = Recorder()
    player = Player(PlayConfig(enabled=True, python=sys.executable), rec.publish, rec.log, backend=backend)
    player.start()
    stoppers.append(player)
    ids = [player.speak("There's the pull.", "scold"), player.speak("Good.", "praise")]
    assert rec.wait_for(lambda t, d: t == "play.spoken" and d["id"] == ids[-1], timeout=20)
    spoken = [d for t, d in rec.all if t == "play.spoken"]
    assert all("error" not in d for d in spoken), spoken
    assert [n for n, _ in backend.played] == [int(2400 / 1.15), int(2400 / 0.9)]
    assert player.status()["detail"] == "kokoro ready"


def test_worker_reports_a_missing_engine(tmp_path):
    import subprocess
    import sys
    from pishock_bridge.play.player import worker_path
    result = subprocess.run([sys.executable, "-I", str(worker_path()), "tts", "--engine", "chatterbox",
                             "--outdir", str(tmp_path)], input="", capture_output=True, text=True, timeout=60)
    first = json.loads(result.stdout.splitlines()[0])
    assert first["ready"] is False
    assert "chatterbox" in first["error"].lower() or "No module" in first["error"]
