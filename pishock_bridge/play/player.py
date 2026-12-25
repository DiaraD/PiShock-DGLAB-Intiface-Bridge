"""The play/hear subsystem at run time.

One thread with its own asyncio loop, so nothing here can ever hold up the
device path:

* ``speak`` lines play in order. A line already in the voice cache plays at
  once; a new one is made by the speech worker (a subprocess in the speech
  environment) and added to the cache.
* ``prepare`` makes lines ahead of time, in the background (several takes
  each). Live lines always go first.
* ``sound`` plays a cue at once; a cue cuts off a line that is playing (the
  check-in must be heard), and the next line waits until the cue is over.
* ``metronome`` and ``countdown`` keep their own time here, so beats are even.
* The microphone worker (optional) transcribes what is said (``hear.text``),
  reports the three game words (``hear.close`` …) and the loudness
  (``hear.level``). With ``output: speaker`` it is muted while anything plays
  and for ``unmute_delay_s`` after; with headphones it is never muted.
* Every failure degrades to silence, is logged, and is reported as an event;
  callers never get an exception from playback.
"""
from __future__ import annotations

import asyncio
import collections
import itertools
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable

import numpy as np

from .audio import NullBackend, make_backend, shape
from .cache import VoiceCache, clean_text, line_key, take_score, voice_signature
from .config import CUES, ENGINE_PARAMS, OUTPUTS, WORDS, PlayConfig
from .cues import load_cues
from .paths import voice_home

READY_TIMEOUT_S = 600.0     # first model load can be slow (and may download)
# How close to the quiet time counts as "over": one tick of the clock the event loop uses (15.6 ms on Windows).
UNMUTE_TOLERANCE_S = max(0.002, time.get_clock_info("monotonic").resolution)
GOOD_TAKE = 0.45            # a Chatterbox take scored worse than this is recorded again (see cache.take_score)
MOST_TAKES = 3
SYNTH_TIMEOUT_S = 120.0     # Chatterbox on a CPU is slow
TICK_UNMUTE_S = 0.12
NUMBER_WORDS = ("One.", "Two.", "Three.", "Four.", "Five.", "Six.", "Seven.", "Eight.", "Nine.", "Ten.")
ZERO_WORD = "Zero."
START_BANK = ([(word, "command") for word in NUMBER_WORDS + (ZERO_WORD,)]
              + [("Check-in. Press two.", "neutral"), ("Good.", "praise"), ("Good. That's the one.", "praise"),
                 ("Again.", "command"), ("Hold.", "command"), ("Hold. Don't let go.", "command"),
                 ("Release.", "command"), ("That's a miss.", "scold"), ("Almost.", "tease")])


def worker_path() -> Path:
    """worker.py at a stable path the speech environment's Python can run.

    From source it is next to this file. The .exe unpacks into a temporary _MEI… folder that
    disappears when it exits, so there the worker is copied to the voice folder first (and
    refreshed whenever the .exe brings a different one)."""
    if not getattr(sys, "frozen", False):
        return Path(__file__).with_name("worker.py")
    bundled = Path(getattr(sys, "_MEIPASS", "")) / "pishock_bridge" / "play" / "worker.py"
    stable = voice_home() / "runtime" / "worker.py"
    try:
        data = bundled.read_bytes()
        if not stable.exists() or stable.read_bytes() != data:
            stable.parent.mkdir(parents=True, exist_ok=True)
            temp = stable.with_suffix(".tmp")
            temp.write_bytes(data)
            os.replace(temp, stable)
        return stable
    except OSError:
        return bundled


def trim_start(samples, rate, keep_s: float = 0.01):
    """A counted number without the silence before it, so it is heard on its second, not a little after."""
    loud = np.abs(samples)
    if loud.ndim > 1:
        loud = loud.max(axis=1)
    peak = float(loud.max()) if len(loud) else 0.0
    if peak <= 0:
        return samples, rate
    first = int(np.argmax(loud >= 0.05 * peak))
    return samples[max(0, first - int(keep_s * rate)):], rate


async def _spawn(argv: list[str], env: dict | None = None):
    flags = 0x08000000 if sys.platform == "win32" else 0        # CREATE_NO_WINDOW
    return await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.PIPE,
                                                stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.DEVNULL, env=env,
                                                creationflags=flags)


async def _first_message(stream) -> dict:
    """The worker's first JSON object line, skipping anything else a library printed; {} at the end."""
    while True:
        line = await stream.readline()
        if not line:
            return {}
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if isinstance(message, dict):
            return message


