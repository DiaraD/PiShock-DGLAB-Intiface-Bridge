"""Play/hear subsystem with a mocked speaker and fake speech/mic workers.

Covers the requirement's list (tone table, a cue interrupting TTS, TTS queue
order, mic mute/resume, word filtering, graceful degradation) and the
additions: voice cache and line bank, voices, metronome, countdown,
dictation, loudness, headphones mode, GPU fallback, hub/API wiring, and
that StopAll never touches audio.
"""
import asyncio
import json
import os
import queue
import sys
import threading
import time

import numpy as np
import pytest
import soundfile as sf

from pishock_bridge.play.audio import MixerBackend, NullBackend, resample, shape
from pishock_bridge.play.cache import VoiceCache
from pishock_bridge.play.config import CUES, DEFAULT_TONES, PlayConfig
from pishock_bridge.play.cues import CUE_DIR, GENERATORS, load_cues
from pishock_bridge.play.player import NUMBER_WORDS, Player
from pishock_bridge.play.worker import Endpointer, keep_segment, match_word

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

    def __init__(self, ready=True, respond=None, argv=None):
        self.argv = argv or []
        self.out: asyncio.Queue = asyncio.Queue()
        self.loop = asyncio.get_running_loop()
        self.respond = respond or (lambda proc, line: None)
        self.stdin = FakeStdin(lambda line: self.respond(self, line))
        self.stdout = self
        self.returncode = None
        self.send(ready if isinstance(ready, dict) else {"ready": ready, "error": "fake failure"})

    def arg(self, name):
        return self.argv[self.argv.index(name) + 1]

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


def tts_worker(seconds=0.05, fail_ids=(), requests=None, delay=0.0):
    """Writes a real WAV of `seconds` (or seconds(request)) into the worker's --outdir."""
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
        if rid in fail_ids:
            proc.send({"id": rid, "error": "synth failed"})
            return
        length = seconds(request) if callable(seconds) else seconds
        path = os.path.join(proc.arg("--outdir"), f"{rid}.wav")
        sf.write(path, np.full(int(length * RATE), 0.2, dtype=np.float32), RATE)
        reply = {"id": rid, "path": path, "seconds": length}
        if delay:
            proc.loop.call_later(delay, proc.out.put_nowait, (json.dumps(reply) + "\n").encode())
        else:
            proc.send(reply)
    return respond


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
            if any(predicate(t, d) for t, d in list(self.all)):
                return True
            time.sleep(0.01)
        return False

    def topics(self, prefix):
        return [(t, d) for t, d in list(self.all) if t.startswith(prefix)]

    def data(self, topic):
        return [d for t, d in list(self.all) if t == topic]


def wait(check, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.01)
    return check()


@pytest.fixture
def stoppers():
    players = []
    yield players
    for player in players:
        player.stop(wait=2)


@pytest.fixture
def make(tmp_path, stoppers):
    """make(tts=..., mic=..., backend=..., spawn_error=..., wait_ready=..., **config) -> (player, recorder, procs)"""
    def factory(tts=None, mic=None, backend=None, spawn_error=None, cfg=None, wait_ready=True, **cfg_kw):
        cfg_kw.setdefault("bank_on_start", False)
        cfg_kw.setdefault("unmute_delay_s", 0.1)
        cfg = cfg or PlayConfig.from_dict({"enabled": True, "cache_dir": str(tmp_path / "cache"), **cfg_kw})
        rec = Recorder()
        procs = {}

        async def spawn(argv, env=None):
            if spawn_error is not None:
                raise spawn_error
            mode = argv[2]
            factory_ = tts if mode == "tts" else mic
            if factory_ is None:
                raise FileNotFoundError("no worker")
            proc = factory_()
            proc.argv = argv
            procs[mode] = proc
            return proc

        cues = {name: (np.ones(int(0.05 * RATE), dtype=np.float32), RATE) for name in CUES}
        player = Player(cfg, rec.publish, rec.log, backend=backend or NullBackend(), spawn=spawn, cues=cues)
        player.start()
        stoppers.append(player)
        if tts is not None and wait_ready:
            assert rec.wait_for(lambda t, d: t == "play.state" and not d.get("loading"))
        return player, rec, procs
    return factory


def tts(**kw):
    return lambda: FakeProc(respond=tts_worker(**kw))


def spoken(rec, speech_id):
    return rec.wait_for(lambda t, d: t == "play.spoken" and d["id"] == speech_id, timeout=5)


# ---------------------------------------------------------------- config
def test_tone_table_defaults_and_overrides():
    cfg = PlayConfig()
    assert cfg.voice == "bm_fable,bm_george" and not cfg.enabled and not cfg.mic_enabled
    assert cfg.output == "speaker" and cfg.whisper_device == "cpu"
    assert (cfg.tones["scold"]["speed"], cfg.tones["scold"]["volume"]) == (1.15, 1.2)
    assert (cfg.tones["praise"]["speed"], cfg.tones["praise"]["volume"]) == (0.9, 0.5)
    for tone in ("command", "tease", "neutral"):
        assert (cfg.tones[tone]["speed"], cfg.tones[tone]["volume"]) == (1.0, 1.0)
    assert cfg.tone("cold")[0] == "neutral" and cfg.tone("playful")[0] == "tease"
    assert cfg.tone("whatever")[0] == "neutral" and cfg.tone("SCOLD")[0] == "scold"
    custom = PlayConfig.from_dict({"voice": "bf_emma", "tones": {"scold": {"volume": 1.5}}})
    assert custom.voice == "bf_emma" and custom.tones["scold"] == {**DEFAULT_TONES["scold"], "volume": 1.5}
    assert PlayConfig().tones["scold"]["volume"] == 1.2          # defaults are not shared
    for bad in ({"engine": "piper"}, {"colour": 1}, {"tones": {"angry": {}}}, {"tones": {"praise": {"speed": 9}}},
                {"unmute_delay_s": 30}, {"output": "earbuds"}, {"takes": 9}, {"voices": {"bad/name": {}}},
                {"voices": {"a": {"pitch": 2}}}, {"default_voice": "nobody"}):
        with pytest.raises(ValueError):
            PlayConfig.from_dict(bad)


def test_voices_and_environments():
    cfg = PlayConfig.from_dict({"voice": "bm_george", "reference_wav": "r.wav"})
    assert cfg.all_voices() == {"default": {"voice": "bm_george", "reference_wav": "r.wav"}}
    cfg = PlayConfig.from_dict({"voices": {"blend": {"reference_wav": "b.wav"}, "warm": {"reference_wav": "w.wav"}},
                                "default_voice": "warm"})
    assert list(cfg.all_voices()) == ["blend", "warm"] and cfg.first_voice() == "warm"
    cfg = PlayConfig.from_dict({"engine": "kokoro", "python": "main", "kokoro_python": "kok"})
    assert cfg.engine_python() == "kok"
    assert PlayConfig.from_dict({"engine": "chatterbox", "python": "main", "kokoro_python": "kok"}).engine_python() \
        == "main"


def test_shape_resample_and_mixer():
    loud = shape(np.array([0.0, 2.0, -4.0]), 3.0)
    assert np.max(np.abs(loud)) == 1.0
    assert shape(np.zeros(5), 1.0).max() == 0.0
    assert shape(np.ones((4, 2)), 1.0).shape == (4,)
    assert len(resample(np.ones(24000, dtype=np.float32), 24000)) == 48000

    class Stream:
        def __init__(self, callback):
            self.callback = callback

        def start(self):
            pass

        def stop(self):
            pass

        def close(self):
            pass
    mixer = MixerBackend(stream_factory=Stream)
    a = mixer.start(np.full(4800, 0.3, dtype=np.float32), 48000)
    mixer.start(np.full(2400, 0.5, dtype=np.float32), 48000)
    out = np.zeros((2400, 1), dtype=np.float32)
    mixer.stream.callback(out, 2400, None, None)
    assert np.allclose(out[:, 0], 0.8)                         # two sounds at once are mixed
    mixer.stop(a)
    mixer.stream.callback(out, 2400, None, None)
    assert np.allclose(out[:, 0], 0.0) and not mixer.sources   # stopped / finished sounds are gone


