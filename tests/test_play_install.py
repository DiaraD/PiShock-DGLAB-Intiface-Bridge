"""The one-click voice installer, with fake downloads and commands (no network)."""
import hashlib
import io
import json
import sys
import time
import zipfile
from collections import namedtuple
from pathlib import Path

import pytest

from pishock_bridge.play import install as inst
from pishock_bridge.play.install import STEPS, BackgroundInstall, Installer, InstallError, detect_gpu

UV_NAME = "uv.exe" if sys.platform == "win32" else "uv"


def uv_zip() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr(f"uv-x86_64-pc-windows-msvc/{UV_NAME}", b"#!uv")
    return buffer.getvalue()


class Fakes:
    def __init__(self, fail_on=None, bad_checksum=False, gpu=True):
        self.commands = []
        self.downloads = []
        self.fail_on = fail_on
        self.bad_checksum = bad_checksum
        self.gpu_info = {"name": "NVIDIA GeForce RTX 4090", "vram_gb": 24.0, "free_gb": 3.5} if gpu else None

    def run(self, argv, env=None, on_line=None, holder=None):
        argv = [str(a) for a in argv]
        self.commands.append(argv)
        if on_line:
            on_line("working")
        if self.fail_on and self.fail_on in " ".join(argv):
            return 2
        if argv[1] == "venv":                                       # uv venv <dir>: make its python
            python = inst.env_python(Path(argv[2]))
            python.parent.mkdir(parents=True, exist_ok=True)
            python.write_text("")
        return 0

    def download(self, url, target, on_progress=None, cancel=None):
        self.downloads.append(url)
        target.parent.mkdir(parents=True, exist_ok=True)
        data = uv_zip()
        if url.endswith(".sha256"):
            digest = "0" * 64 if self.bad_checksum else hashlib.sha256(data).hexdigest()
            target.write_text(f"{digest}  uv-x86_64-pc-windows-msvc.zip\n")
        else:
            target.write_bytes(data)
            if on_progress:
                on_progress(1.0)

    def gpu(self):
        return self.gpu_info

    def reference(self, python, voice, out, env=None):
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"RIFF")
        return 10.2


def make(tmp_path, fakes, **kw):
    lines = []
    installer = Installer(tmp_path / "voice", run=fakes.run, download=fakes.download, gpu=fakes.gpu,
                          reference=fakes.reference, log=lines.append, **kw)
    return installer, lines


def joined(fakes):
    return [" ".join(c) for c in fakes.commands]


def test_full_install_runs_every_step_in_order(tmp_path):
    fakes = Fakes()
    steps = []
    installer, lines = make(tmp_path, fakes, progress=lambda i, total, text, f: steps.append((i, text, f)))
    state = installer.install()
    assert state["done"] == [key for key, _ in STEPS]
    assert installer.uv.read_bytes() == b"#!uv" and installer.blend.exists()
    cmds = joined(fakes)
    assert cmds[0].endswith("python install 3.11")
    assert any("venv" in c and c.endswith("--allow-existing --seed") and "kokoro-env" in c for c in cmds)
    torch_cmd = next(c for c in cmds if "torch==2.6.0 torchaudio==2.6.0" in c)
    assert torch_cmd.endswith("--index-url https://download.pytorch.org/whl/cu124")       # GPU: CUDA build
    assert any("kokoro-env" in c and "torch==2.6.0 --index-url https://download.pytorch.org/whl/cpu" in c
               for c in cmds)
    packages = next(c for c in cmds if "chatterbox-tts==0.1.7" in c)
    assert "faster-whisper" in packages and str(installer.python) in packages and "torch" not in packages
    assert "setuptools<81" in packages                           # Chatterbox's watermarker needs pkg_resources
    assert any(c.endswith("setuptools<81") and "env" in c for c in cmds[cmds.index(packages) + 1:])
    assert cmds.index(torch_cmd) < cmds.index(packages)          # torch first, so the CUDA build is kept
    assert any("download --engine chatterbox --whisper small" in c for c in cmds)
    assert cmds[-1].endswith("cache clean")
    assert steps[-1] == (len(STEPS), "Installed", 1.0)
    assert any("RTX 4090" in line for line in lines)
    assert installer.installed()
    saved = json.loads((tmp_path / "voice" / "install.json").read_text())
    assert saved["gpu"]["name"].endswith("4090") and saved["installed_at"]


def test_without_a_gpu_the_cpu_build_is_installed(tmp_path):
    fakes = Fakes(gpu=False)
    installer, lines = make(tmp_path, fakes)
    installer.install()
    torch_cmd = next(c for c in joined(fakes) if "torchaudio" in c)
    assert torch_cmd.endswith("/whl/cpu")
    assert any("no NVIDIA graphics card" in line for line in lines)