def worker_env(cfg: PlayConfig) -> dict:
    env = dict(os.environ)
    if cfg.hf_home:
        env["HF_HOME"] = cfg.hf_home
    if cfg.offline:
        env["HF_HUB_OFFLINE"] = "1"
        env["TRANSFORMERS_OFFLINE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"
    env.pop("PYTHONPATH", None) if getattr(sys, "frozen", False) else None
    return env


def _model_not_downloaded(error: str) -> bool:
    """faster-whisper/huggingface_hub's answer when a model isn't on this PC and downloads are off."""
    return any(s in error for s in ("LocalEntryNotFoundError", "cached snapshot", "outgoing traffic has been disabled"))


class Player:
    def __init__(self, cfg: PlayConfig, publish: Callable[[str, dict], None], log: Callable[[str, str], None],
                 *, backend=None, spawn=None, cues=None, load_wav=None, cache=None):
        self.cfg = cfg
        self.publish = publish
        self.log = log
        self.backend = backend
        self.spawn = spawn or _spawn
        self.cues = cues
        self.load_wav = load_wav or self._read_wav
        self.cache = cache
        self._ids = itertools.count(1)
        self.loop: asyncio.AbstractEventLoop | None = None
        self.thread: threading.Thread | None = None
        self.tts_ready = False
        self.tts_loading = False
        self.tts_detail = "not started"
        self.tts_device = ""
        self.vram_gb = None
        self.voice = cfg.first_voice()
        self.output_mode = cfg.output
        self.mic_running = False
        self.mic_wanted = bool(cfg.mic_enabled)
        self.muted = False
        self.metronome_running = False
        self._prep: collections.deque = collections.deque()
        self._played: collections.OrderedDict = collections.OrderedDict()   # speech id -> (key, file, line)
        self._epoch = 0                                                       # bumped by stop_audio
        self._started = threading.Event()
        self._closing = False

    # ------------------------------------------------------------ thread-safe API
    def start(self) -> None:
        if self.thread and self.thread.is_alive():
            return
        self.thread = threading.Thread(target=self._thread_main, daemon=True, name="Play")
        self.thread.start()
        self._started.wait(5)

    def _ready(self) -> bool:
        """The audio loop is up. While it is still starting (a busy PC can take longer than start() waits:
        loading the cues and the voice cache), wait for it instead of failing the line with "audio not
        running" (Diara's build, 2026-12-20)."""
        if self.loop is None and not self._closing and self.thread is not None and self.thread.is_alive():
            self._started.wait(20)
        return self.loop is not None and not self._closing

    def _call(self, fn, *args) -> bool:
        """Run fn(*args) on the audio loop; False if audio isn't running."""
        if not self._ready():
            return False
        self.loop.call_soon_threadsafe(fn, *args)
        return True

    def _run(self, coro, timeout=5.0):
        if not self._ready():
            coro.close()
            return None
        future = asyncio.run_coroutine_threadsafe(coro, self.loop)
        try:
            return future.result(timeout=timeout)
        except Exception:
            return None

    def speak(self, text: str, tone: str = "neutral", voice: str | None = None) -> int:
        speech_id = next(self._ids)
        text = clean_text(text)
        voice = self._voice_name(voice)
        if not text:
            self._spoken(speech_id, error="empty line")
        elif not self._call(self._enqueue_live, (speech_id, text, tone, voice)):
            self._spoken(speech_id, error="audio not running")
        return speech_id

    def prepare(self, lines, voice: str | None = None, takes: int | None = None) -> dict:
        """Make lines ahead of time. lines: [{"text", "tone"}] or [(text, tone)]."""
        voice = self._voice_name(voice)
        takes = int(takes or self.cfg.takes)
        if not 1 <= takes <= 5:
            raise ValueError("takes must be 1..5")
        jobs = []
        for item in lines or []:
            text, tone = (item.get("text"), item.get("tone", "neutral")) if isinstance(item, dict) else item
            text = clean_text(text)
            if text:
                jobs.append((text, str(tone or "neutral"), voice, takes))
        if len(jobs) > 200:
            raise ValueError("at most 200 lines at once")
        ready = sum(1 for text, tone, v, t in jobs if self._cached_takes(text, tone, v) >= t)
        if jobs:
            self._call(self._enqueue_prepare, jobs)
        return {"queued": len(jobs) - ready, "ready": ready, "voice": voice}

    def stop_audio(self) -> bool:
        """Silence now: cut the line playing, drop queued lines, stop the metronome and countdown.
        Lines being prepared in the background carry on (nothing is heard from them)."""
        return self._call(self._stop_audio)

    def skip(self, ids) -> bool:
        """Drop these lines if they are still playing or waiting; every other line is left alone."""
        return self._call(self._skip, {int(i) for i in ids})

    def reject(self, speech_id: int | None = None) -> dict:
        """Delete the take a line was played with (the last line when no id) and record a new one."""
        if not self._played:
            return {"rejected": False, "reason": "nothing played yet"}
        speech_id = speech_id if speech_id is not None else next(reversed(self._played))
        if speech_id not in self._played:
            return {"rejected": False, "reason": f"line {speech_id} is not known"}
        key, file, text, tone, voice = self._played[speech_id]
        ok = self.cache is not None and self.cache.reject(key, file)
        if ok:
            self._note(f"Audio: take of {text!r} rejected; recording a new one")
            self.prepare([(text, tone)], voice=voice)
        return {"rejected": bool(ok), "text": text, "tone": tone, "voice": voice,
                "takes_left": self.cache.takes(key) if self.cache is not None else 0}

    def bank(self, voice: str | None = None) -> dict:
        if self.cache is None:
            return {"lines": [], "pending": len(self._prep), "bytes": 0}
        return {"lines": self.cache.listing(voice), "pending": len(self._prep), "bytes": self.cache.size_bytes()}

    def clear_bank(self, voice: str | None = None) -> int:
        return self.cache.clear(voice) if self.cache is not None else 0

    def set_voice(self, name: str) -> dict:
        self.voice = self._voice_name(name)
        self._safe_publish("play.voice", {"voice": self.voice})
        if self.cfg.bank_on_start and self.tts_ready:
            self.prepare(START_BANK, voice=self.voice)
        return self.voices()

    def voices(self) -> dict:
        return {"voices": list(self.cfg.all_voices()), "current": self.voice}

    def sound(self, name: str) -> bool:
        if name not in CUES:
            raise ValueError(f"cue must be one of {', '.join(CUES)}")
        if self.loop is None or self._closing:
            return False
        asyncio.run_coroutine_threadsafe(self._play_cue(self.cues[name]), self.loop)
        return True

    def metronome(self, action: str = "start", bpm=None, beats=None, seconds=None, accent_every=0) -> dict:
        if action not in ("start", "stop", "state"):
            raise ValueError("action must be start, stop or state")
        if action == "start":
            bpm = float(bpm if bpm is not None else 60)
            if not 20 <= bpm <= 300:
                raise ValueError("bpm must be 20..300")
            beats = None if beats is None else int(beats)
            seconds = None if seconds is None else float(seconds)
            if beats is not None and not 1 <= beats <= 10000:
                raise ValueError("beats must be 1..10000")
            if seconds is not None and not 0 < seconds <= 3600:
                raise ValueError("seconds must be up to 3600")
            accent_every = int(accent_every or 0)
            if not 0 <= accent_every <= 32:
                raise ValueError("accent_every must be 0..32")
            self._run(self._metronome_start(bpm, beats, seconds, accent_every))
        elif action == "stop":
            self._run(self._cancel("_metro_task"))
        return {"running": self.metronome_running}

    def countdown(self, action: str = "start", start=3, interval_s=1.0, voice: bool = True,
                  zero: bool = False, wait_s: float = 0.0) -> dict:
        """Count down. ``zero``: also say "Zero" at zero (else the count just ends one interval after "One").
        ``wait_s``: let a line that is playing finish first, at most this long. Lines asked for during the count
        wait until it is over: a number would cut them off."""
        if action not in ("start", "stop"):
            raise ValueError("action must be start or stop")
        if action == "stop":
            self._run(self._cancel("_count_task"))
            return {"running": False}
        start, interval_s = int(start), float(interval_s)
        if not 1 <= start <= 10:
            raise ValueError("start must be 1..10")
        if not 0.5 <= interval_s <= 5:
            raise ValueError("interval_s must be 0.5..5")
        self._run(self._countdown_start(start, interval_s, bool(voice), bool(zero), max(0.0, min(5.0, float(wait_s)))))
        return {"running": True}

    def mic(self, action: str = "state") -> dict:
        if action not in ("enable", "disable", "state"):
            raise ValueError("mic action must be enable, disable or state")
        if action != "state" and self.loop is not None:
            self.mic_wanted = action == "enable"
            self._run(self._mic_start() if self.mic_wanted else self._mic_stop(), timeout=READY_TIMEOUT_S)
        return {"enabled": self.mic_wanted, "running": self.mic_running, "muted": self.muted,
                "output": self.output_mode}

    def _mic_restart(self) -> None:
        """A different microphone: restart only the microphone worker (the voice model stays loaded)."""
        if self.loop is not None:
            self._run(self._mic_stop(), timeout=READY_TIMEOUT_S)
            if self.mic_wanted:
                self._run(self._mic_start(), timeout=READY_TIMEOUT_S)

    def set_output(self, mode: str) -> dict:
        if mode not in OUTPUTS:
            raise ValueError("output must be speaker or headphones")
        self.output_mode = mode
        if mode == "headphones":
            self._call(self._set_mute, False)
        self._safe_publish("play.output", {"output": mode})
        return {"output": mode}

    def update(self, cfg: PlayConfig) -> None:
        """Take over settings that don't need the model reloaded (voices, tones, output, speaker, microphone)."""
        old, self.cfg = self.cfg, cfg
        if self.voice not in cfg.all_voices() or cfg.default_voice != old.default_voice:
            self.voice = cfg.first_voice()
        if cfg.output != old.output:
            self.set_output(cfg.output)
        if cfg.speaker != old.speaker:
            self._call(self._swap_backend)
        if cfg.mic_enabled != old.mic_enabled:
            threading.Thread(target=self.mic, args=("enable" if cfg.mic_enabled else "disable",),
                             daemon=True, name="PlayMic").start()
        elif cfg.mic_device != old.mic_device and self.mic_wanted:
            threading.Thread(target=self._mic_restart, daemon=True, name="PlayMic").start()

    def status(self) -> dict:
        return {"tts": self.tts_ready, "loading": self.tts_loading, "detail": self.tts_detail,
                "engine": self.cfg.engine, "speaker": self.speaker_name() if self.backend is not None else "",
                "device": self.tts_device, "vram_gb": self.vram_gb, "voice": self.voice,
                "voices": list(self.cfg.all_voices()), "output": self.output_mode,
                "mic": self.mic_running, "muted": self.muted, "metronome": self.metronome_running,
                "backend": getattr(self.backend, "name", "none"),
                "bank_lines": len(self.cache.entries) if self.cache is not None else 0,
                "pending": len(self._prep)}

    def stop(self, wait: float = 3.0) -> None:
        self._closing = True
        if self.loop is not None:
            try:
                asyncio.run_coroutine_threadsafe(self._shutdown(), self.loop)
            except RuntimeError:
                pass
        if self.thread is not None:
            self.thread.join(timeout=wait)

    # ------------------------------------------------------------ helpers
    def _voice_name(self, name) -> str:
        if name in (None, ""):
            return self.voice
        if name not in self.cfg.all_voices():
            raise ValueError(f"unknown voice {name!r}; voices: {', '.join(self.cfg.all_voices())}")
        return name

    def _line(self, text: str, tone: str, voice: str):
        tone_name, params = self.cfg.tone(tone)
        entry = self.cfg.all_voices()[voice]
        engine_params = {k: params[k] for k in ENGINE_PARAMS.get(self.cfg.engine, ()) if k in params}
        key = line_key(self.cfg.engine, voice_signature(self.cfg.engine, entry), text, engine_params)
        return key, tone_name, params, entry

    def _cached_takes(self, text, tone, voice) -> int:
        if self.cache is None:
            return 0
        return self.cache.takes(self._line(text, tone, voice)[0])

    def line_file(self, text: str, tone: str = "neutral"):
        """The best recording of a line in the cache (current voice), or None."""
        if self.cache is None:
            return None
        return self.cache.pick(self._line(clean_text(text), tone, self.voice)[0])

    def _spoken(self, speech_id: int, interrupted: bool = False, error: str | None = None) -> None:
        data = {"id": speech_id, "interrupted": interrupted}
        if error:
            data["error"] = error
        self._safe_publish("play.spoken", data)

    def _safe_publish(self, topic: str, data: dict) -> None:
        try:
            self.publish(topic, data)
        except Exception:
            pass

    def _note(self, text: str, level: str = "info") -> None:
        try:
            self.log(text, level)
        except Exception:
            pass

    @staticmethod
    def _read_wav(path) -> tuple[np.ndarray, int]:
        import soundfile as sf
        data, rate = sf.read(str(path), dtype="float32")
        return data, rate

    # ------------------------------------------------------------ loop
    def _thread_main(self) -> None:
        try:
            asyncio.run(self._main())
        except Exception as exc:
            self._note(f"Audio stopped: {type(exc).__name__}: {exc}", "warn")
        finally:
            self.loop = None
            self._started.set()

    async def _main(self) -> None:
        self._live: collections.deque = collections.deque()
        self._work = asyncio.Event()
        self._play_q: asyncio.Queue = asyncio.Queue()
        self._interrupt = asyncio.Event()
        self._speech_playing = False
        self._cues_playing = 0
        self._cue_done = asyncio.Event()
        self._cue_done.set()
        self._count_over = asyncio.Event()           # no count-in is running: lines may play
        self._count_over.set()
        self._skipped: set = set()                   # lines dropped before they were made or played
        self._speaking_id = None
        self._tts_settled = asyncio.Event()          # the speech worker is ready, or failed to start
        self._active = 0
        self._quiet_at = 0.0
        self._stop = asyncio.Event()
        self._tts_proc = None
        self._mic_proc = None
        self._replies: dict = {}
        self._tasks: set = set()
        self._metro_task = self._count_task = self._mic_task = None
        if self.backend is None:
            self._open_backend()
        if self.cues is None:
            self.cues = load_cues()
        if self.cache is None:
            try:
                self.cache = VoiceCache(self.cfg.cache_dir or voice_home() / "cache")
            except Exception as exc:
                self._note(f"Audio: voice cache unavailable ({exc})", "warn")
        self.loop = asyncio.get_running_loop()
        self._started.set()
        tasks = [self._task(self._tts_start()), self._task(self._synth_loop()), self._task(self._play_loop())]
        if self.mic_wanted:
            self._task(self._mic_start())
        await self._stop.wait()
        pending = list(self._tasks) + tasks
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        try:
            self.backend.close()
        except Exception:
            pass

    def _open_backend(self) -> None:
        """Open the speaker from the settings and say in the Activity log where sound goes."""
        problems: list[str] = []
        try:
            self.backend = make_backend(self.cfg.speaker, problems)
        except Exception as exc:
            problems.append(f"{type(exc).__name__}: {exc}")
            self.backend = NullBackend()
        for problem in problems:
            self._note(f"Audio: could not open {problem}", "warn")
        self._speaker_name = None
        silent = isinstance(self.backend, NullBackend)
        self._note(f"Audio: sound plays on {self.speaker_name()}" + ("; nothing will be heard" if silent else ""),
                   "warn" if silent or problems else "info")

    def speaker_name(self) -> str:
        """Where sound goes, e.g. "the Windows default device (Speakers (Realtek(R) Audio))"."""
        if getattr(self, "_speaker_name", None) is None:
            try:
                self._speaker_name = self.backend.describe()
            except Exception:
                self._speaker_name = getattr(self.backend, "name", "unknown output")
        return self._speaker_name

    def _swap_backend(self) -> None:
        """The speaker setting changed: close the old output and open the new one (no model reload)."""
        old = self.backend
        try:
            old.stop()
            old.close()
        except Exception:
            pass
        self._open_backend()
        self._safe_publish("play.state", {"tts": self.tts_ready, "mic": self.mic_running, "detail": self.tts_detail})

    def _task(self, coro) -> asyncio.Task:
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _cancel(self, name: str) -> None:
        task = getattr(self, name, None)
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    async def _shutdown(self) -> None:
        for proc in (self._tts_proc, self._mic_proc):
            await self._end_proc(proc)
        try:
            self.backend.stop()
        except Exception:
            pass
        self._stop.set()

    async def _end_proc(self, proc) -> None:
        if proc is None:
            return
        try:
            proc.stdin.write(b'{"op": "quit"}\nquit\n')
            await proc.stdin.drain()
            await asyncio.wait_for(proc.wait(), timeout=2)
        except Exception:
            try:
                proc.terminate()
            except Exception:
                pass

    # ------------------------------------------------------------ TTS worker
    def _tts_argv(self, outdir: str) -> list[str]:
        cfg = self.cfg
        entry = cfg.all_voices()[self.voice]
        return [cfg.engine_python(), str(worker_path()), "tts", "--engine", cfg.engine,
                "--voice", entry.get("voice") or cfg.voice, "--reference", entry.get("reference_wav") or "",
                "--device", cfg.torch_device, "--min-free-gb", str(cfg.min_free_vram_gb), "--outdir", outdir]

    async def _tts_start(self) -> None:
        if self.cfg.engine == "none":
            self.tts_detail = "speech off (engine none)"
            self._tts_settled.set()
            self._safe_publish("play.state", {"tts": False, "mic": self.mic_running, "detail": self.tts_detail})
            return
        outdir = tempfile.mkdtemp(prefix="bridge-tts-")
        self.tts_loading = True
        self.tts_detail = f"loading the {self.cfg.engine} voice model (the first start can take a few minutes)"
        self._safe_publish("play.state", {"tts": False, "loading": True, "mic": self.mic_running,
                                          "detail": self.tts_detail})
        try:
            self._tts_proc = await self.spawn(self._tts_argv(outdir), worker_env(self.cfg))
            first = await asyncio.wait_for(_first_message(self._tts_proc.stdout), timeout=READY_TIMEOUT_S)
        except Exception as exc:
            first = {"ready": False, "error": f"{type(exc).__name__}: {exc}"}
        self.tts_loading = False
        self._tts_settled.set()
        self.tts_ready = bool(first.get("ready"))
        self.tts_device = first.get("device", "")
        self.vram_gb = first.get("vram_gb")
        where = f" on {self.tts_device}" if self.tts_device else ""
        vram = f", {self.vram_gb} GB graphics memory" if self.vram_gb else ""
        self.tts_detail = (f"{self.cfg.engine} ready{where}{vram}" if self.tts_ready
                           else f"speech unavailable: {first.get('error', 'no answer')}"[:300])
        if first.get("note"):
            self.tts_detail += f" ({first['note']})"
        self._note(f"Audio: {self.tts_detail}", "info" if self.tts_ready else "warn")
        self._safe_publish("play.state", {"tts": self.tts_ready, "mic": self.mic_running, "detail": self.tts_detail})
        if self.tts_ready:
            if self.cfg.bank_on_start and self.cache is not None:
                self.prepare(START_BANK)
            await self._tts_reader()

    async def _tts_reader(self) -> None:
        while True:
            line = await self._tts_proc.stdout.readline()
            if not line:
                self.tts_ready = False
                self.tts_detail = "speech worker ended"
                self._note("Audio: the speech worker ended; speech is off until restart", "warn")
                for waiter in self._replies.values():
                    if not waiter.done():
                        waiter.set_result({"error": "speech worker ended"})
                return
            try:
                reply = json.loads(line)
            except ValueError:
                continue
            if not isinstance(reply, dict):
                continue
            if reply.get("device") and reply["device"] != self.tts_device:
                self.tts_device = reply["device"]
                self._note(f"Audio: speech moved to {self.tts_device} ({reply.get('note', '')})", "warn")
            waiter = self._replies.pop(reply.get("id"), None)
            if waiter is not None and not waiter.done():
                waiter.set_result(reply)

    async def _synthesise(self, request_id, text: str, params: dict, entry: dict) -> dict:
        if not self.tts_ready:
            return {"error": self.tts_detail}
        waiter = asyncio.get_running_loop().create_future()
        self._replies[request_id] = waiter
        request = {"id": request_id, "text": text, **params, "voice": entry.get("voice") or self.cfg.voice,
                   "reference": entry.get("reference_wav") or ""}
        self._tts_proc.stdin.write((json.dumps(request) + "\n").encode("utf-8"))
        await self._tts_proc.stdin.drain()
        try:
            return await asyncio.wait_for(waiter, timeout=SYNTH_TIMEOUT_S)
        finally:
            self._replies.pop(request_id, None)

    async def _render(self, key, text, tone_name, params, voice, entry, request_id) -> Path:
        """One new take of a line, stored in the cache; returns its file."""
        reply = await self._synthesise(request_id, text, params, entry)
        if "error" in reply:
            raise RuntimeError(reply["error"])
        meta = {"text": text, "tone": tone_name, "voice": voice, "engine": self.cfg.engine,
                "seconds": reply.get("seconds")}
        if self.cache is None:
            return Path(reply["path"])
        try:
            samples, rate = self.load_wav(reply["path"])
            speed = params.get("speed", 1.0) if self.cfg.engine == "kokoro" else 0.8 if tone_name == "soft" else 1.0
            meta["score"] = take_score(samples, rate, text, speed)
        except Exception:
            pass
        return self.cache.add(key, reply["path"], meta)

    def _enqueue_live(self, item) -> None:
        self._live.append(item)
        self._work.set()

    def _enqueue_prepare(self, jobs) -> None:
        self._prep.extend(jobs)
        self._work.set()

    async def _wait_ready(self) -> None:
        """Until the speech worker has loaded its model or failed to (a line asked for while the
        model loads is spoken once it is ready, not dropped after a few seconds)."""
        try:
            await asyncio.wait_for(self._tts_settled.wait(), timeout=READY_TIMEOUT_S + 5)
        except asyncio.TimeoutError:
            pass

    async def _synth_loop(self) -> None:
        prep_n = itertools.count(1)
        while True:
            if not self._live and not self._prep:
                self._work.clear()
                await self._work.wait()
            if self._live:
                await self._live_line(*self._live.popleft())
            elif self._prep:
                await self._prepare_one(self._prep[0], f"p{next(prep_n)}")

    async def _live_line(self, speech_id, text, tone, voice) -> None:
        epoch = self._epoch
        try:
            key, tone_name, params, entry = self._line(text, tone, voice)
            path = self.cache.pick(key, self.cfg.take_choice) if self.cache is not None else None
            cached = path is not None
            if path is None:
                if not self.tts_ready:
                    await self._wait_ready()
                if not self.tts_ready:
                    self._note(f"Audio: line {speech_id} not spoken ({self.tts_detail})"[:300], "warn")
                    self._spoken(speech_id, error=self.tts_detail)
                    return
                path = await self._render(key, text, tone_name, params, voice, entry, speech_id)
            samples, rate = self.load_wav(path)
            samples = shape(samples, params.get("volume", 1.0))
        except Exception as exc:
            self._note(f"Audio: line {speech_id} not spoken ({type(exc).__name__}: {exc})"[:300], "warn")
            self._spoken(speech_id, error=f"{type(exc).__name__}: {exc}"[:200])
            return
        if epoch != self._epoch:
            self._spoken(speech_id, error="stopped")
            return
        if speech_id in self._skipped:
            self._skipped.discard(speech_id)
            self._spoken(speech_id, error="skipped")
            return
        self._played[speech_id] = (key, Path(path).name, text, tone_name, voice)
        while len(self._played) > 200:
            self._played.popitem(last=False)
        await self._play_q.put((speech_id, text, tone_name, voice, cached, samples, rate, epoch))

    def _enough(self, key: str, takes: int) -> bool:
        """Enough takes of a prepared line. Chatterbox sometimes rushes or drags one: then it gets another try."""
        have = self.cache.takes(key)
        if have < takes:
            return False
        return self.cfg.engine != "chatterbox" or have >= max(MOST_TAKES, takes) or self.cache.best_score(key) <= GOOD_TAKE

    async def _prepare_one(self, job, request_id) -> None:
        text, tone, voice, takes = job
        try:
            key, tone_name, params, entry = self._line(text, tone, voice)
            if self.cache is None or self._enough(key, takes):
                self._prep.popleft()
                return
            if not self.tts_ready:
                await self._wait_ready()
                if not self.tts_ready:
                    self._prep.clear()
                    return
            await self._render(key, text, tone_name, params, voice, entry, request_id)
            if self._enough(key, takes):
                self._prep.popleft()
                self._safe_publish("play.prepared", {"text": text, "tone": tone_name, "voice": voice,
                                                     "takes": self.cache.takes(key), "pending": len(self._prep)})
        except Exception as exc:
            if self._prep and self._prep[0] is job:
                self._prep.popleft()
            self._note(f"Audio: could not prepare {text!r} ({type(exc).__name__}: {exc})"[:300], "warn")

    # ------------------------------------------------------------ output and mute
    def _skip(self, ids: set) -> None:
        if self._speaking_id in ids:
            self._skipped.add(self._speaking_id)
            self._interrupt.set()
        for item in [i for i in self._live if i[0] in ids]:
            self._live.remove(item)
            self._spoken(item[0], error="skipped")
            ids.discard(item[0])
        # the rest is being made or waits in the play queue: dropped when its turn comes
        self._skipped |= ids
        while len(self._skipped) > 200:
            self._skipped.pop()

    def _stop_audio(self) -> None:
        self._epoch += 1
        dropped = 0
        while self._live:
            speech_id = self._live.popleft()[0]
            self._spoken(speech_id, error="stopped")
            dropped += 1
        while not self._play_q.empty():
            item = self._play_q.get_nowait()
            self._spoken(item[0], error="stopped")
            dropped += 1
        if self._speech_playing:
            self._interrupt.set()
        for name in ("_metro_task", "_count_task"):
            task = getattr(self, name, None)
            if task is not None and not task.done():
                task.cancel()
        self._safe_publish("play.stopped", {"dropped": dropped})

    async def _play_loop(self) -> None:
        while True:
            speech_id, text, tone, voice, cached, samples, rate, epoch = await self._play_q.get()
            while not (self._cue_done.is_set() and self._count_over.is_set()):
                await self._count_over.wait()            # the next number would cut the line off
                await self._cue_done.wait()              # never start a line over a cue
            if epoch != self._epoch:
                self._spoken(speech_id, error="stopped")
                continue
            if speech_id in self._skipped:
                self._skipped.discard(speech_id)
                self._spoken(speech_id, error="skipped")
                continue
            self._interrupt.clear()
            self._speech_playing = True
            self._speaking_id = speech_id
            self._safe_publish("play.speaking", {"id": speech_id, "text": text, "tone": tone, "voice": voice,
                                                 "cached": cached})
            interrupted, error = False, None
            self._begin()
            try:
                handle = self.backend.start(samples, rate)
                try:
                    await asyncio.wait_for(self._interrupt.wait(), timeout=len(samples) / float(rate))
                    interrupted = True
                    self.backend.stop(handle)
                except asyncio.TimeoutError:
                    pass
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"[:200]
                self._note(f"Audio: playback failed ({error})", "warn")
            finally:
                self._speech_playing = False
                self._speaking_id = None
                self._interrupt.clear()
                self._finish(float(self.cfg.unmute_delay_s))
            if speech_id in self._skipped:
                self._skipped.discard(speech_id)
                error = error or "skipped"
            self._spoken(speech_id, interrupted=interrupted, error=error)

    async def _play_cue(self, cue, volume: float = 1.6) -> None:
        samples, rate = cue
        self._cues_playing += 1
        self._cue_done.clear()
        if self._speech_playing:
            self._interrupt.set()                        # the cue must be heard: cut the line that is playing
            await asyncio.sleep(0)
        self._begin()
        try:
            self.backend.start(shape(samples, volume), rate)
            await asyncio.sleep(len(samples) / float(rate))
        except Exception as exc:
            self._note(f"Audio: cue failed ({type(exc).__name__}: {exc})", "warn")
        finally:
            self._cues_playing -= 1
            if not self._cues_playing:
                self._cue_done.set()
            self._finish(float(self.cfg.unmute_delay_s))

    def _tick(self, accent: bool) -> None:
        if self._speech_playing and not getattr(self.backend, "mixes", True):
            return                                       # can't mix: don't cut speech for a tick
        samples, rate = self.cues["tick"]
        self._begin()
        try:
            self.backend.start(shape(samples, 1.6 if accent else 1.0), rate)
        except Exception:
            pass
        self.loop.call_later(len(samples) / float(rate), self._finish, TICK_UNMUTE_S)

    def _begin(self) -> None:
        self._active += 1
        if self.output_mode == "speaker":
            self._set_mute(True)

    def _finish(self, delay: float) -> None:
        self._active = max(0, self._active - 1)
        self._quiet_at = max(self._quiet_at, self.loop.time() + delay)
        self.loop.call_at(self._quiet_at, self._maybe_unmute)

    def _maybe_unmute(self) -> None:
        if self._active:
            return                                       # the sound still playing schedules this again
        remaining = self._quiet_at - self.loop.time()
        if remaining > UNMUTE_TOLERANCE_S:
            # Windows may run a timer a clock tick (~15.6 ms) early. Doing nothing then left the
            # microphone muted for good, so check again when the quiet time is really over.
            self.loop.call_later(remaining, self._maybe_unmute)
            return
        self._set_mute(False)

    def _set_mute(self, value: bool) -> None:
        if self.muted == value:
            return
        self.muted = value
        if self._mic_proc is not None:
            try:
                self._mic_proc.stdin.write(b"mute\n" if value else b"unmute\n")
            except Exception:
                pass

    # ------------------------------------------------------------ metronome and countdown
    async def _metronome_start(self, bpm, beats, seconds, accent_every) -> None:
        await self._cancel("_metro_task")
        self._metro_task = self._task(self._metronome(bpm, beats, seconds, accent_every))

    async def _metronome(self, bpm, beats, seconds, accent_every) -> None:
        interval = 60.0 / bpm
        if beats is None:
            beats = max(1, int((seconds if seconds is not None else 3600) / interval))
        start = self.loop.time() + 0.05
        count = 0
        self.metronome_running = True
        self._safe_publish("play.metronome", {"running": True, "bpm": bpm, "beats": beats})
        try:
            while count < beats:
                await asyncio.sleep(max(0.0, start + count * interval - self.loop.time()))
                self._tick(bool(accent_every) and count % accent_every == 0)
                count += 1
            await asyncio.sleep(interval)
        finally:
            self.metronome_running = False
            self._safe_publish("play.metronome", {"running": False, "bpm": bpm, "played": count})

    async def _countdown_start(self, start, interval_s, voice, zero=False, wait_s=0.0) -> None:
        await self._cancel("_count_task")
        self._count_over.clear()
        self._count_task = self._task(self._countdown(start, interval_s, voice, zero, wait_s))
        self._count_task.add_done_callback(self._count_ended)

    def _count_ended(self, task) -> None:
        if self._count_task is task:                     # also when it was cancelled before it ran
            self._count_over.set()

    async def _countdown(self, start, interval_s, voice, zero=False, wait_s=0.0) -> None:
        try:
            give_up = self.loop.time() + wait_s
            while self._speech_playing and self.loop.time() < give_up:
                await asyncio.sleep(0.02)
            begin = self.loop.time() + 0.05
            for step, number in enumerate(range(start, -1 if zero else 0, -1)):
                await asyncio.sleep(max(0.0, begin + step * interval_s - self.loop.time()))
                cue, volume, spoken = self.cues["count"], 1.6, False
                if voice and self.cache is not None:
                    key, _tone, params, _entry = self._line(NUMBER_WORDS[number - 1] if number else ZERO_WORD, "command",
                                                              self.voice)
                    path = self.cache.pick(key)
                    if path is not None:
                        try:
                            cue, volume, spoken = trim_start(*self.load_wav(path)), params.get("volume", 1.0), True
                        except Exception:
                            pass
                self._safe_publish("play.countdown", {"n": number, "spoken": spoken})
                self._task(self._play_cue(cue, volume=volume))
            if not zero:
                await asyncio.sleep(interval_s)
            self._safe_publish("play.countdown", {"done": True})
        except asyncio.CancelledError:
            self._safe_publish("play.countdown", {"done": False, "stopped": True})
            raise

    # ------------------------------------------------------------ microphone
    def _mic_argv(self) -> list[str]:
        cfg = self.cfg
        return [cfg.python, str(worker_path()), "mic", "--model", cfg.whisper_model, "--device", cfg.mic_device,
                "--compute", cfg.whisper_device, "--language", cfg.language, "--words", ",".join(WORDS)]

    async def _mic_start(self, downloaded: bool = False) -> None:
        if self._mic_proc is not None:
            return
        try:
            self._mic_proc = await self.spawn(self._mic_argv(), worker_env(self.cfg))
            first = await asyncio.wait_for(_first_message(self._mic_proc.stdout), timeout=READY_TIMEOUT_S)
        except Exception as exc:
            first = {"ready": False, "error": f"{type(exc).__name__}: {exc}"}
        if not first.get("ready") and not downloaded and _model_not_downloaded(first.get("error", "")):
            # The install fetches the "small" model; another Accuracy choice was never downloaded, and offline
            # mode forbids it. Fetch it once (online for this one step), then start again.
            await self._end_proc(self._mic_proc)
            self._mic_proc = None
            if await self._download_whisper():
                return await self._mic_start(downloaded=True)
        if not first.get("ready"):
            self._note(f"Audio: microphone unavailable ({first.get('error', 'no answer')})"[:300], "warn")
            await self._end_proc(self._mic_proc)
            self._mic_proc = None
            return
        self.mic_running = True
        if self.muted:
            self._mic_proc.stdin.write(b"mute\n")
        heard_on = f", listening with {first['input']}" if first.get("input") else ""
        self._note(f"Audio: microphone on ({first.get('transcriber', 'whisper')} {self.cfg.whisper_model}{heard_on})")
        self._safe_publish("play.state", {"tts": self.tts_ready, "mic": True, "detail": self.tts_detail})
        self._mic_task = self._task(self._mic_reader(self._mic_proc))

    async def _mic_reader(self, proc) -> None:
        while True:
            line = await proc.stdout.readline()
            if not line:
                break
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if not isinstance(message, dict):
                continue
            if "level" in message:
                self._safe_publish("hear.level", {"db": message["level"], "muted": self.muted})
            text = message.get("text")
            if text and not self.muted:
                self._safe_publish("hear.text", {"text": text, "seconds": message.get("seconds"),
                                                 "confidence": message.get("confidence")})
                word = message.get("word")
                if word in WORDS:
                    self._safe_publish(f"hear.{word}", {"word": word})
        if self._mic_proc is proc:
            self._mic_proc = None
            self.mic_running = False
            if not self._closing:
                self._note("Audio: the microphone stopped", "warn")
                self._safe_publish("play.state", {"tts": self.tts_ready, "mic": False, "detail": self.tts_detail})

    async def _download_whisper(self) -> bool:
        model = self.cfg.whisper_model
        self._note(f"Audio: downloading the speech-recognition model '{model}' (once; it can take a few minutes)…")
        env = worker_env(self.cfg)
        env.pop("HF_HUB_OFFLINE", None)
        env.pop("TRANSFORMERS_OFFLINE", None)
        try:
            proc = await self.spawn([self.cfg.python, str(worker_path()), "download", "--engine", "none",
                                     "--whisper", model], env)
            answer = await asyncio.wait_for(_first_message(proc.stdout), timeout=READY_TIMEOUT_S)
            await self._end_proc(proc)
        except Exception as exc:
            answer = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        if answer.get("ok"):
            self._note(f"Audio: speech-recognition model '{model}' downloaded")
            return True
        self._note(f"Audio: the speech-recognition model '{model}' could not be downloaded "
                   f"({answer.get('error', 'no answer')})"[:300], "warn")
        return False

    async def _mic_stop(self) -> None:
        proc, self._mic_proc = self._mic_proc, None
        self.mic_running = False
        await self._end_proc(proc)