# ---------------------------------------------------------------- speaking
def test_tone_parameters_reach_the_engine_and_volume_the_speaker(make):
    requests, backend = [], NullBackend()
    player, rec, _ = make(tts=tts(requests=requests), backend=backend, engine="chatterbox")
    ids = [player.speak("a", "scold"), player.speak("b", "praise"), player.speak("c", "cold")]
    assert spoken(rec, ids[-1])
    assert [(r["exaggeration"], r["cfg_weight"]) for r in requests] == [
        (0.9, 0.3), (0.4, 0.5), (0.5, 0.5)]
    peaks = [round(peak, 3) for _n, peak in backend.played]
    assert peaks == [0.6, 0.25, 0.5]           # normalised to 0.5, then the tone's volume
    assert [d["tone"] for d in rec.data("play.speaking")] == ["scold", "praise", "neutral"]


def test_lines_are_spoken_in_order(make):
    player, rec, _ = make(tts=tts(seconds=0.05))
    ids = [player.speak(f"line {n}", "command") for n in range(5)]
    assert spoken(rec, ids[-1])
    order = [(t, d["id"]) for t, d in rec.all if t in ("play.speaking", "play.spoken")]
    expected = []
    for i in ids:
        expected += [("play.speaking", i), ("play.spoken", i)]
    assert order == expected
    assert all(not d["interrupted"] and "error" not in d for d in rec.data("play.spoken"))


def test_a_line_asked_for_while_audio_is_still_starting_waits_for_it(tmp_path, stoppers, monkeypatch):
    # Diara's build, 2026-12-20: on a busy PC start() gave up waiting after 5 s, and the first lines failed with
    # "audio not running". A line now waits for a start that is still under way.
    import pishock_bridge.play.player as player_module
    started = threading.Event()

    def slow_cues():
        started.set()
        time.sleep(0.8)
        return {name: (np.ones(int(0.05 * RATE), dtype=np.float32), RATE) for name in CUES}
    monkeypatch.setattr(player_module, "load_cues", slow_cues)
    cfg = PlayConfig.from_dict({"enabled": True, "cache_dir": str(tmp_path / "cache"), "bank_on_start": False})
    rec = Recorder()
    player = Player(cfg, rec.publish, rec.log, backend=NullBackend(), spawn=None)
    stoppers.append(player)
    player.thread = threading.Thread(target=player._thread_main, daemon=True)
    player.thread.start()                       # as if start() had already given up waiting
    assert started.wait(3)
    speech_id = player.speak("Good.", "praise")
    assert not any(d.get("error") == "audio not running" for d in rec.data("play.spoken"))
    assert player.loop is not None and speech_id


def test_a_cue_interrupts_the_line_and_the_next_line_waits_for_it(make):
    backend = NullBackend()
    player, rec, _ = make(tts=tts(seconds=lambda r: 2.0 if r["text"] == "long" else 0.05), backend=backend)
    first, second = player.speak("long", "tease"), player.speak("next", "neutral")
    assert rec.wait_for(lambda t, d: t == "play.speaking" and d["id"] == first)
    started = time.monotonic()
    assert player.sound("checkin")
    assert spoken(rec, first)
    assert time.monotonic() - started < 1.0
    assert rec.data("play.spoken")[0] == {"id": first, "interrupted": True}
    assert backend.stops >= 1
    assert spoken(rec, second)
    assert [n for n, _peak in backend.played][:3] == [2000, 50, 50]   # long line, cue, then the next line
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
    assert len(set(signatures.values())) == 4
    durations = {name: sig[0] for name, sig in signatures.items()}
    assert durations["tick"] < 0.05 < durations["count"] < durations["checkin"] <= 0.5 < durations["stop"]
    pitch = {name: sig[1] for name, sig in signatures.items()}
    assert pitch["stop"] < pitch["count"] < pitch["checkin"] < pitch["tick"]   # stop is the lowest


# ---------------------------------------------------------------- cache, bank, voices
def test_lines_are_cached_and_repeat_instantly(make):
    requests = []
    player, rec, _ = make(tts=tts(requests=requests))
    first = player.speak("Good. That's the one.", "praise")
    assert spoken(rec, first)
    again = player.speak("Good.  That's the one. ", "praise")          # same line, other spacing
    assert spoken(rec, again)
    other_tone = player.speak("Good. That's the one.", "scold")
    assert spoken(rec, other_tone)
    assert [r["text"] for r in requests] == ["Good. That's the one.", "Good. That's the one."]
    assert [d["cached"] for d in rec.data("play.speaking")] == [False, True, False]
    assert player.status()["bank_lines"] == 2


def test_cached_volume_follows_the_tone_table_not_the_recording(make, tmp_path):
    backend = NullBackend()
    player, rec, _ = make(tts=tts(), backend=backend, engine="chatterbox")
    a = player.speak("Hold.", "command")
    assert spoken(rec, a)
    player.stop()
    cfg = PlayConfig.from_dict({"enabled": True, "engine": "chatterbox", "cache_dir": str(tmp_path / "cache"),
                                "bank_on_start": False, "tones": {"command": {"volume": 0.4}}})
    player2, rec2, _ = make(tts=tts(), backend=backend, cfg=cfg)
    b = player2.speak("Hold.", "command")
    assert spoken(rec2, b)
    assert rec2.data("play.speaking")[0]["cached"] is True
    assert round(backend.played[-1][1], 3) == 0.2


def test_prepare_makes_takes_in_the_background_and_live_lines_go_first(make):
    requests = []
    player, rec, _ = make(tts=tts(requests=requests, delay=0.05))
    result = player.prepare([{"text": f"Line {n}.", "tone": "tease"} for n in range(4)], takes=2)
    assert result == {"queued": 4, "ready": 0, "voice": "default"}
    assert rec.wait_for(lambda t, d: t == "play.prepared")
    live = player.speak("Now.", "command")
    assert spoken(rec, live)
    assert rec.wait_for(lambda t, d: t == "play.prepared" and d["pending"] == 0, timeout=5)
    texts = [r["text"] for r in requests]
    assert texts.index("Now.") < len(texts) - 2                  # it did not wait for the whole bank
    assert texts.count("Line 0.") == 2 and texts.count("Line 3.") == 2
    bank = player.bank()
    assert {(e["text"], e["takes"]) for e in bank["lines"]} >= {("Line 0.", 2), ("Line 3.", 2)}
    assert player.prepare([("Line 0.", "tease")], takes=2) == {"queued": 0, "ready": 1, "voice": "default"}
    with pytest.raises(ValueError):
        player.prepare([("x", "tease")], takes=9)


def test_takes_are_varied(tmp_path):
    cache = VoiceCache(tmp_path)
    for n in range(3):
        src = tmp_path / f"src{n}.wav"
        sf.write(src, np.zeros(10, dtype=np.float32), RATE)
        cache.add("k", src, {"text": "Good.", "tone": "praise", "voice": "default"})
    picks = [cache.pick("k", "vary").name for _ in range(30)]
    assert all(a != b for a, b in zip(picks, picks[1:]))
    assert VoiceCache(tmp_path).takes("k") == 3                     # survives a restart
    assert cache.clear() == 1 and cache.takes("k") == 0 and VoiceCache(tmp_path).takes("k") == 0