def test_a_failed_step_stops_and_the_next_install_continues_there(tmp_path):
    fakes = Fakes(fail_on="chatterbox-tts")
    installer, _ = make(tmp_path, fakes)
    with pytest.raises(InstallError, match="exit code 2"):
        installer.install()
    assert installer.state()["done"] == ["uv", "python", "env", "torch"]
    assert not installer.installed()
    fakes.fail_on = None
    fakes.commands.clear()
    fakes.downloads.clear()
    installer.install()
    assert not fakes.downloads and not any("python install" in c for c in joined(fakes))
    assert "chatterbox-tts==0.1.7" in joined(fakes)[0]
    fakes.commands.clear()
    installer.install()
    assert fakes.commands == []                                   # everything done: nothing to do
    installer.install(repair=True)
    assert any("python install" in c for c in joined(fakes))      # repair runs every step again


def test_damaged_download_is_refused(tmp_path):
    installer, _ = make(tmp_path, Fakes(bad_checksum=True))
    with pytest.raises(InstallError, match="checksum"):
        installer.install()
    assert installer.state().get("done", []) == []


def test_not_enough_disk_space(tmp_path, monkeypatch):
    Usage = namedtuple("Usage", "total used free")
    monkeypatch.setattr(inst.shutil, "disk_usage", lambda path: Usage(100e9, 95e9, 5e9))
    installer, _ = make(tmp_path, Fakes())
    with pytest.raises(InstallError, match="Only 5 GB free"):
        installer.install()


def test_settings_from_an_install_keep_the_users_choices(tmp_path):
    installer, _ = make(tmp_path, Fakes())
    current = {"mic_enabled": True, "output": "headphones", "tones": {"scold": {"exaggeration": 1.2}},
               "voices": {"warm": {"reference_wav": "w.wav"}}, "default_voice": "warm", "whisper_model": "medium"}
    play = installer.play_settings(current)
    assert play["enabled"] and play["engine"] == "chatterbox" and play["offline"]
    assert play["python"] == str(installer.python) and play["kokoro_python"] == str(installer.kokoro_python)
    assert play["voices"]["blend"]["reference_wav"] == str(installer.blend) and "warm" in play["voices"]
    assert play["default_voice"] == "warm" and play["mic_enabled"] and play["output"] == "headphones"
    assert play["tones"] == {"scold": {"exaggeration": 1.2}} and play["whisper_model"] == "medium"
    assert installer.play_settings({})["default_voice"] == "blend"
    from pishock_bridge.play.config import PlayConfig
    PlayConfig.from_dict(play)                                    # valid settings


def test_background_install_cancel_and_remove(tmp_path):
    fakes = Fakes()
    gate = {"stop": False}
    original = fakes.run

    def slow_run(argv, env=None, on_line=None, holder=None):
        if "torchaudio==2.6.0" in " ".join(str(a) for a in argv):
            while not gate["stop"]:
                time.sleep(0.01)
        return original(argv, env, on_line, holder)
    fakes.run = slow_run
    installer, _ = make(tmp_path, fakes)
    job = BackgroundInstall(installer)
    deadline = time.monotonic() + 3
    while job.step[2] != "Install PyTorch" and time.monotonic() < deadline:
        time.sleep(0.01)
    job.cancel()
    gate["stop"] = True
    assert job.done.wait(3)
    assert "Stopped" in job.error and "torch" not in installer.state()["done"]
    finished = []
    job = BackgroundInstall(installer, on_done=finished.append)
    assert job.done.wait(3) and job.error is None and finished == [job]
    assert job.step[2] == "Installed" and any(line.startswith("== ") for line in job.lines)
    installer.remove()
    assert not (tmp_path / "voice").exists() and not installer.installed()


def test_detect_gpu():
    Result = namedtuple("Result", "returncode stdout")
    assert detect_gpu(lambda *a, **k: Result(0, "NVIDIA GeForce RTX 4090, 24564, 3620\n")) == {
        "name": "NVIDIA GeForce RTX 4090", "vram_gb": 24.0, "free_gb": 3.5}

    def missing(*a, **k):
        raise FileNotFoundError("nvidia-smi")
    assert detect_gpu(missing) is None
    assert detect_gpu(lambda *a, **k: Result(9, "")) is None


STUB_KOKORO = '''
import numpy as np
class KPipeline:
    def __init__(self, lang_code, **kw):
        pass
    def __call__(self, text, voice, speed):
        assert voice == "bm_fable,bm_george"
        yield text, "", np.full(24000, 0.1, dtype="float32")
'''


def test_record_reference_with_a_stub_kokoro(tmp_path, monkeypatch):
    (tmp_path / "kokoro").mkdir()
    (tmp_path / "kokoro" / "__init__.py").write_text(STUB_KOKORO)
    import os
    env = dict(os.environ, PYTHONPATH=str(tmp_path))
    out = tmp_path / "voices" / "blend.wav"
    seconds = inst.record_reference(sys.executable, "bm_fable,bm_george", out, env)
    assert out.exists() and seconds == 1.0
    with pytest.raises(InstallError, match="Kokoro is not available"):
        inst.record_reference(sys.executable, "bm_fable,bm_george", out, dict(os.environ, PYTHONPATH=""))
