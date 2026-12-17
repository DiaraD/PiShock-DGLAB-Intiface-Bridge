"""One-click voice install: a private Python with Chatterbox, Whisper and Kokoro.

Everything goes to ``voice_home()`` (``%LOCALAPPDATA%\\PiShockIntifaceBridge\\voice``):

    uv/            uv, a standalone Python package installer (downloaded from GitHub)
    python/        Python 3.11 (installed by uv)
    env/           Chatterbox, faster-whisper, PyTorch (CUDA build on an NVIDIA card)
    kokoro-env/    Kokoro on a small CPU-only PyTorch: records the approved voice blend
    hf/            the models
    voices/        reference clips (blend.wav)
    install.json   which steps are done, so a stopped install continues where it was

Each step is skipped when already done; *Repair* runs them all again. After
the install, sessions run offline: the models are on disk and the bridge tells
the libraries not to look online.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable

from .paths import voice_home

UV_URL = "https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip"
PYTHON_VERSION = "3.11"
TORCH = ("torch==2.6.0", "torchaudio==2.6.0")      # the version chatterbox-tts 0.1.7 asks for
TORCH_INDEX = "https://download.pytorch.org/whl/{}"
# setuptools<81: Chatterbox's watermark library imports pkg_resources, which setuptools 81 removed.
PACKAGES = ("chatterbox-tts==0.1.7", "faster-whisper>=1.1", "sounddevice", "soundfile", "setuptools<81")
KOKORO_PACKAGES = ("kokoro>=0.9.4", "soundfile")
BLEND = "bm_fable,bm_george"
WHISPER_MODEL = "small"
MIN_FREE_GB = 15
REFERENCE_TEXT = ("Good. Settle in and listen to me. We'll take this slowly, one step at a time. "
                  "When I tell you to press, you press. When I tell you to hold, you hold. "
                  "You're doing well so far, so let's keep it that way.")
STEPS = (("uv", "Download the installer (uv)"),
         ("python", f"Install Python {PYTHON_VERSION}"),
         ("env", "Create the voice environment"),
         ("torch", "Install PyTorch"),
         ("packages", "Install Chatterbox and Whisper"),
         ("kokoro", "Install Kokoro (for the voice blend)"),
         ("models", "Download the voice and speech-recognition models"),
         ("reference", "Record the voice blend"),
         ("tidy", "Clean up downloads"))


class InstallError(RuntimeError):
    pass


class Cancelled(InstallError):
    pass


def env_python(env: Path) -> Path:
    return env / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


def detect_gpu(run=subprocess.run) -> dict | None:
    """{"name", "vram_gb", "free_gb"} of the first NVIDIA GPU, or None."""
    try:
        result = run(["nvidia-smi", "--query-gpu=name,memory.total,memory.free", "--format=csv,noheader,nounits"],
                     capture_output=True, text=True, timeout=15, creationflags=_no_window())
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0 or not result.stdout.strip():
        return None
    name, total, free = [part.strip() for part in result.stdout.strip().splitlines()[0].split(",")]
    return {"name": name, "vram_gb": round(float(total) / 1024, 1), "free_gb": round(float(free) / 1024, 1)}


def _no_window() -> int:
    return 0x08000000 if sys.platform == "win32" else 0


def run_process(argv, env=None, on_line=None, holder=None) -> int:
    """Run a command, passing each output line to on_line; holder["proc"] allows cancelling."""
    proc = subprocess.Popen([str(a) for a in argv], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, env=env, text=True, encoding="utf-8", errors="replace",
                            creationflags=_no_window())
    if holder is not None:
        holder["proc"] = proc
    for line in proc.stdout:
        if on_line:
            on_line(line.rstrip())
    return proc.wait()


def download_file(url: str, target: Path, on_progress=None, cancel: threading.Event | None = None) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(target.suffix + ".part")
    with urllib.request.urlopen(url, timeout=60) as response, open(partial, "wb") as handle:
        total = int(response.headers.get("Content-Length") or 0)
        done = 0
        while True:
            if cancel is not None and cancel.is_set():
                raise Cancelled("stopped")
            chunk = response.read(1 << 16)
            if not chunk:
                break
            handle.write(chunk)
            done += len(chunk)
            if on_progress and total:
                on_progress(done / total)
    os.replace(partial, target)


def read_message(stream, skipped: list[str] | None = None) -> dict:
    """The next JSON object line from a worker; other lines (a library's printed warning) are
    skipped and kept in `skipped`. {} when the worker ends."""
    while True:
        line = stream.readline()
        if not line:
            return {}
        try:
            message = json.loads(line)
        except ValueError:
            message = None
        if isinstance(message, dict):
            return message
        if skipped is not None and line.strip():
            skipped.append(line.strip()[:200])


def _tail(path: Path, lines: int = 6) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace").strip().splitlines()
    except OSError:
        return ""
    return " | ".join(line.strip() for line in text[-lines:] if line.strip())[:600]


def record_reference(python: str, voice: str, out: Path, env: dict | None = None,
                     worker: Path | None = None, text: str = REFERENCE_TEXT) -> float:
    """Speak a neutral ~10 s passage with Kokoro and save it as a voice reference; returns seconds."""
    from .player import worker_path
    with tempfile.TemporaryDirectory() as tmp:
        errors = Path(tmp) / "worker-errors.txt"
        skipped: list[str] = []

        def why(message: dict) -> str:
            reason = message.get("error") or "no answer"
            extra = _tail(errors) or " | ".join(skipped[-3:])
            return f"{reason} ({extra})" if extra and not message.get("error") else reason

        with open(errors, "w", encoding="utf-8") as error_file:
            proc = subprocess.Popen([python, str(worker or worker_path()), "tts", "--engine", "kokoro",
                                     "--voice", voice, "--device", "cpu", "--outdir", tmp],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=error_file,
                                    text=True, encoding="utf-8", errors="replace", env=env,
                                    creationflags=_no_window())
            try:
                ready = read_message(proc.stdout, skipped)
                if not ready.get("ready"):
                    raise InstallError(f"Kokoro is not available: {why(ready)}")
                proc.stdin.write(json.dumps({"id": "reference", "text": text, "speed": 0.95, "voice": voice}) + "\n")
                proc.stdin.flush()
                reply = read_message(proc.stdout, skipped)
                if "path" not in reply:
                    raise InstallError(f"Recording the voice failed: {why(reply)}")
                out.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(reply["path"], out)
                return float(reply.get("seconds") or 0)
            finally:
                try:
                    if proc.poll() is None:
                        proc.stdin.write('{"op": "quit"}\n')
                        proc.stdin.flush()
                    proc.wait(timeout=10)
                except Exception:
                    proc.kill()
                    proc.wait()
                for stream in (proc.stdin, proc.stdout):
                    try:
                        stream.close()
                    except Exception:
                        pass


class Installer:
    def __init__(self, home: Path | None = None, *, run=run_process, download=download_file,
                 gpu=detect_gpu, reference=record_reference, log: Callable[[str], None] | None = None,
                 progress: Callable[[int, int, str, float | None], None] | None = None):
        self.home = Path(home or voice_home())
        self.run = run
        self.download = download
        self.gpu = gpu
        self.reference = reference
        self.log = log or (lambda text: None)
        self.progress = progress or (lambda index, total, text, fraction: None)
        self.cancel_event = threading.Event()
        self.holder: dict = {}

    # ------------------------------------------------------------ paths and state
    @property
    def uv(self) -> Path:
        return self.home / "uv" / ("uv.exe" if sys.platform == "win32" else "uv")

    @property
    def python(self) -> Path:
        return env_python(self.home / "env")

    @property
    def kokoro_python(self) -> Path:
        return env_python(self.home / "kokoro-env")

    @property
    def blend(self) -> Path:
        return self.home / "voices" / "blend.wav"

    def state(self) -> dict:
        try:
            return json.loads((self.home / "install.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"done": []}

    def _save_state(self, state: dict) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / "install.json").write_text(json.dumps(state, indent=2), encoding="utf-8")

    def installed(self) -> bool:
        state = self.state()
        return all(key in state.get("done", []) for key, _ in STEPS) and self.python.exists()

    def size_gb(self) -> float:
        total = 0
        for root, _dirs, files in os.walk(self.home):
            for name in files:
                try:
                    total += os.path.getsize(os.path.join(root, name))
                except OSError:
                    pass
        return round(total / 1e9, 1)

    def env(self) -> dict:
        env = dict(os.environ)
        env.update({"UV_PYTHON_INSTALL_DIR": str(self.home / "python"), "UV_CACHE_DIR": str(self.home / "uv-cache"),
                    "HF_HOME": str(self.home / "hf"), "PYTHONIOENCODING": "utf-8", "UV_NO_PROGRESS": "1",
                    "HF_HUB_DISABLE_SYMLINKS_WARNING": "1"})
        env.pop("HF_HUB_OFFLINE", None)
        env.pop("PYTHONPATH", None)
        return env

    def play_settings(self, current: dict | None = None) -> dict:
        """The play settings for this install, keeping the user's other choices (tones, mic, …)."""
        play = dict(current or {})
        voices = dict(play.get("voices") or {})
        voices.setdefault("blend", {"voice": BLEND, "reference_wav": str(self.blend)})
        play.update({"enabled": True, "engine": "chatterbox", "python": str(self.python),
                     "kokoro_python": str(self.kokoro_python), "hf_home": str(self.home / "hf"),
                     "offline": True, "voices": voices,
                     "default_voice": play.get("default_voice") if play.get("default_voice") in voices else "blend",
                     "whisper_model": play.get("whisper_model", WHISPER_MODEL)})
        return play

    # ------------------------------------------------------------ running
    def cancel(self) -> None:
        self.cancel_event.set()
        proc = self.holder.get("proc")
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass

    def _cmd(self, *argv, env=None) -> None:
        if self.cancel_event.is_set():
            raise Cancelled("stopped")
        self.log("> " + " ".join(str(a) for a in argv))
        code = self.run(list(argv), env=env or self.env(), on_line=self.log, holder=self.holder)
        if self.cancel_event.is_set():
            raise Cancelled("stopped")
        if code != 0:
            raise InstallError(f"{Path(str(argv[0])).name} {argv[1] if len(argv) > 1 else ''} failed "
                               f"(exit code {code}); see the log above")

    def install(self, repair: bool = False) -> dict:
        """Run the missing steps (all of them with repair). Returns the state; raises InstallError."""
        self.cancel_event.clear()
        state = self.state()
        if repair:
            state["done"] = []
        self.home.mkdir(parents=True, exist_ok=True)
        free_gb = shutil.disk_usage(self.home).free / 1e9
        if free_gb < MIN_FREE_GB and not set(state.get("done", [])) >= {"torch", "packages"}:
            raise InstallError(f"Only {free_gb:.0f} GB free on that drive; the voice needs about {MIN_FREE_GB} GB "
                               f"while installing (about 9 GB afterwards)")
        gpu = self.gpu()
        state["gpu"] = gpu
        total = len(STEPS)
        for index, (key, title) in enumerate(STEPS):
            if key in state.get("done", []):
                continue
            self.progress(index, total, title, None)
            self.log(f"== {title}")
            started = time.monotonic()
            getattr(self, f"_step_{key}")(state, lambda f, i=index, t=title: self.progress(i, total, t, f))
            state.setdefault("done", []).append(key)
            self._save_state(state)
            self.log(f"   done in {time.monotonic() - started:.0f} s")
        state["installed_at"] = time.strftime("%Y-%m-%d %H:%M")
        self._save_state(state)
        self.progress(total, total, "Installed", 1.0)
        return state

    def remove(self) -> None:
        self.cancel()
        if self.home.exists():
            shutil.rmtree(self.home, ignore_errors=True)

    # ------------------------------------------------------------ steps
    def _step_uv(self, state, fraction) -> None:
        archive = self.home / "uv" / "uv.zip"
        self.download(UV_URL, archive, fraction, self.cancel_event)
        checksum = archive.with_name("uv.zip.sha256")
        try:
            self.download(UV_URL + ".sha256", checksum, None, self.cancel_event)
            expected = checksum.read_text().split()[0].strip().lower()
            actual = hashlib.sha256(archive.read_bytes()).hexdigest()
            if expected != actual:
                raise InstallError("The downloaded installer is damaged (checksum mismatch); try again")
        except InstallError:
            raise
        except Exception as exc:
            self.log(f"   checksum not checked ({exc})")
        with zipfile.ZipFile(archive) as zf:
            for member in zf.namelist():
                if Path(member).name in ("uv.exe", "uv"):
                    self.uv.write_bytes(zf.read(member))
        if not self.uv.exists():
            raise InstallError("uv was not found in the download")
        if sys.platform != "win32":
            self.uv.chmod(0o755)
        archive.unlink(missing_ok=True)

    def _step_python(self, state, fraction) -> None:
        self._cmd(self.uv, "python", "install", PYTHON_VERSION)

    def _step_env(self, state, fraction) -> None:
        self._cmd(self.uv, "venv", self.home / "env", "--python", PYTHON_VERSION, "--allow-existing", "--seed")
        self._cmd(self.uv, "venv", self.home / "kokoro-env", "--python", PYTHON_VERSION, "--allow-existing",
                  "--seed")

    def _step_torch(self, state, fraction) -> None:
        flavour = "cu124" if state.get("gpu") else "cpu"
        self.log(f"   graphics card: {state['gpu']['name']} ({state['gpu']['vram_gb']} GB)" if state.get("gpu")
                 else "   no NVIDIA graphics card found: the voice will run on the processor (slower)")
        self._cmd(self.uv, "pip", "install", "--python", self.python, *TORCH,
                  "--index-url", TORCH_INDEX.format(flavour))
        self._cmd(self.uv, "pip", "install", "--python", self.kokoro_python, TORCH[0],
                  "--index-url", TORCH_INDEX.format("cpu"))

    def _step_packages(self, state, fraction) -> None:
        # torch is already installed and satisfies chatterbox's pin, so it is kept (with CUDA)
        self._cmd(self.uv, "pip", "install", "--python", self.python, *PACKAGES)

    def _step_kokoro(self, state, fraction) -> None:
        self._cmd(self.uv, "pip", "install", "--python", self.kokoro_python, *KOKORO_PACKAGES)

    def _step_models(self, state, fraction) -> None:
        from .player import worker_path
        # Also here, so an install that stopped after "packages" gets it when it continues.
        self._cmd(self.uv, "pip", "install", "--python", self.python, "setuptools<81")
        self._cmd(self.python, worker_path(), "download", "--engine", "chatterbox", "--whisper", WHISPER_MODEL)
        self._cmd(self.kokoro_python, worker_path(), "download", "--engine", "kokoro", "--voice", BLEND)

    def _step_reference(self, state, fraction) -> None:
        seconds = self.reference(str(self.kokoro_python), BLEND, self.blend, self.env())
        self.log(f"   recorded {self.blend} ({seconds:.1f} s)")

    def _step_tidy(self, state, fraction) -> None:
        self._cmd(self.uv, "cache", "clean")


class BackgroundInstall:
    """Runs an install on a thread for the window; poll() reports progress."""

    def __init__(self, installer: Installer, repair: bool = False, on_done=None):
        self.installer = installer
        self.lines: list[str] = []
        self.step = (0, len(STEPS), "Starting", None)
        self.result: dict | None = None
        self.error: str | None = None
        self.done = threading.Event()
        self.on_done = on_done
        installer.log = self._log
        installer.progress = self._progress
        self.thread = threading.Thread(target=self._run, args=(repair,), daemon=True, name="VoiceInstall")
        self.thread.start()

    def _log(self, text: str) -> None:
        self.lines.append(text)
        del self.lines[:-400]

    def _progress(self, index, total, text, fraction) -> None:
        self.step = (index, total, text, fraction)

    def _run(self, repair: bool) -> None:
        try:
            self.result = self.installer.install(repair=repair)
        except Cancelled:
            self.error = "Stopped. Install again to continue where it stopped."
        except InstallError as exc:
            self.error = str(exc)
        except Exception as exc:
            self.error = f"{type(exc).__name__}: {exc}"
        finally:
            if self.error:
                self._log(f"!! {self.error}")
            self.done.set()
            if self.on_done:
                try:
                    self.on_done(self)
                except Exception:
                    pass

    def cancel(self) -> None:
        self.installer.cancel()
