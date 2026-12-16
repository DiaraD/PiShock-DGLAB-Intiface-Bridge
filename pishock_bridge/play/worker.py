"""Speech worker: runs inside the TTS/STT Python environment (e.g. G:\\AI\\piper).

Standalone on purpose: it imports nothing from the bridge, so the bridge's
own build needs no PyTorch. The bridge starts it as a subprocess and talks
JSON lines over stdin/stdout. Diagnostics go to stderr.

    python worker.py tts --engine kokoro --voice bm_fable,bm_george --outdir DIR
        first line:  {"ready": true, "engine": "kokoro", "sr": 24000} or {"ready": false, "error": "..."}
        request:     {"id": 1, "text": "...", "speed": 1.0, "exaggeration": 0.5, "cfg_weight": 0.5}
        reply:       {"id": 1, "path": "DIR/1.wav", "seconds": 1.8} or {"id": 1, "error": "..."}

    python worker.py mic --model small --words close,zero,hold [--device NAME]
        first line:  {"ready": true} or {"ready": false, "error": "..."}
        events:      {"hear": "close"}
        stdin:       mute | unmute | quit

    python worker.py check     prints which engines import in this environment
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import re
import sys
import threading
import time


def out(obj) -> None:
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def err(text: str) -> None:
    sys.stderr.write(text + "\n")
    sys.stderr.flush()


# ------------------------------------------------------------------ TTS engines
class KokoroEngine:
    def __init__(self, voice: str, device: str):
        from kokoro import KPipeline                     # noqa: imported in the speech environment
        self.voice = voice
        lang = voice.split(",")[0].strip()[:1] or "a"     # bm_... -> "b" (British English)
        kwargs = {} if device == "auto" else {"device": device}
        try:
            self.pipeline = KPipeline(lang_code=lang, **kwargs)
        except TypeError:
            self.pipeline = KPipeline(lang_code=lang)
        self.sr = 24000

    def synth(self, text: str, params: dict):
        import numpy as np
        chunks = []
        for _graphemes, _phonemes, audio in self.pipeline(text, voice=self.voice,
                                                          speed=float(params.get("speed", 1.0))):
            if audio is not None:
                chunks.append(audio.detach().cpu().numpy() if hasattr(audio, "detach") else np.asarray(audio))
        if not chunks:
            raise RuntimeError("Kokoro produced no audio")
        return np.concatenate(chunks).astype("float32"), self.sr


class ChatterboxEngine:
    def __init__(self, reference: str, device: str):
        from chatterbox.tts import ChatterboxTTS         # noqa: imported in the speech environment
        if device == "auto":
            try:
                import torch
                device = "cuda" if torch.cuda.is_available() else "cpu"
            except Exception:
                device = "cpu"
        self.model = ChatterboxTTS.from_pretrained(device=device)
        self.reference = reference or None
        self.sr = int(self.model.sr)

    def synth(self, text: str, params: dict):
        kwargs = {"exaggeration": float(params.get("exaggeration", 0.5)),
                  "cfg_weight": float(params.get("cfg_weight", 0.5))}
        if self.reference:
            kwargs["audio_prompt_path"] = self.reference
        wav = self.model.generate(text, **kwargs)
        audio = wav.squeeze().detach().cpu().numpy() if hasattr(wav, "detach") else wav
        return audio.astype("float32"), self.sr


def make_engine(name: str, voice: str, reference: str, device: str):
    if name == "kokoro":
        return KokoroEngine(voice, device)
    if name == "chatterbox":
        return ChatterboxEngine(reference, device)
    raise ValueError(f"unknown engine {name}")


def serve_tts(args) -> int:
    try:
        import soundfile as sf
        engine = make_engine(args.engine, args.voice, args.reference, args.device)
    except Exception as exc:
        out({"ready": False, "error": f"{type(exc).__name__}: {exc}"[:400]})
        return 1
    os.makedirs(args.outdir, exist_ok=True)
    try:
        engine.synth("Ready.", {})            # warm-up, so the first real line isn't the slow one
    except Exception as exc:
        out({"ready": False, "error": f"warm-up failed: {type(exc).__name__}: {exc}"[:400]})
        return 1
    out({"ready": True, "engine": args.engine, "sr": engine.sr})
    for line in sys.stdin:
        try:
            request = json.loads(line)
        except ValueError:
            continue
        if request.get("op") == "quit":
            break
        rid = request.get("id")
        try:
            started = time.perf_counter()
            audio, sr = engine.synth(str(request.get("text", "")), request)
            path = os.path.join(args.outdir, f"{rid}.wav")
            sf.write(path, audio, sr)
            out({"id": rid, "path": path, "seconds": round(len(audio) / sr, 3),
                 "synth_s": round(time.perf_counter() - started, 3)})
        except Exception as exc:
            out({"id": rid, "error": f"{type(exc).__name__}: {exc}"[:400]})
    return 0


# ------------------------------------------------------------------ microphone
def normalise(text: str) -> str:
    return re.sub(r"[^a-z]+", " ", text.lower()).strip()


def match_word(text: str, words) -> str | None:
    """Exactly one of the words and nothing else (after removing punctuation)."""
    clean = normalise(text)
    return clean if clean in words else None


class Transcriber:
    def __init__(self, model: str, words):
        prompt = ", ".join(words)
        try:
            from faster_whisper import WhisperModel      # noqa
            self.kind = "faster-whisper"
            self.model = WhisperModel(model, compute_type="int8")
            self.run = lambda audio: " ".join(s.text for s in self.model.transcribe(
                audio, language="en", initial_prompt=prompt, beam_size=1, vad_filter=False)[0])
        except ImportError:
            import whisper                              # noqa
            self.kind = "whisper"
            self.model = whisper.load_model(model)
            self.run = lambda audio: self.model.transcribe(audio, language="en", initial_prompt=prompt,
                                                           fp16=False)["text"]


def serve_mic(args) -> int:
    words = tuple(w.strip().lower() for w in args.words.split(",") if w.strip())
    try:
        import numpy as np
        import sounddevice as sd
        transcriber = Transcriber(args.model, words)
    except Exception as exc:
        out({"ready": False, "error": f"{type(exc).__name__}: {exc}"[:400]})
        return 1
    rate, frame = 16000, 480                        # 30 ms frames
    muted = threading.Event()
    stopping = threading.Event()
    frames: queue.Queue = queue.Queue()

    def control():
        for line in sys.stdin:
            word = line.strip().lower()
            if word == "mute":
                muted.set()
            elif word == "unmute":
                muted.clear()
            elif word == "quit":
                break
        stopping.set()
    threading.Thread(target=control, daemon=True).start()

    def callback(indata, _frames, _time, _status):
        frames.put(indata[:, 0].copy())

    device = None if not args.device else (int(args.device) if args.device.isdigit() else args.device)
    stream = sd.InputStream(samplerate=rate, channels=1, dtype="float32", blocksize=frame,
                            device=device, callback=callback)
    stream.start()
    out({"ready": True, "transcriber": transcriber.kind})
    noise = 0.01
    speech: list = []
    silent_frames = 0
    while not stopping.is_set():
        try:
            chunk = frames.get(timeout=0.2)
        except queue.Empty:
            continue
        if muted.is_set():
            speech, silent_frames = [], 0          # echo handling: drop everything while speaking
            continue
        level = float(np.sqrt(np.mean(chunk ** 2)))
        if not speech:
            noise = 0.95 * noise + 0.05 * level
        loud = level > max(0.015, noise * 3)
        if loud:
            speech.append(chunk)
            silent_frames = 0
        elif speech:
            speech.append(chunk)
            silent_frames += 1
        too_long = len(speech) * frame / rate > 2.0
        if speech and (silent_frames * frame / rate >= 0.4 or too_long):
            audio = np.concatenate(speech)
            speech, silent_frames = [], 0
            if len(audio) / rate < 0.15 or too_long:
                continue
            try:
                word = match_word(transcriber.run(audio), words)
            except Exception as exc:
                err(f"transcription failed: {exc}")
                continue
            if word and not muted.is_set():
                out({"hear": word})
    stream.stop()
    return 0


def check() -> int:
    results = {}
    for name, module in (("kokoro", "kokoro"), ("chatterbox", "chatterbox.tts"), ("soundfile", "soundfile"),
                         ("sounddevice", "sounddevice"), ("faster-whisper", "faster_whisper"),
                         ("whisper", "whisper"), ("torch", "torch")):
        try:
            __import__(module)
            results[name] = "ok"
        except Exception as exc:
            results[name] = f"missing ({type(exc).__name__})"
    try:
        import torch
        results["cuda"] = bool(torch.cuda.is_available())
    except Exception:
        results["cuda"] = False
    out(results)
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    tts = sub.add_parser("tts")
    tts.add_argument("--engine", default="kokoro")
    tts.add_argument("--voice", default="bm_fable,bm_george")
    tts.add_argument("--reference", default="")
    tts.add_argument("--device", default="auto")
    tts.add_argument("--outdir", required=True)
    mic = sub.add_parser("mic")
    mic.add_argument("--model", default="small")
    mic.add_argument("--words", default="close,zero,hold")
    mic.add_argument("--device", default="")
    sub.add_parser("check")
    args = parser.parse_args(argv)
    if args.command == "tts":
        return serve_tts(args)
    if args.command == "mic":
        return serve_mic(args)
    return check()


if __name__ == "__main__":
    sys.exit(main())