def test_voices_are_chosen_per_line_and_per_session(make, tmp_path):
    requests = []
    voices = {"blend": {"reference_wav": "blend.wav"}, "warm": {"reference_wav": "warm.wav"}}
    player, rec, procs = make(tts=tts(requests=requests), engine="chatterbox", voices=voices, default_voice="blend")
    assert procs["tts"].arg("--reference") == "blend.wav"
    a = player.speak("Good.", "praise")
    b = player.speak("Good.", "praise", voice="warm")
    assert spoken(rec, b)
    assert [r["reference"] for r in requests] == ["blend.wav", "warm.wav"]
    assert player.set_voice("warm") == {"voices": ["blend", "warm"], "current": "warm"}
    c = player.speak("Good.", "praise")
    assert spoken(rec, c)
    assert len(requests) == 2 and rec.data("play.speaking")[-1]["cached"] is True
    with pytest.raises(ValueError):
        player.set_voice("nobody")
    with pytest.raises(ValueError):
        player.speak("x", voice="nobody")
    assert a


# ---------------------------------------------------------------- metronome and countdown
def test_metronome_keeps_time_and_mixes_under_speech(make):
    backend = NullBackend()
    player, rec, _ = make(tts=tts(seconds=lambda r: 0.6), backend=backend)
    started = time.monotonic()
    player.metronome("start", bpm=300, beats=6, accent_every=3)
    line = player.speak("Keep going.", "command")
    assert rec.wait_for(lambda t, d: t == "play.metronome" and not d["running"], timeout=3)
    elapsed = time.monotonic() - started
    assert 1.0 < elapsed < 1.8                                   # 6 beats at 0.2 s, then one interval
    ticks = [peak for n, peak in backend.played if n == 50]
    assert len(ticks) == 6 and round(ticks[0], 2) == 0.8 and round(ticks[1], 2) == 0.5   # accent every 3rd
    assert spoken(rec, line)
    assert not rec.data("play.spoken")[0]["interrupted"]
    assert rec.data("play.metronome")[-1]["played"] == 6
    with pytest.raises(ValueError):
        player.metronome("start", bpm=1000)


def test_metronome_stops_on_request_and_skips_ticks_over_speech_without_mixing(make):
    class OneAtATime(NullBackend):
        mixes = False
    backend = OneAtATime()
    player, rec, _ = make(tts=tts(seconds=lambda r: 1.0), backend=backend)
    line = player.speak("Long line.", "command")
    assert rec.wait_for(lambda t, d: t == "play.speaking")
    player.metronome("start", bpm=240, seconds=10)
    time.sleep(0.5)
    assert player.metronome("state")["running"]
    assert not [n for n, _ in backend.played if n == 50]         # no ticks over the line
    assert spoken(rec, line)
    assert wait(lambda: [n for n, _ in backend.played if n == 50], 1.0)
    player.metronome("stop")
    assert not player.metronome("state")["running"]
    assert rec.data("play.metronome")[-1]["running"] is False


def test_countdown_uses_prepared_numbers_or_the_count_cue(make):
    player, rec, _ = make(tts=tts(seconds=0.1))
    player.countdown(start=3, interval_s=0.5)
    assert rec.wait_for(lambda t, d: t == "play.countdown" and d.get("done"), timeout=4)
    assert [d["n"] for d in rec.data("play.countdown") if "n" in d] == [3, 2, 1]
    assert not any(d.get("spoken") for d in rec.data("play.countdown"))
    player.prepare([(word, "command") for word in NUMBER_WORDS[:2]], takes=1)
    assert rec.wait_for(lambda t, d: t == "play.prepared" and d["pending"] == 0, timeout=4)
    rec.all.clear()
    player.countdown(start=2, interval_s=0.5)
    assert rec.wait_for(lambda t, d: t == "play.countdown" and d.get("done"), timeout=4)
    assert [d["spoken"] for d in rec.data("play.countdown") if "n" in d] == [True, True]
    player.countdown(start=5, interval_s=1)
    player.countdown("stop")
    assert rec.wait_for(lambda t, d: t == "play.countdown" and d.get("stopped"))
    with pytest.raises(ValueError):
        player.countdown(start=20)


# ---------------------------------------------------------------- microphone
def test_countdown_says_zero_and_lines_wait_until_it_is_over(make):
    player, rec, backend = make(tts())
    player.countdown("start", start=2, interval_s=0.5, zero=True)
    time.sleep(0.1)
    line = player.speak("Wait for it.")
    assert rec.wait_for(lambda t, d: t == "play.countdown" and d.get("done"), 4)
    assert [d["n"] for d in rec.data("play.countdown") if "n" in d] == [2, 1, 0]
    assert spoken(rec, line)
    order = [(t, d) for t, d in rec.all if t in ("play.countdown", "play.speaking")]
    assert order[-1][0] == "play.speaking"                        # after the count, not chopped by a number
    assert [d["interrupted"] for t, d in rec.all if t == "play.spoken" and d["id"] == line] == [False]


def test_a_stopped_countdown_lets_the_next_line_play(make):
    player, rec, backend = make(tts())
    player.countdown("start", start=10, interval_s=1.0, zero=True)
    player.stop_audio()
    line = player.speak("Still here.")
    assert spoken(rec, line)


def test_skip_drops_only_the_named_lines(make):
    player, rec, backend = make(tts(seconds=1.0))
    first, second, third = player.speak("Rules."), player.speak("Press two."), player.speak("Mine.")
    assert rec.wait_for(lambda t, d: t == "play.speaking" and d["id"] == first)
    player.skip([first, second])
    assert rec.wait_for(lambda t, d: t == "play.speaking" and d["id"] == third, 2)
    ends = {d["id"]: d.get("error") for d in rec.data("play.spoken")}
    assert ends[first] == ends[second] == "skipped"


def test_counted_numbers_lose_their_leading_silence():
    from pishock_bridge.play.player import trim_start
    samples = np.concatenate([np.zeros(300), np.full(100, 0.5)]).astype(np.float32)
    cut, rate = trim_start(samples, 1000)
    assert len(cut) == 110 and rate == 1000
    assert len(trim_start(np.zeros(50, dtype=np.float32), 1000)[0]) == 50


def mic_factory(store):
    def mic():
        store["p"] = FakeProc()
        return store["p"]
    return mic


def test_word_filter_accepts_one_word_only():
    words = ("close", "zero", "hold")
    assert match_word(" Close.", words) == "close"
    assert match_word("ZERO!", words) == "zero"
    assert match_word("hold", words) == "hold"
    for text in ("close the door", "hello", "", "hold on", "zero zero", "closer"):
        assert match_word(text, words) is None


def test_hallucinations_are_dropped():
    assert keep_segment("I'm fine, keep going.", 0.1, -0.3, 1.2)
    assert keep_segment("Red.", 0.2, -0.5, 1.0)
    for text in ("Thank you for watching!", "Thanks for watching.", "...", "", " you"):
        assert not keep_segment(text, 0.1, -0.3, 1.2)
    assert not keep_segment("no no no no no no no no", 0.1, -0.3, 3.0)
    assert not keep_segment("mm hmm", 0.8, -1.0, 1.0)
    assert not keep_segment("garbled", 0.1, -1.5, 1.0)


def test_endpointer_cuts_utterances_and_ignores_noise():
    ep = Endpointer(end_silence_s=0.3)
    frame = np.zeros(480, dtype=np.float32)
    done = []
    for _ in range(50):
        assert ep.push(frame, -65.0) is None                     # quiet room
    for _ in range(2):
        assert ep.push(frame, -30.0) is None                     # a 60 ms click is not speech
    for _ in range(20):
        assert ep.push(frame, -62.0) is None
    for _ in range(30):
        done.append(ep.push(frame, -25.0))                       # 0.9 s of speech
    for _ in range(12):
        done.append(ep.push(frame, -62.0))
    utterances = [d for d in done if d is not None]
    assert len(utterances) == 1 and 30 <= len(utterances[0]) <= 30 + 10 + 12


