"""Audio checks, run from the bridge folder:

    python -m pishock_bridge.play audition [--engine chatterbox] [--python PATH] [--mic]
    python -m pishock_bridge.play check            which engines the speech environment has
    python -m pishock_bridge.play make-cues        regenerate the three cue WAVs
    python -m pishock_bridge.play make-reference   record a Kokoro voice (or blend) as a reference
                                                   clip for Chatterbox (keeps the same voice)
    python -m pishock_bridge.play install [--repair]   the same install as the Voice page's button

Settings come from the "play" section of the bridge's settings.json; options
here override them for this run only.
"""
from __future__ import annotations

import argparse
import json
import queue
import subprocess
import sys
import time
from pathlib import Path

from .config import CUES, WORDS, PlayConfig

AUDITION = [
    ("scold", "There's the pull. That's the one."),
    ("scold", "You let it go. That's a miss."),
    ("praise", "Good. That's the one."),
    ("praise", "Cold. Keep it cold."),
    ("command", "Press when the green goes on."),
    ("command", "Hold. Don't let go."),
    ("tease", "You're doing fine. Almost."),
    ("tease", "I can tell you're thinking about it."),
    ("neutral", "Check-in. Press two."),
    ("neutral", "We're starting. Get into position."),
]


def load_config(args) -> PlayConfig:
    data = {}
    try:
        from ..models import load_settings
        data = dict(load_settings().play or {})
    except Exception as exc:
        print(f"(settings not read: {exc}; using defaults)")
    for key in ("python", "engine", "voice", "reference_wav", "speaker", "torch_device"):
        value = getattr(args, key, None)
        if value:
            data[key] = value
    if getattr(args, "mic", False):
        data["mic_enabled"] = True
    data["enabled"] = True
    return PlayConfig.from_dict(data)


def audition(args) -> int:
    from .player import Player
    cfg = load_config(args)
    events: queue.Queue = queue.Queue()
    player = Player(cfg, lambda topic, data: events.put((topic, data)),
                    lambda text, level="info": print(f"  [{level}] {text}"))
    print(f"Engine {cfg.engine}, voice {cfg.voice}"
          + (f", reference {cfg.reference_wav}" if cfg.reference_wav else "") + f", python {cfg.python}")
    print("Loading the voice (the first run downloads the model, which can take a few minutes)…")
    player.start()
    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        try:
            topic, data = events.get(timeout=0.5)
        except queue.Empty:
            continue
        if topic == "play.state":
            print(f"  {data['detail']}")
            break
    if not player.tts_ready:
        print("FAIL: no speech. Run `python -m pishock_bridge.play check` to see what the speech environment lacks.")
        player.stop()
        return 1
    failures = 0
    for tone, line in AUDITION:
        speech_id = player.speak(line, tone)
        started = time.monotonic()
        while True:
            try:
                topic, data = events.get(timeout=90)
            except queue.Empty:
                print(f"  {tone:8} no answer for line {speech_id}")
                failures += 1
                break
            if topic == "play.speaking" and data["id"] == speech_id:
                waited = time.monotonic() - started
                print(f"  {tone:8} {line!r} (ready after {waited:.1f} s)")
            elif topic == "play.spoken" and data["id"] == speech_id:
                if data.get("error"):
                    print(f"  {tone:8} NOT SPOKEN: {data['error']}")
                    failures += 1
                break
        time.sleep(0.6)
    print("Cue sounds:")
    for name in CUES:
        print(f"  {name}")
        player.sound(name)
        time.sleep(1.2)
    if cfg.mic_enabled:
        print(f"Microphone: say each word once, with a pause: {', '.join(WORDS)} (20 s)")
        heard = []
        end = time.monotonic() + 20
        while time.monotonic() < end:
            try:
                topic, data = events.get(timeout=0.5)
            except queue.Empty:
                continue
            if topic.startswith("hear."):
                heard.append(data["word"])
                print(f"  heard: {data['word']}")
        print(f"  {len(heard)} word(s) heard" + ("" if heard else " (is the microphone set and working?)"))
    player.stop()
    print("Done. PASS = it sounds like a person speaking to you, not a narrator reading."
          if not failures else f"{failures} line(s) failed.")
    return 1 if failures else 0


def run_worker(cfg: PlayConfig, *argv: str) -> subprocess.CompletedProcess:
    from .player import worker_path
    return subprocess.run([cfg.python, str(worker_path()), *argv], capture_output=True, text=True, timeout=900)


def check(args) -> int:
    cfg = load_config(args)
    try:
        result = run_worker(cfg, "check")
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"Could not run {cfg.python}: {exc}")
        return 1
    print(result.stdout.strip() or result.stderr.strip())
    return result.returncode


def make_reference(args) -> int:
    """Speak a neutral ~10 s passage with Kokoro and save it as a voice reference for Chatterbox."""
    from .install import InstallError, record_reference
    from .player import worker_env
    cfg = load_config(args)
    out = Path(args.out).resolve()
    voice = args.voice or cfg.voice
    try:
        seconds = record_reference(cfg.kokoro_python or cfg.python, voice, out, worker_env(cfg))
    except (InstallError, OSError, ValueError) as exc:
        print(f"Failed: {exc}")
        return 1
    print(f"Saved {out} ({seconds:.1f} s). Add it as a voice on the Voice page, or in the play settings:")
    print(json.dumps({"voices": {out.stem: {"voice": voice, "reference_wav": str(out)}}}, indent=2))
    return 0


def install(args) -> int:
    from .install import Installer, InstallError

    def progress(index, total, text, fraction):
        if fraction is None:
            print(f"[{index + 1}/{total}] {text}")
    installer = Installer(log=print, progress=progress)
    print(f"Installing the voice into {installer.home}")
    try:
        installer.install(repair=args.repair)
    except InstallError as exc:
        print(f"FAILED: {exc}")
        return 1
    print("Installed. Add this to the \"play\" settings (the Voice page does it for you):")
    print(json.dumps(installer.play_settings(), indent=2))
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m pishock_bridge.play")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("audition", "check", "make-reference"):
        p = sub.add_parser(name)
        p.add_argument("--python", help="Python of the speech environment")
        p.add_argument("--engine", choices=("kokoro", "chatterbox"))
        p.add_argument("--voice")
        p.add_argument("--reference", dest="reference_wav")
        p.add_argument("--speaker")
        p.add_argument("--device", dest="torch_device", choices=("auto", "cuda", "cpu"))
        if name == "audition":
            p.add_argument("--mic", action="store_true", help="also test the microphone words")
        if name == "make-reference":
            p.add_argument("--out", default=str(Path.home() / "bridge-voice-reference.wav"))
    inst = sub.add_parser("install", help="install Chatterbox, Whisper and Kokoro into a private environment")
    inst.add_argument("--repair", action="store_true", help="run every step again")
    sub.add_parser("make-cues")
    args = parser.parse_args(argv)
    if args.command == "audition":
        return audition(args)
    if args.command == "check":
        return check(args)
    if args.command == "make-reference":
        return make_reference(args)
    if args.command == "install":
        return install(args)
    from .cues import make_cues
    for path in make_cues():
        print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
