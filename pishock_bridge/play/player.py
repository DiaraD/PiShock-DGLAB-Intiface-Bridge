"""The play/hear subsystem at run time.

One thread with its own asyncio loop, so nothing here can ever hold up the
device path:

* ``speak`` lines are synthesised by the speech worker (a subprocess in the
  TTS environment) in order, then played in order.
* ``sound`` plays a cue at once; a cue interrupts a line that is playing
  (the check-in must be heard), and the remaining lines continue afterwards.
* The microphone worker (optional) reports close / zero / hold; it is muted
  while anything plays and for ``unmute_delay_s`` afterwards.
* Every failure degrades to silence, is logged, and is reported as an event;
  callers never get an exception.

Events: ``play.speaking`` {id, text, tone}, ``play.spoken`` {id, interrupted,
error?}, ``play.state`` {tts, mic, detail}, ``hear.close`` / ``hear.zero`` /
``hear.hold`` {word}.
"""
from __future__ import annotations

import asyncio
import itertools
import json
import sys
import tempfile
import threading
from pathlib import Path
from typing import Callable

import numpy as np

from .audio import NullBackend, make_backend, shape
from .config import CUES, WORDS, PlayConfig
from .cues import load_cues

READY_TIMEOUT_S = 240.0     # first model load can be slow
SYNTH_TIMEOUT_S = 60.0


def worker_path() -> Path:
    """worker.py on disk (frozen builds ship it as data next to the package)."""
    base = Path(getattr(sys, "_MEIPASS", "")) / "pishock_bridge" / "play" / "worker.py"
    return base if getattr(sys, "frozen", False) and base.exists() else Path(__file__).with_name("worker.py")


async def _spawn(argv: list[str]):
    return await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.PIPE,
                                                stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.DEVNULL)