def test_dictation_mute_resume_words_and_levels(make):
    store = {}
    player, rec, _ = make(tts=tts(seconds=0.3), mic=mic_factory(store), mic_enabled=True)
    assert rec.wait_for(lambda t, d: t == "play.state" and d["mic"])
    assert player.mic("state") == {"enabled": True, "running": True, "muted": False, "output": "speaker"}
    proc = store["p"]
    proc.send({"level": -41.5})
    proc.send({"text": "I'm still here.", "seconds": 1.1, "confidence": 0.8})
    assert rec.wait_for(lambda t, d: t == "hear.text")
    assert rec.data("hear.text") == [{"text": "I'm still here.", "seconds": 1.1, "confidence": 0.8}]
    assert rec.data("hear.level")[0] == {"db": -41.5, "muted": False}
    line = player.speak("Hold. Don't let go.", "command")
    assert rec.wait_for(lambda t, d: t == "play.speaking" and d["id"] == line)
    assert proc.stdin.lines[-1] == "mute" and player.muted
    proc.send({"text": "Hold.", "word": "hold"})                 # the speaker's own voice: dropped
    assert spoken(rec, line)
    time.sleep(0.03)
    assert player.muted                                          # still inside the 100 ms resume delay
    assert wait(lambda: not player.muted, 1.0)
    assert proc.stdin.lines[-1] == "unmute"
    assert not rec.topics("hear.hold")
    proc.send({"text": "banana", "word": "banana"})              # not one of the words: no word event
    proc.send({"text": "Zero.", "word": "zero"})
    assert rec.wait_for(lambda t, d: t == "hear.zero")
    assert rec.topics("hear.zero") == [("hear.zero", {"word": "zero"})] and not rec.topics("hear.banana")
    assert player.mic("disable")["running"] is False
    assert wait(lambda: "quit" in proc.stdin.lines, 1.0)


def test_headphones_never_mute_the_mic(make):
    store = {}
    player, rec, _ = make(tts=tts(seconds=0.3), mic=mic_factory(store), mic_enabled=True, output="headphones")
    assert rec.wait_for(lambda t, d: t == "play.state" and d["mic"])
    line = player.speak("Talk to me.", "tease")
    assert rec.wait_for(lambda t, d: t == "play.speaking")
    store["p"].send({"text": "Red.", "confidence": 0.9})
    assert rec.wait_for(lambda t, d: t == "hear.text")
    assert spoken(rec, line)
    assert "mute" not in store["p"].stdin.lines
    assert player.set_output("speaker") == {"output": "speaker"}
    with pytest.raises(ValueError):
        player.set_output("earbuds")


def test_mic_enable_later_and_unavailable_mic(make):
    player, rec, _ = make(tts=tts(), mic=lambda: FakeProc(ready=False))
    assert player.mic("state")["enabled"] is False
    state = player.mic("enable")
    assert state["enabled"] is True and state["running"] is False      # unavailable: silent, logged
    assert any("microphone unavailable" in text for _lvl, text in rec.logs)
    with pytest.raises(ValueError):
        player.mic("louder")


# ---------------------------------------------------------------- degradation
def test_missing_speech_environment_degrades_to_silence(make):
    player, rec, _ = make(spawn_error=FileNotFoundError(r"G:\AI\piper\Scripts\python.exe"))
    assert rec.wait_for(lambda t, d: t == "play.state" and not d.get("loading"))
    line = player.speak("Check-in. Press two.", "neutral")
    assert spoken(rec, line)
    assert "error" in rec.data("play.spoken")[0] and not player.tts_ready
    assert player.sound("checkin")              # cues still play without speech
    assert player.metronome("start", bpm=120, beats=2)
    assert any("speech unavailable" in text for _lvl, text in rec.logs)


def test_engine_errors_and_a_dying_worker(make):
    procs = []

    def factory():
        procs.append(FakeProc(respond=tts_worker(fail_ids=(2,))))
        return procs[-1]
    player, rec, _ = make(tts=factory)
    a, b, c = player.speak("one"), player.speak("two"), player.speak("three")
    assert spoken(rec, c)
    result = {d["id"]: d for d in rec.data("play.spoken")}
    assert "error" not in result[a] and "synth failed" in result[b]["error"] and "error" not in result[c]
    procs[0].send(None)                         # worker process ends
    assert wait(lambda: not player.tts_ready, 1.0)
    d = player.speak("four")
    assert rec.wait_for(lambda t, dd: t == "play.spoken" and dd["id"] == d and "error" in dd)
    e = player.speak("one")                     # cached lines still play
    assert spoken(rec, e) and "error" not in rec.data("play.spoken")[-1]


def test_playback_failure_is_reported_not_raised(make):
    class Broken(NullBackend):
        def start(self, samples, rate):
            raise OSError("no output device")
    player, rec, _ = make(tts=tts(), backend=Broken())
    line = player.speak("Good.", "praise")
    assert spoken(rec, line)
    assert "no output device" in rec.data("play.spoken")[0]["error"]
    player.sound("tick")                        # still no exception
    player.metronome("start", bpm=200, beats=2)


def test_device_moves_are_reported(make):
    def respond(proc, line):
        request = json.loads(line)
        if request.get("op") == "quit":
            return
        path = os.path.join(proc.arg("--outdir"), "x.wav")
        sf.write(path, np.zeros(10, dtype=np.float32), RATE)
        proc.send({"id": request["id"], "path": path, "device": "cpu", "note": "graphics memory ran out"})
    player, rec, _ = make(tts=lambda: FakeProc(ready={"ready": True, "device": "cuda", "vram_gb": 3.2},
                                               respond=respond))
    assert player.status()["device"] == "cuda" and player.status()["vram_gb"] == 3.2
    assert "on cuda, 3.2 GB" in player.status()["detail"]
    assert spoken(rec, player.speak("x"))
    assert player.status()["device"] == "cpu"
    assert any("moved to cpu" in text for _lvl, text in rec.logs)


def test_publish_errors_never_reach_the_caller(stoppers, tmp_path):
    player = Player(PlayConfig(enabled=True, engine="none", cache_dir=str(tmp_path)), lambda *_: 1 / 0,
                    lambda *_: 1 / 0, backend=NullBackend(),
                    cues={n: (np.ones(10, dtype=np.float32), RATE) for n in CUES})
    player.start()
    stoppers.append(player)
    assert player.speak("x") and player.sound("count")
    assert player.status()["tts"] is False


def test_stopped_player_refuses_quietly():
    rec = Recorder()
    player = Player(PlayConfig(enabled=True), rec.publish, rec.log)
    assert player.sound("tick") is False
    line = player.speak("hello")
    assert rec.data("play.spoken") == [{"id": line, "interrupted": False, "error": "audio not running"}]


def test_live_update_switches_output_mic_and_voice(make):
    store = {}
    player, rec, _ = make(tts=tts(), mic=mic_factory(store), voices={"a": {}, "b": {}}, default_voice="a")
    cfg = PlayConfig.from_dict({**player.cfg.as_dict(), "output": "headphones", "mic_enabled": True,
                                "default_voice": "b"})
    assert not player.cfg.needs_restart(cfg)
    assert player.cfg.needs_restart(PlayConfig.from_dict({**player.cfg.as_dict(), "whisper_model": "medium"}))
    player.update(cfg)
    assert player.output_mode == "headphones" and player.voice == "b"
    assert wait(lambda: player.mic_running, 2)


def test_bank_on_start_prepares_numbers_and_common_lines(make):
    player, rec, _ = make(tts=tts(seconds=0.01), bank_on_start=True, takes=1)
    assert rec.wait_for(lambda t, d: t == "play.prepared" and d["pending"] == 0, timeout=5)
    texts = {e["text"] for e in player.bank()["lines"]}
    assert set(NUMBER_WORDS) <= texts and "Check-in. Press two." in texts


# ---------------------------------------------------------------- hub and API
from test_hub import enable_api, hello, hub, request   # noqa: E402,F401  (fixture reuse)


