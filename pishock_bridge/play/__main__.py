"""Audio checks, run from the bridge folder:

    python -m pishock_bridge.play audition [--engine chatterbox] [--python PATH] [--mic]
    python -m pishock_bridge.play check            which engines the speech environment has
    python -m pishock_bridge.play make-cues        regenerate the three cue WAVs
    python -m pishock_bridge.play make-reference   record the Kokoro voice blend as a reference
                                                   clip for Chatterbox (keeps the same voice)

Settings come from the "play" section of the bridge's settings.json; options
here override them for this run only.
"""
from __future__ import annotations

import argparse
import json
import queue
import subprocess
import sys
import tempfile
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
    """Speak a neutral ~10 s passage with the Kokoro blend and save it as Chatterbox's voice reference."""
    cfg = load_config(args)
    out = Path(args.out).resolve()
    text = ("Good. Settle in and listen to me. We'll take this slowly, one step at a time. "
            "When I tell you to press, you press. When I tell you to hold, you hold. "
            "You're doing well so far, so let's keep it that way.")
    with tempfile.TemporaryDirectory() as tmp:
        from .player import worker_path
        proc = subprocess.Popen([cfg.python, str(worker_path()), "tts", "--engine", "kokoro",
                                 "--voice", cfg.voice, "--outdir", tmp],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        ready = json.loads(proc.stdout.readline() or "{}")
        if not ready.get("ready"):
            print(f"Kokoro is not available: {ready.get('error')}")
            proc.kill()
            return 1
        proc.stdin.write(json.dumps({"id": "reference", "text": text, "speed": 0.95}) + "\n")
        proc.stdin.flush()
        reply = json.loads(proc.stdout.readline() or "{}")
        proc.stdin.write('{"op": "quit"}\n')
        proc.stdin.flush()
        proc.wait(timeout=10)
        if "path" not in reply:
            print(f"Failed: {reply.get('error')}")
            return 1
        out.parent.mkdir(parents=True, exist_ok=True)
        Path(reply["path"]).replace(out)
    print(f"Saved {out} ({reply['seconds']} s). Set \"reference_wav\" to this path in the play settings.")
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
    sub.add_parser("make-cues")
    args = parser.parse_args(argv)
    if args.command == "audition":
        return audition(args)
    if args.command == "check":
        return check(args)
    if args.command == "make-reference":
        return make_reference(args)
    from .cues import make_cues
    for path in make_cues():
        print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