class Player:
    def __init__(self, cfg: PlayConfig, publish: Callable[[str, dict], None], log: Callable[[str, str], None],
                 *, backend=None, spawn=None, cues=None, load_wav=None):
        self.cfg = cfg
        self.publish = publish
        self.log = log
        self.backend = backend
        self.spawn = spawn or _spawn
        self.cues = cues
        self.load_wav = load_wav or self._read_wav
        self._ids = itertools.count(1)
        self.loop: asyncio.AbstractEventLoop | None = None
        self.thread: threading.Thread | None = None
        self.tts_ready = False
        self.tts_detail = "not started"
        self.mic_running = False
        self.mic_wanted = bool(cfg.mic_enabled)
        self.muted = False
        self._started = threading.Event()
        self._closing = False

    # ------------------------------------------------------------ thread-safe API
    def start(self) -> None:
        if self.thread and self.thread.is_alive():
            return
        self.thread = threading.Thread(target=self._thread_main, daemon=True, name="Play")
        self.thread.start()
        self._started.wait(5)

    def speak(self, text: str, tone: str = "neutral") -> int:
        speech_id = next(self._ids)
        text = str(text or "").strip()
        if not text:
            self._spoken(speech_id, error="empty line")
        elif self.loop is None or self._closing:
            self._spoken(speech_id, error="audio not running")
        else:
            self.loop.call_soon_threadsafe(self._speak_q.put_nowait, (speech_id, text, tone))
        return speech_id

    def sound(self, name: str) -> bool:
        if name not in CUES:
            raise ValueError(f"cue must be one of {', '.join(CUES)}")
        if self.loop is None or self._closing:
            return False
        asyncio.run_coroutine_threadsafe(self._play_cue(name), self.loop)
        return True

    def mic(self, action: str = "state") -> dict:
        if action not in ("enable", "disable", "state"):
            raise ValueError("mic action must be enable, disable or state")
        if action != "state" and self.loop is not None:
            self.mic_wanted = action == "enable"
            future = asyncio.run_coroutine_threadsafe(
                self._mic_start() if self.mic_wanted else self._mic_stop(), self.loop)
            try:
                future.result(timeout=5)
            except Exception:
                pass
        return {"enabled": self.mic_wanted, "running": self.mic_running, "muted": self.muted}

    def status(self) -> dict:
        return {"tts": self.tts_ready, "detail": self.tts_detail, "engine": self.cfg.engine,
                "voice": self.cfg.voice, "mic": self.mic_running,
                "backend": getattr(self.backend, "name", "none")}

    def stop(self, wait: float = 3.0) -> None:
        self._closing = True
        if self.loop is not None:
            asyncio.run_coroutine_threadsafe(self._shutdown(), self.loop)
        if self.thread is not None:
            self.thread.join(timeout=wait)

    # ------------------------------------------------------------ helpers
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
    def _read_wav(path: str) -> tuple[np.ndarray, int]:
        import soundfile as sf
        data, rate = sf.read(path, dtype="float32")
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
        self.loop = asyncio.get_running_loop()
        self._speak_q: asyncio.Queue = asyncio.Queue()
        self._play_q: asyncio.Queue = asyncio.Queue()
        self._out_lock = asyncio.Lock()
        self._interrupt = asyncio.Event()
        self._tts_playing = False
        self._unmute_task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self._tts_proc = None
        self._mic_proc = None
        self._replies: dict = {}
        if self.backend is None:
            try:
                self.backend = make_backend(self.cfg.speaker)
            except Exception as exc:
                self._note(f"Audio: no speaker ({exc}); nothing will be heard", "warn")
                self.backend = NullBackend()
        if self.cues is None:
            self.cues = load_cues()
        self._started.set()
        tasks = [asyncio.create_task(self._tts_start()), asyncio.create_task(self._synth_loop()),
                 asyncio.create_task(self._play_loop())]
        if self.mic_wanted:
            tasks.append(asyncio.create_task(self._mic_start()))
        await self._stop.wait()
        tasks += [t for t in (self._unmute_task, getattr(self, '_mic_task', None)) if t is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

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
        return [cfg.python, str(worker_path()), "tts", "--engine", cfg.engine, "--voice", cfg.voice,
                "--reference", cfg.reference_wav, "--device", cfg.torch_device, "--outdir", outdir]

    async def _tts_start(self) -> None:
        if self.cfg.engine == "none":
            self.tts_detail = "speech off (engine none)"
            self._safe_publish("play.state", {"tts": False, "mic": self.mic_running, "detail": self.tts_detail})
            return
        outdir = tempfile.mkdtemp(prefix="bridge-tts-")
        try:
            self._tts_proc = await self.spawn(self._tts_argv(outdir))
            line = await asyncio.wait_for(self._tts_proc.stdout.readline(), timeout=READY_TIMEOUT_S)
            first = json.loads(line or b"{}")
        except Exception as exc:
            first = {"ready": False, "error": f"{type(exc).__name__}: {exc}"}
        self.tts_ready = bool(first.get("ready"))
        self.tts_detail = (f"{self.cfg.engine} ready" if self.tts_ready
                           else f"speech unavailable: {first.get('error', 'no answer')}"[:300])
        self._note(f"Audio: {self.tts_detail}", "info" if self.tts_ready else "warn")
        self._safe_publish("play.state", {"tts": self.tts_ready, "mic": self.mic_running, "detail": self.tts_detail})
        if self.tts_ready:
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
            waiter = self._replies.pop(reply.get("id"), None)
            if waiter is not None and not waiter.done():
                waiter.set_result(reply)

    async def _synthesise(self, speech_id: int, text: str, params: dict) -> dict:
        waiter = asyncio.get_running_loop().create_future()
        self._replies[speech_id] = waiter
        request = {"id": speech_id, "text": text, **params}
        self._tts_proc.stdin.write((json.dumps(request) + "\n").encode("utf-8"))
        await self._tts_proc.stdin.drain()
        return await asyncio.wait_for(waiter, timeout=SYNTH_TIMEOUT_S)

    async def _synth_loop(self) -> None:
        while True:
            speech_id, text, tone = await self._speak_q.get()
            tone_name, params = self.cfg.tone(tone)
            if not self.tts_ready:
                # Wait briefly for a worker that is still loading, then give up on this line.
                for _ in range(50):
                    if self.tts_ready or "unavailable" in self.tts_detail or "ended" in self.tts_detail:
                        break
                    await asyncio.sleep(0.1)
            if not self.tts_ready:
                self._spoken(speech_id, error=self.tts_detail)
                continue
            try:
                reply = await self._synthesise(speech_id, text, params)
                if "error" in reply:
                    raise RuntimeError(reply["error"])
                samples, rate = self.load_wav(reply["path"])
                samples = shape(samples, params.get("volume", 1.0))
            except Exception as exc:
                self._note(f"Audio: line {speech_id} not spoken ({type(exc).__name__}: {exc})"[:300], "warn")
                self._spoken(speech_id, error=f"{type(exc).__name__}: {exc}"[:200])
                continue
            await self._play_q.put((speech_id, text, tone_name, samples, rate))

    # ------------------------------------------------------------ playback
    async def _play_loop(self) -> None:
        while True:
            speech_id, text, tone, samples, rate = await self._play_q.get()
            async with self._out_lock:
                self._interrupt.clear()
                self._tts_playing = True
                self._safe_publish("play.speaking", {"id": speech_id, "text": text, "tone": tone})
                interrupted, error = await self._output(samples, rate, interruptible=True)
                self._tts_playing = False
            self._spoken(speech_id, interrupted=interrupted, error=error)

    async def _play_cue(self, name: str) -> None:
        samples, rate = self.cues[name]
        if self._tts_playing:
            self._interrupt.set()            # the cue must be heard: cut the line that is playing
        async with self._out_lock:
            await self._output(shape(samples, 1.6), rate, interruptible=False)

    async def _output(self, samples: np.ndarray, rate: int, interruptible: bool) -> tuple[bool, str | None]:
        await self._mute(True)
        interrupted, error = False, None
        try:
            self.backend.start(samples, rate)
            duration = len(samples) / float(rate)
            if interruptible:
                try:
                    await asyncio.wait_for(self._interrupt.wait(), timeout=duration)
                    interrupted = True
                    self.backend.stop()
                except asyncio.TimeoutError:
                    pass
            else:
                await asyncio.sleep(duration)
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"[:200]
            self._note(f"Audio: playback failed ({error})", "warn")
        finally:
            self._interrupt.clear()
            self._schedule_unmute()
        return interrupted, error

    # ------------------------------------------------------------ microphone
    async def _mute(self, value: bool) -> None:
        if self._unmute_task is not None and value:
            self._unmute_task.cancel()
            self._unmute_task = None
        if self.muted == value:
            return
        self.muted = value
        if self._mic_proc is not None:
            try:
                self._mic_proc.stdin.write(b"mute\n" if value else b"unmute\n")
                await self._mic_proc.stdin.drain()
            except Exception:
                pass

    def _schedule_unmute(self) -> None:
        async def later():
            await asyncio.sleep(float(self.cfg.unmute_delay_s))
            if not self._out_lock.locked():
                await self._mute(False)
        if self._unmute_task is not None:
            self._unmute_task.cancel()
        self._unmute_task = asyncio.create_task(later())

    async def _mic_start(self) -> None:
        if self._mic_proc is not None:
            return
        cfg = self.cfg
        argv = [cfg.python, str(worker_path()), "mic", "--model", cfg.whisper_model,
                "--words", ",".join(WORDS), "--device", cfg.mic_device]
        try:
            self._mic_proc = await self.spawn(argv)
            first = json.loads(await asyncio.wait_for(self._mic_proc.stdout.readline(), timeout=READY_TIMEOUT_S)
                               or b"{}")
        except Exception as exc:
            first = {"ready": False, "error": f"{type(exc).__name__}: {exc}"}
        if not first.get("ready"):
            self._note(f"Audio: microphone unavailable ({first.get('error', 'no answer')})"[:300], "warn")
            await self._end_proc(self._mic_proc)
            self._mic_proc = None
            return
        self.mic_running = True
        if self.muted:
            self._mic_proc.stdin.write(b"mute\n")
        self._safe_publish("play.state", {"tts": self.tts_ready, "mic": True, "detail": self.tts_detail})
        self._mic_task = asyncio.create_task(self._mic_reader(self._mic_proc))

    async def _mic_reader(self, proc) -> None:
        while True:
            line = await proc.stdout.readline()
            if not line:
                break
            try:
                word = json.loads(line).get("hear")
            except ValueError:
                continue
            if word in WORDS and not self.muted:
                self._safe_publish(f"hear.{word}", {"word": word})
        if self._mic_proc is proc:
            self._mic_proc = None
            self.mic_running = False

    async def _mic_stop(self) -> None:
        proc, self._mic_proc = self._mic_proc, None
        self.mic_running = False
        await self._end_proc(proc)