class FakePlayer:
    def __init__(self, cfg, publish, log):
        self.cfg, self.publish, self.log = cfg, publish, log
        self.spoken, self.sounds, self.calls, self.stopped = [], [], [], threading.Event()

    def start(self):
        pass

    def stop(self, wait=3.0):
        self.stopped.set()

    def speak(self, text, tone, voice=None):
        self.spoken.append((text, tone, voice))
        return len(self.spoken)

    def sound(self, name):
        self.sounds.append(name)
        return True

    def mic(self, action):
        return {"enabled": action == "enable", "running": False, "muted": False}

    def prepare(self, lines, voice=None, takes=None):
        self.calls.append(("prepare", lines, voice, takes))
        return {"queued": len(lines), "ready": 0, "voice": voice or "default"}

    def bank(self, voice=None):
        return {"lines": [{"text": "Good.", "tone": "praise", "voice": "default", "takes": 2}], "pending": 0}

    def clear_bank(self, voice=None):
        return 3

    def reject(self, speech_id=None):
        return {"rejected": speech_id}

    def stop_audio(self):
        self.calls.append(("stop_audio",))
        return True

    def set_voice(self, name):
        if name != "warm":
            raise ValueError("unknown voice")
        return {"voices": ["default", "warm"], "current": name}

    def voices(self):
        return {"voices": ["default", "warm"], "current": "default"}

    def metronome(self, action, **options):
        self.calls.append(("metronome", action, options))
        return {"running": action == "start"}

    def countdown(self, action, **options):
        self.calls.append(("countdown", action, options))
        return {"running": action == "start"}

    def set_output(self, mode):
        if mode not in ("speaker", "headphones"):
            raise ValueError("output must be speaker or headphones")
        return {"output": mode}

    def status(self):
        return {"tts": True}

    def update(self, cfg):
        self.calls.append(("update", cfg))
        self.cfg = cfg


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
    hub.settings.play = {"enabled": True, "voice": "bm_george", "output": "headphones", "mic_enabled": True,
                         "tones": {"scold": {"exaggeration": 1.2}}}
    hub.save()
    assert hub.audio is first and first.calls[-1][0] == "update"   # live changes: no model reload
    assert first.cfg.output == "headphones" and first.cfg.tones["scold"]["exaggeration"] == 1.2
    hub.settings.play = {"enabled": True, "voice": "bm_george", "whisper_model": "medium"}
    hub.save()
    assert hub.audio is not first and first.stopped.wait(1)          # a new model: restart
    first = hub.audio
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
    url = enable_api(hub)

    async def scenario():
        ws, _ = await hello(url)
        reply = await request(ws, type="play.prepare", lines=[{"text": "x"}])
        assert not reply["ok"] and "Audio is off" in reply["error"]
        hub.settings.play = {"enabled": True}
        hub.save()
        reply = await request(ws, type="play.speak", text="Good. That's the one.", tone="praise")
        assert reply["ok"] and reply["queued"] and reply["speech"] == 1
        reply = await request(ws, type="play.speak", text="Hi.", voice="warm")
        assert reply["ok"]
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
        reply = await request(ws, type="play.prepare", lines=[{"text": "Good.", "tone": "praise"}], takes=3)
        assert reply["ok"] and reply["queued"] == 1
        reply = await request(ws, type="play.prepare", lines="Good.")
        assert not reply["ok"]
        reply = await request(ws, type="play.bank")
        assert reply["ok"] and reply["lines"][0]["takes"] == 2
        reply = await request(ws, type="play.bank", action="clear")
        assert reply["ok"] and reply["removed"] == 3
        reply = await request(ws, type="play.bank", action="reject", speech=4)
        assert reply["ok"] and reply["rejected"] == 4
        reply = await request(ws, type="play.stop")
        assert reply["ok"] and reply["stopped"]
        reply = await request(ws, type="play.voice")
        assert reply["ok"] and reply["current"] == "default"
        reply = await request(ws, type="play.voice", name="warm")
        assert reply["ok"] and reply["current"] == "warm"
        reply = await request(ws, type="play.voice", name="x")
        assert not reply["ok"]
        reply = await request(ws, type="play.metronome", bpm=90, beats=8)
        assert reply["ok"] and reply["running"]
        reply = await request(ws, type="play.countdown", start=3)
        assert reply["ok"]
        reply = await request(ws, type="play.output", mode="headphones")
        assert reply["ok"] and reply["output"] == "headphones"
        reply = await request(ws, type="play.output", mode="x")
        assert not reply["ok"]
        reply = await request(ws, type="play.status")
        assert reply["ok"] and reply["tts"]
        await ws.close()
    asyncio.run(scenario())
    assert hub.audio.spoken == [("Good. That's the one.", "praise", None), ("Hi.", "neutral", "warm")]
    assert hub.audio.sounds == ["checkin"]
    assert ("metronome", "start", {"bpm": 90, "beats": 8}) in hub.audio.calls
    assert ("countdown", "start", {"start": 3}) in hub.audio.calls


def test_stop_all_never_waits_on_audio(hub, monkeypatch):
    class Stuck(FakePlayer):
        def speak(self, text, tone, voice=None):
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


def test_release_all_external_silences_audio(hub, monkeypatch):
    monkeypatch.setattr("pishock_bridge.play.player.Player", FakePlayer)
    hub.settings.play = {"enabled": True}
    hub.save()
    hub.release_all_external()
    assert ("stop_audio",) in hub.audio.calls


def test_level_stream_is_quiet_unless_asked():
    from pishock_bridge.hub.server import QUIET_TOPICS, ExternalServer
    assert "hear.level" in QUIET_TOPICS
    assert not ExternalServer._wants(["*"], "hear.level")
    assert ExternalServer._wants(["hear.*"], "hear.level") and ExternalServer._wants(["*"], "hear.text")


# ---------------------------------------------------------------- the real worker, stub engines
STUB_KOKORO = '''
import numpy as np
class KPipeline:
    def __init__(self, lang_code, **kw):
        assert lang_code in "ab", lang_code
    def __call__(self, text, voice, speed):
        yield text, "", np.full(int(2400 / speed), 0.1, dtype="float32")
'''

STUB_TORCH = '''
import os
class _Cuda:
    @staticmethod
    def is_available(): return True
    @staticmethod
    def mem_get_info(): return (float(os.environ.get("STUB_FREE_GB", "10")) * 1e9, 24e9)
    @staticmethod
    def max_memory_allocated(): return 3.2e9
    @staticmethod
    def empty_cache(): pass
    @staticmethod
    def get_device_name(i): return "Stub GPU"
cuda = _Cuda()
'''

STUB_PERTH = '''
class DummyWatermarker:
    pass
PerthImplicitWatermarker = None      # what perth does when pkg_resources is missing
'''

STUB_CHATTERBOX = '''
import json, os
import numpy as np
import perth
LOG = os.environ["STUB_LOG"]
class ChatterboxTTS:
    sr = 24000
    def __init__(self, device):
        self.device = device
        self.conds = "builtin"
        self.watermarker = perth.PerthImplicitWatermarker()   # the real one does this
    @classmethod
    def from_pretrained(cls, device):
        with open(LOG, "a") as f:
            f.write(json.dumps({"load": device}) + "\\n")
        return cls(device)
    def generate(self, text, audio_prompt_path=None, exaggeration=0.5, cfg_weight=0.5):
        if self.device == "cuda" and text == "too big":
            raise RuntimeError("CUDA out of memory. Tried to allocate 2.00 GiB")
        if audio_prompt_path:
            self.conds = audio_prompt_path
        with open(LOG, "a") as f:
            f.write(json.dumps({"text": text, "prompt": audio_prompt_path, "conds": self.conds,
                                "exaggeration": exaggeration, "device": self.device}) + "\\n")
        return np.full(int(24000 * 0.1), 0.1, dtype="float32")
'''


@pytest.fixture
def stubs(tmp_path, monkeypatch):
    (tmp_path / "kokoro").mkdir()
    (tmp_path / "kokoro" / "__init__.py").write_text(STUB_KOKORO)
    (tmp_path / "torch").mkdir()
    (tmp_path / "torch" / "__init__.py").write_text(STUB_TORCH)
    (tmp_path / "chatterbox").mkdir()
    (tmp_path / "chatterbox" / "__init__.py").write_text("")
    (tmp_path / "chatterbox" / "tts.py").write_text(STUB_CHATTERBOX)
    (tmp_path / "perth.py").write_text(STUB_PERTH)
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    monkeypatch.setenv("STUB_LOG", str(tmp_path / "log.jsonl"))
    return tmp_path


def stub_log(path):
    try:
        return [json.loads(line) for line in (path / "log.jsonl").read_text().splitlines()]
    except OSError:
        return []


def test_real_worker_with_stub_kokoro(stubs, stoppers):
    backend, rec = NullBackend(), Recorder()
    cfg = PlayConfig.from_dict({"enabled": True, "python": sys.executable, "cache_dir": str(stubs / "cache"),
                                "bank_on_start": False})
    player = Player(cfg, rec.publish, rec.log, backend=backend)
    player.start()
    stoppers.append(player)
    ids = [player.speak("There's the pull.", "scold"), player.speak("Good.", "praise")]
    assert spoken(rec, ids[-1]) and rec.wait_for(lambda t, d: t == "play.spoken" and d["id"] == ids[0])
    assert all("error" not in d for d in rec.data("play.spoken")), rec.data("play.spoken")
    assert sorted(n for n, _ in backend.played) == sorted([int(2400 / 1.15), int(2400 / 0.9)])
    assert player.status()["detail"].startswith("kokoro ready")


def test_real_worker_with_stub_chatterbox_voices_and_gpu_fallback(stubs, stoppers):
    backend, rec = NullBackend(), Recorder()
    cfg = PlayConfig.from_dict({"enabled": True, "engine": "chatterbox", "python": sys.executable,
                                "cache_dir": str(stubs / "cache"), "bank_on_start": False,
                                "voices": {"blend": {"reference_wav": "blend.wav"}, "plain": {}}})
    player = Player(cfg, rec.publish, rec.log, backend=backend)
    player.start()
    stoppers.append(player)
    assert rec.wait_for(lambda t, d: t == "play.state" and not d.get("loading"), timeout=20)
    assert player.status()["device"] == "cuda" and player.status()["vram_gb"] == 3.2
    a = player.speak("Good.", "praise")
    b = player.speak("Good. Again.", "praise")
    c = player.speak("Plain.", "scold", voice="plain")
    d = player.speak("too big", "scold")
    for speech_id in (a, b, c, d):
        assert spoken(rec, speech_id)
    assert all("error" not in x for x in rec.data("play.spoken")), rec.data("play.spoken")
    lines = [x for x in stub_log(stubs) if "text" in x]
    assert [(x["text"], x["prompt"], x["conds"]) for x in lines[:4]] == [
        ("Ready.", "blend.wav", "blend.wav"),       # warm-up conditions the model on the starting voice
        ("Good.", None, "blend.wav"),               # same voice: not re-conditioned
        ("Good. Again.", None, "blend.wav"),
        ("Plain.", None, "builtin")]                # voice without a clip: the built-in voice
    assert lines[1]["exaggeration"] == 0.4 and lines[3]["exaggeration"] == 0.9
    loads = [x["load"] for x in stub_log(stubs) if "load" in x]
    assert loads == ["cuda", "cpu"] and lines[-1]["device"] == "cpu"     # out of memory: moved to the CPU
    assert player.status()["device"] == "cpu"


def test_worker_uses_the_cpu_when_graphics_memory_is_short(stubs, monkeypatch):
    import subprocess
    from pishock_bridge.play.player import worker_path
    monkeypatch.setenv("STUB_FREE_GB", "2.5")
    result = subprocess.run([sys.executable, str(worker_path()), "tts", "--engine", "chatterbox", "--min-free-gb",
                             "4", "--outdir", str(stubs / "o")], input="", capture_output=True, text=True,
                            timeout=60)
    first = json.loads(result.stdout.splitlines()[0])
    assert first["ready"] and first["device"] == "cpu" and "2.5 GB" in first["note"]
    result = subprocess.run([sys.executable, str(worker_path()), "check"], capture_output=True, text=True,
                            timeout=60)
    info = json.loads(result.stdout)
    assert info["chatterbox"] == "ok" and info["gpu"] == "Stub GPU" and info["vram_free_gb"] == 2.5


def test_worker_reports_a_missing_engine(tmp_path):
    import subprocess
    from pishock_bridge.play.player import worker_path
    result = subprocess.run([sys.executable, "-I", str(worker_path()), "tts", "--engine", "chatterbox",
                             "--outdir", str(tmp_path)], input="", capture_output=True, text=True, timeout=60)
    first = json.loads(result.stdout.splitlines()[0])
    assert first["ready"] is False
    assert "chatterbox" in first["error"].lower() or "No module" in first["error"]


def test_worker_download_survives_the_missing_watermarker(stubs):
    import subprocess
    from pishock_bridge.play.player import worker_path
    result = subprocess.run([sys.executable, str(worker_path()), "download", "--engine", "chatterbox"],
                            capture_output=True, text=True, timeout=60)
    assert json.loads(result.stdout.splitlines()[-1]) == {"ok": True, "chatterbox": "ok"}, result.stderr
    assert "no-op watermarker" in result.stderr


def test_frozen_build_runs_the_worker_from_a_stable_copy(tmp_path, monkeypatch):
    from pishock_bridge.play import player as player_module
    bundle = tmp_path / "_MEI123" / "pishock_bridge" / "play"
    bundle.mkdir(parents=True)
    (bundle / "worker.py").write_text("# v1")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "_MEI123"), raising=False)
    monkeypatch.setattr(player_module, "voice_home", lambda: tmp_path / "voice")
    path = player_module.worker_path()
    assert path == tmp_path / "voice" / "runtime" / "worker.py" and path.read_text() == "# v1"
    (bundle / "worker.py").write_text("# v2")                  # a newer .exe brings a newer worker
    assert player_module.worker_path().read_text() == "# v2"
    assert "_MEI" not in str(player_module.worker_path())


# ---------------------------------------------------------------- stop, best take, reject
def speech_like(seconds, rate=RATE, lead=0.05, tail=0.05, gap_at=None, gap=0.0):
    """Noise bursts shaped like speech, with silence around (and optionally a pause inside)."""
    rng = np.random.default_rng(1)
    voiced = rng.normal(0, 0.2, int(seconds * rate)).astype(np.float32)
    if gap_at is not None:
        i = int(gap_at * rate)
        voiced = np.concatenate([voiced[:i], np.zeros(int(gap * rate), np.float32), voiced[i:]])
    return np.concatenate([np.zeros(int(lead * rate), np.float32), voiced, np.zeros(int(tail * rate), np.float32)])


def test_take_score_prefers_a_clean_reading():
    from pishock_bridge.play.cache import take_score
    text = "There's the pull. That's the one."          # 33 characters: about 2.4 s
    good = take_score(speech_like(2.4), RATE, text)
    rushed = take_score(speech_like(1.0), RATE, text)
    dragged = take_score(speech_like(5.5), RATE, text)
    silent_tail = take_score(speech_like(2.4, tail=2.0), RATE, text)
    long_pause = take_score(speech_like(2.4, gap_at=1.0, gap=1.5), RATE, text)
    assert good < 0.2
    assert min(rushed, dragged, silent_tail, long_pause) > good + 0.5
    assert take_score(np.zeros(1000, np.float32), RATE, text) == 9.0


def test_the_best_take_is_played_and_a_bad_one_can_be_rejected(make):
    lengths = iter([5.5, 2.4, 2.4, 2.4])                 # first take drawn out, the others clean
    requests = []

    def respond(proc, line):
        request = json.loads(line)
        if request.get("op") == "quit":
            return
        requests.append(request)
        path = os.path.join(proc.arg("--outdir"), f"{request['id']}.wav")
        sf.write(path, speech_like(next(lengths)), RATE)
        proc.send({"id": request["id"], "path": path})
    backend = NullBackend()
    player, rec, _ = make(tts=lambda: FakeProc(respond=respond), backend=backend, takes=2)
    text = "There's the pull. That's the one."
    player.prepare([(text, "scold")])
    assert rec.wait_for(lambda t, d: t == "play.prepared", timeout=4)
    line = player.speak(text, "scold")
    assert spoken(rec, line)
    assert backend.played[-1][0] == len(speech_like(2.4))         # the clean take, not the first
    assert player.bank()["lines"][0]["best_score"] < 0.2
    rec.all.clear()
    result = player.reject()
    assert result["rejected"] and result["takes_left"] == 1 and result["text"] == text
    assert rec.wait_for(lambda t, d: t == "play.prepared" and d["takes"] == 2, timeout=4)   # re-recorded
    assert len(requests) == 3
    assert player.reject(999)["rejected"] is False


def test_play_stop_cuts_the_line_and_drops_the_queue_but_speech_goes_on_after(make):
    backend = NullBackend()
    player, rec, _ = make(tts=tts(seconds=lambda r: 2.0 if r["text"].startswith("long") else 0.05),
                          backend=backend)
    first = player.speak("long one", "scold")
    queued = [player.speak(f"next {n}", "scold") for n in range(3)]
    player.metronome("start", bpm=120, seconds=30)
    assert rec.wait_for(lambda t, d: t == "play.speaking" and d["id"] == first)
    started = time.monotonic()
    assert player.stop_audio()
    assert rec.wait_for(lambda t, d: t == "play.stopped")
    assert spoken(rec, first) and time.monotonic() - started < 0.5
    for speech_id in queued:
        assert spoken(rec, speech_id)
    results = {d["id"]: d for d in rec.data("play.spoken")}
    assert results[first]["interrupted"]
    assert all(results[i].get("error") == "stopped" for i in queued)
    assert wait(lambda: not player.metronome("state")["running"], 1)
    after = player.speak("Are you with me?", "neutral")             # the bridge still speaks after a stop
    assert spoken(rec, after) and "error" not in rec.data("play.spoken")[-1]


def test_microphone_unmutes_when_the_timer_fires_a_clock_tick_early(tmp_path):
    """Windows may run a timer ~15.6 ms early. The player then saw the quiet time not yet over,
    did nothing, and the microphone stayed muted (seen as a failing build on Windows)."""
    from pishock_bridge.play import player as player_module

    class Loop:
        def __init__(self):
            self.now = 100.0
            self.timers = []

        def time(self):
            return self.now

        def call_later(self, delay, callback, *args):
            self.timers.append((self.now + delay, callback, args))

        def call_at(self, when, callback, *args):
            self.timers.append((when, callback, args))

        def run_timers(self, early=0.0):
            """Run every timer that is due, each `early` seconds before its time."""
            while self.timers:
                self.timers.sort(key=lambda t: t[0])
                when, callback, args = self.timers.pop(0)
                self.now = max(self.now, when - early)
                callback(*args)

    cfg = PlayConfig.from_dict({"enabled": True, "cache_dir": str(tmp_path / "cache"), "unmute_delay_s": 0.1})
    player = Player(cfg, lambda *a: None, lambda *a: None, backend=NullBackend(), cues={})
    player.loop = Loop()
    player._active, player._quiet_at, player._mic_proc = 0, 0.0, None   # as the player's loop starts them
    player._begin()
    assert player.muted
    player._finish(0.1)
    early = player_module.UNMUTE_TOLERANCE_S + 0.02                 # more than the tolerance
    when, callback, args = player.loop.timers.pop(0)
    player.loop.now = when - early                                  # the timer fires early ...
    callback(*args)
    assert player.muted                                             # ... too early to unmute yet,
    player.loop.run_timers()                                        # but it checks again
    assert not player.muted and player.loop.now >= player._quiet_at - player_module.UNMUTE_TOLERANCE_S


# ---------------------------------------------------------------- loading, speaker choice (Dec 17)
class SlowStart(FakeProc):
    """A speech worker that takes `delay` seconds to load its model before saying it is ready."""
    delay = 5.5

    async def readline(self):
        if self.delay:
            delay, self.delay = self.delay, 0
            await asyncio.sleep(delay)
        return await super().readline()


def test_a_line_asked_for_while_the_model_loads_is_spoken_once_it_is_ready(make):
    """It used to be dropped after 5 s ("not started"), silently: seen with Chatterbox's first start."""
    player, rec, _ = make(tts=lambda: SlowStart(respond=tts_worker()), mic=None, wait_ready=False)
    assert wait(lambda: player.status()["loading"], 2.0) and "loading the" in player.status()["detail"]
    line = player.speak("Good.", "praise")
    assert rec.wait_for(lambda t, d: t == "play.spoken" and d["id"] == line, timeout=15)
    assert "error" not in rec.data("play.spoken")[-1]
    assert player.status()["tts"] and not player.status()["loading"]


def test_a_line_that_cannot_be_spoken_says_why_in_the_log(make):
    player, rec, _ = make(tts=lambda: FakeProc(ready=False), mic=None)
    line = player.speak("Good.", "praise")
    assert rec.wait_for(lambda t, d: t == "play.spoken" and d["id"] == line)
    assert "fake failure" in rec.data("play.spoken")[-1]["error"]
    assert any(level == "warn" and f"line {line} not spoken" in text for level, text in rec.logs)


def test_make_backend_falls_back_and_says_what_failed():
    from pishock_bridge.play.audio import make_backend

    class Mixer:
        works = {""}

        def __init__(self, device):
            if device not in self.works:
                raise RuntimeError(f"cannot open {device or 'default'}")
            self.device = device

    problems = []
    backend = make_backend("Headset, MME", problems, mixer=Mixer)
    assert isinstance(backend, Mixer) and backend.device == ""          # the default device instead
    assert problems == ["the chosen device 'Headset, MME': RuntimeError: cannot open Headset, MME"]
    Mixer.works = set()

    class Simple:
        pass
    problems = []
    assert isinstance(make_backend("", problems, mixer=Mixer, winsound=Simple), Simple)
    assert problems == ["the default device: RuntimeError: cannot open default"]

    def broken():
        raise OSError("no winsound")
    problems = []
    assert isinstance(make_backend("", problems, mixer=Mixer, winsound=broken), NullBackend)
    assert len(problems) == 2 and "nowhere" in NullBackend().describe()


def test_switching_the_speaker_needs_no_model_reload(make, monkeypatch):
    from pishock_bridge.play import player as player_module

    class Named(NullBackend):
        def __init__(self, device):
            super().__init__()
            self.device = device

        def describe(self):
            return f"device {self.device}"
    opened = []

    def fake_make_backend(speaker="", problems=None):
        opened.append(speaker)
        return Named(speaker)
    monkeypatch.setattr(player_module, "make_backend", fake_make_backend)
    player, rec, procs = make(tts=tts(), mic=None)
    worker = procs["tts"]
    player.update(PlayConfig.from_dict({**player.cfg.as_dict(), "speaker": "Headset, MME"}))
    assert wait(lambda: player.status()["speaker"] == "device Headset, MME", 2.0)
    assert opened == ["Headset, MME"] and procs["tts"] is worker              # same speech worker
    assert any("sound plays on device Headset, MME" in text for _level, text in rec.logs)
    assert not PlayConfig().needs_restart(PlayConfig.from_dict({"speaker": "Headset, MME"}))


def test_output_devices_lists_each_device_once(monkeypatch):
    import types
    from pishock_bridge.play.audio import output_devices
    devices = [
        {"name": "Microsoft Sound Mapper - Output", "hostapi": 0, "max_output_channels": 2},
        {"name": "Speakers (Realtek(R) Audio)", "hostapi": 0, "max_output_channels": 2},
        {"name": "Headset Earphone (Index)", "hostapi": 0, "max_output_channels": 2},
        {"name": "Microphone (Index)", "hostapi": 0, "max_output_channels": 0},
        {"name": "Speakers (Realtek(R) Audio)", "hostapi": 1, "max_output_channels": 2},
    ]

    def query_devices(index=None, kind=None):
        return devices[1] if kind == "output" else devices
    fake = types.SimpleNamespace(query_devices=query_devices,
                                 query_hostapis=lambda i: {"name": ["MME", "Windows WASAPI"][i]})
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    assert output_devices() == [("Speakers (Realtek(R) Audio), MME", "Speakers (Realtek(R) Audio)"),
                                ("Headset Earphone (Index), MME", "Headset Earphone (Index)")]


def test_switching_the_microphone_restarts_only_the_microphone(make):
    def mic():
        return FakeProc(ready={"ready": True, "input": "Headset Microphone (Index)"})
    player, rec, procs = make(tts=tts(), mic=mic, mic_enabled=True)
    assert wait(lambda: player.mic_running, 2)
    speech, first = procs["tts"], procs["mic"]
    assert first.arg("--device") == ""                                  # the Windows default microphone
    new = PlayConfig.from_dict({**player.cfg.as_dict(), "mic_device": "Headset Microphone (Index), MME"})
    assert not player.cfg.needs_restart(new)                            # no voice model reload
    player.update(new)
    assert wait(lambda: procs["mic"] is not first and player.mic_running, 2)
    assert procs["mic"].arg("--device") == "Headset Microphone (Index), MME" and procs["tts"] is speech
    assert any("listening with Headset Microphone (Index)" in text for _level, text in rec.logs)


def test_input_devices_lists_each_microphone_once(monkeypatch):
    import types
    from pishock_bridge.play.audio import input_devices
    devices = [
        {"name": "Microsoft Sound Mapper - Input", "hostapi": 0, "max_input_channels": 2},
        {"name": "Microphone (Realtek(R) Audio)", "hostapi": 0, "max_input_channels": 2},
        {"name": "Headset Microphone (Index)", "hostapi": 0, "max_input_channels": 1},
        {"name": "Speakers (Realtek(R) Audio)", "hostapi": 0, "max_input_channels": 0},
        {"name": "Headset Microphone (Index)", "hostapi": 1, "max_input_channels": 1},
    ]

    def query_devices(index=None, kind=None):
        return devices[1] if kind == "input" else devices
    fake = types.SimpleNamespace(query_devices=query_devices,
                                 query_hostapis=lambda i: {"name": ["MME", "Windows WASAPI"][i]})
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    assert input_devices() == [("Microphone (Realtek(R) Audio), MME", "Microphone (Realtek(R) Audio)"),
                               ("Headset Microphone (Index), MME", "Headset Microphone (Index)")]


def test_a_speech_recognition_model_that_was_never_downloaded_is_fetched_once(make):
    # Found on a real PC: Accuracy was not "small" (the one the install fetches) and offline mode forbade the download.
    answers = iter([{"ready": False, "error": "LocalEntryNotFoundError: Cannot find an appropriate cached snapshot "
                                              "folder ... outgoing traffic has been disabled."},
                    {"ok": True, "whisper": "ok"},
                    {"ready": True, "input": "Headset Microphone"}])

    def worker():
        return FakeProc(ready=next(answers))
    player, rec, procs = make(tts=tts(), mic=worker, mic_enabled=True, whisper_model="medium", offline=True)
    assert wait(lambda: player.mic_running, 3)
    assert procs["download"].arg("--whisper") == "medium"
    texts = [text for _level, text in rec.logs]
    assert any("downloading the speech-recognition model 'medium'" in t for t in texts)
    assert any("microphone on" in t for t in texts) and not any("microphone unavailable" in t for t in texts)


def test_a_failed_model_download_is_reported_and_not_retried_forever(make):
    answers = iter([{"ready": False, "error": "LocalEntryNotFoundError: cached snapshot"},
                    {"ok": False, "error": "ConnectionError: no internet"}])

    def worker():
        return FakeProc(ready=next(answers, {"ready": False, "error": "should not be asked again"}))
    player, rec, procs = make(tts=tts(), mic=worker, mic_enabled=True, offline=True)
    assert wait(lambda: any("microphone unavailable" in text for _l, text in rec.logs), 3)
    texts = [text for _level, text in rec.logs]
    assert any("could not be downloaded (ConnectionError: no internet)" in t for t in texts)
    assert not any("should not be asked again" in t for t in texts)


def test_devices_switched_on_later_are_found(tmp_path, monkeypatch):
    # Found on a real PC: a Bluetooth headset switched on after the bridge started stayed "(not connected)".
    from pishock_bridge.play import audio
    script = tmp_path / "devices.py"
    script.write_text(
        "import json, sys\n"
        "assert sys.argv[1] == 'devices'\n"
        "print(json.dumps({'ok': True, 'hostapis': ['MME', 'WASAPI'], 'default_input': 0, 'default_output': 0,"
        " 'devices': [{'name': 'Headset Microphone (Maxwell)', 'hostapi': 0, 'max_input_channels': 1,"
        " 'max_output_channels': 0}, {'name': 'Headphones (Maxwell)', 'hostapi': 0, 'max_input_channels': 0,"
        " 'max_output_channels': 2}, {'name': 'Headphones (Maxwell)', 'hostapi': 1, 'max_input_channels': 0,"
        " 'max_output_channels': 2}]}))\n")
    assert audio.fresh_devices("input", sys.executable, str(script)) == [
        ("Headset Microphone (Maxwell), MME", "Headset Microphone (Maxwell)")]
    assert audio.fresh_devices("output", sys.executable, str(script)) == [
        ("Headphones (Maxwell), MME", "Headphones (Maxwell)")]
    assert audio.fresh_devices("output", sys.executable, str(tmp_path / "missing.py")) is None
    # Playback: the chosen device isn't in the old list; the list is read again and it opens
    reread = []
    monkeypatch.setattr(audio, "reread_devices", lambda: reread.append(1) or True)
    opened = []

    def mixer(device):
        if device and not reread:
            raise ValueError(f"No output device matching {device!r}")
        opened.append(device)
        return ("backend", device)
    problems = []
    assert audio.make_backend("Headphones (Maxwell), MME", problems, mixer=mixer) == \
        ("backend", "Headphones (Maxwell), MME")
    assert problems == [] and reread == [1]


def test_graphics_memory_readout():
    from pishock_bridge.gpu import VramMonitor
    m = VramMonitor(reader=lambda: None)
    assert m.text() == ""
    m.value = (11469, 12288)
    assert m.text() == "Graphics memory 11.2 / 12.0 GB (93%)  - nearly full: expect stalls"
    m.value = (4096, 12288)
    assert m.text() == "Graphics memory 4.0 / 12.0 GB (33%)"
    readings = iter([(1, 2), (3, 4)])
    m = VramMonitor(every_s=0.01, reader=lambda: next(readings, (3, 4)))
    m.start()
    import time
    deadline = time.time() + 2
    while m.value != (3, 4) and time.time() < deadline:
        time.sleep(0.01)
    m.stop()
    assert m.value == (3, 4)


@pytest.mark.parametrize("engine, seconds, made", [("chatterbox", [5.5, 2.4], 2), ("chatterbox", [5.5] * 9, 3),
                                                   ("chatterbox", [2.4], 1), ("kokoro", [5.5], 1)])
def test_a_prepared_chatterbox_line_that_came_out_wrong_is_made_again(make, engine, seconds, made):
    lengths, requests = iter(seconds), []

    def respond(proc, line):
        request = json.loads(line)
        if request.get("op") == "quit":
            return
        requests.append(request)
        path = os.path.join(proc.arg("--outdir"), f"{request['id']}.wav")
        sf.write(path, speech_like(next(lengths)), RATE)
        proc.send({"id": request["id"], "path": path})
    player, rec, _ = make(tts=lambda: FakeProc(respond=respond), engine=engine)
    player.prepare([("There's the pull. That's the one.", "tease")], takes=1)
    assert rec.wait_for(lambda t, d: t == "play.prepared", timeout=5)
    time.sleep(0.2)
    assert len(requests) == made
