"""Speech worker: runs inside the speech environment (made by the installer, or e.g. G:\\AI\\piper).

Standalone on purpose: it imports nothing from the bridge, so the bridge's
own build needs no PyTorch. The bridge starts it as a subprocess and talks
JSON lines over stdin/stdout. Diagnostics go to stderr.

    python worker.py tts --engine chatterbox --reference voice.wav --outdir DIR [--device auto --min-free-gb 4]
        first line:  {"ready": true, "engine": "...", "device": "cuda", "vram_gb": 3.1} or {"ready": false, "error": "..."}
        request:     {"id": 1, "text": "...", "speed": 1.0, "exaggeration": 0.5, "cfg_weight": 0.5,
                      "voice": "bm_fable,bm_george", "reference": "voice.wav"}
        reply:       {"id": 1, "path": "DIR/1.wav", "seconds": 1.8} or {"id": 1, "error": "..."}

    python worker.py mic --model small --compute cpu --language en --words close,zero,hold [--device NAME]
        first line:  {"ready": true} or {"ready": false, "error": "..."}
        output:      {"level": -42.5}                      about 10 per second
                     {"text": "...", "seconds": 1.2, "confidence": 0.81, "word": "close"?}
        stdin:       mute | unmute | quit

    python worker.py download --engine chatterbox --whisper small    fetch the models (installer)
    python worker.py check                                           which packages import here
"""
from __future__ import annotations

import argparse
import json
import math
import os
import queue
import re
import sys
import threading
import time


_PROTOCOL = None          # the real stdout, kept for the JSON lines only (see protect_stdout)


def protect_stdout() -> None:
    """Keep stdout for the JSON lines. Libraries print there too (Kokoro prints a plain
    "WARNING: Defaulting repo_id ..." line; pip run by spaCy prints its progress), and the bridge
    would read such a line as a broken answer. Everything else printed from here on, also by
    child processes, goes to stderr."""
    global _PROTOCOL
    if _PROTOCOL is not None or sys.stderr is None:
        return
    try:
        sys.stdout.flush()
        fd = os.dup(1)
        os.dup2(2, 1)
        _PROTOCOL = os.fdopen(fd, "w", encoding="utf-8", newline="\n")
    except (OSError, ValueError, AttributeError):
        return
    sys.stdout = sys.stderr


def out(obj) -> None:
    stream = _PROTOCOL or sys.stdout
    stream.write(json.dumps(obj) + "\n")
    stream.flush()


def err(text: str) -> None:
    sys.stderr.write(text + "\n")
    sys.stderr.flush()


def patch_watermarker() -> None:
    """Chatterbox stamps an inaudible watermark with resemble-perth, whose model needs pkg_resources.
    setuptools 81+ no longer has it, and perth then sets its watermarker to None, which makes
    Chatterbox fail with "'NoneType' object is not callable". Fall back to perth's no-op watermarker."""
    try:
        import perth
        if getattr(perth, "PerthImplicitWatermarker", None) is None and hasattr(perth, "DummyWatermarker"):
            perth.PerthImplicitWatermarker = perth.DummyWatermarker
            err("perth watermarker unavailable (no pkg_resources); using its no-op watermarker")
    except Exception:
        pass


# ------------------------------------------------------------------ device choice
def pick_device(wanted: str, min_free_gb: float) -> tuple[str, str]:
    """(device, note). auto uses the GPU only when enough graphics memory is free right now."""
    if wanted == "cpu":
        return "cpu", ""
    try:
        import torch
        if not torch.cuda.is_available():
            return "cpu", "no CUDA GPU" if wanted == "auto" else "CUDA not available; using the CPU"
        if wanted == "cuda":
            return "cuda", ""
        free, _total = torch.cuda.mem_get_info()
        free_gb = free / 1e9
        if free_gb < min_free_gb:
            return "cpu", f"only {free_gb:.1f} GB graphics memory free (needs {min_free_gb:g})"
        return "cuda", ""
    except Exception as exc:
        return "cpu", f"GPU check failed: {exc}"


def vram_used_gb() -> float | None:
    try:
        import torch
        if torch.cuda.is_available():
            return round(torch.cuda.max_memory_allocated() / 1e9, 2)
    except Exception:
        pass
    return None


def is_oom(exc: BaseException) -> bool:
    return "out of memory" in str(exc).lower() or type(exc).__name__ == "OutOfMemoryError"


# ------------------------------------------------------------------ TTS engines
KOKORO_REPO = "hexgrad/Kokoro-82M"


class KokoroEngine:
    def __init__(self, voice: str, device: str):
        from kokoro import KPipeline                     # noqa: imported in the speech environment
        self.KPipeline = KPipeline
        self.device = device
        self.pipelines = {}
        self.default_voice = voice
        self.sr = 24000
        self._pipeline(voice)

    def _pipeline(self, voice: str):
        lang = (voice.split(",")[0].strip()[:1] or "a")   # bm_... -> "b" (British English)
        if lang not in self.pipelines:
            # repo_id given, so Kokoro doesn't print its "Defaulting repo_id" warning; older versions lack the keywords.
            for extra in ({"repo_id": KOKORO_REPO, "device": self.device}, {"device": self.device}, {}):
                try:
                    self.pipelines[lang] = self.KPipeline(lang_code=lang, **extra)
                    break
                except TypeError:
                    if not extra:
                        raise
        return self.pipelines[lang]

    def synth(self, text: str, params: dict):
        import numpy as np
        voice = params.get("voice") or self.default_voice
        chunks = []
        for _graphemes, _phonemes, audio in self._pipeline(voice)(text, voice=voice,
                                                                  speed=float(params.get("speed", 1.0))):
            if audio is not None:
                chunks.append(audio.detach().cpu().numpy() if hasattr(audio, "detach") else np.asarray(audio))
        if not chunks:
            raise RuntimeError("Kokoro produced no audio")
        return np.concatenate(chunks).astype("float32"), self.sr


class ChatterboxEngine:
    def __init__(self, reference: str, device: str):
        patch_watermarker()
        from chatterbox.tts import ChatterboxTTS         # noqa: imported in the speech environment
        self.ChatterboxTTS = ChatterboxTTS
        self.default_reference = reference or ""
        self._load(device)

    def _load(self, device: str):
        self.model = self.ChatterboxTTS.from_pretrained(device=device)
        self.builtin = getattr(self.model, "conds", None)
        self.sr = int(self.model.sr)
        self.device = device
        self.current = None                              # reference the model is conditioned on now

    def to_cpu(self):
        try:
            import torch
            del self.model
            torch.cuda.empty_cache()
        except Exception:
            pass
        self._load("cpu")

    def synth(self, text: str, params: dict):
        reference = params.get("reference", self.default_reference) or ""
        kwargs = {"exaggeration": float(params.get("exaggeration", 0.5)),
                  "cfg_weight": float(params.get("cfg_weight", 0.5))}
        if reference != self.current:
            if reference:
                kwargs["audio_prompt_path"] = reference   # re-conditions the model on this voice
            elif self.builtin is not None:
                self.model.conds = self.builtin
        wav = self.model.generate(text, **kwargs)
        self.current = reference
        audio = wav.squeeze().detach().cpu().numpy() if hasattr(wav, "detach") else wav
        return audio.astype("float32"), self.sr


def make_engine(name: str, voice: str, reference: str, device: str):
    if name == "kokoro":
        return KokoroEngine(voice, device)
    if name == "chatterbox":
        return ChatterboxEngine(reference, device)
    raise ValueError(f"unknown engine {name}")


def serve_tts(args) -> int:
    device, note = pick_device(args.device, args.min_free_gb)
    try:
        import soundfile as sf
        try:
            engine = make_engine(args.engine, args.voice, args.reference, device)
            engine.synth("Ready.", {})                # warm-up, so the first real line isn't the slow one
        except Exception as exc:
            if device != "cuda" or not is_oom(exc):
                raise
            device, note = "cpu", "not enough graphics memory; using the CPU"
            engine = make_engine(args.engine, args.voice, args.reference, device)
            engine.synth("Ready.", {})
    except Exception as exc:
        import traceback
        traceback.print_exc()
        out({"ready": False, "error": f"{type(exc).__name__}: {exc}"[:400]})
        return 1
    os.makedirs(args.outdir, exist_ok=True)
    out({"ready": True, "engine": args.engine, "sr": engine.sr, "device": device,
         "vram_gb": vram_used_gb() if device == "cuda" else None, "note": note})
    for line in sys.stdin:
        try:
            request = json.loads(line)
        except ValueError:
            continue
        if request.get("op") == "quit":
            break
        rid = request.get("id")
        reply_extra = {}
        try:
            started = time.perf_counter()
            try:
                audio, sr = engine.synth(str(request.get("text", "")), request)
            except Exception as exc:
                if device != "cuda" or not is_oom(exc) or not hasattr(engine, "to_cpu"):
                    raise
                engine.to_cpu()                       # the GPU filled up (e.g. the language model grew)
                device = "cpu"
                reply_extra = {"device": "cpu", "note": "graphics memory ran out; moved to the CPU"}
                audio, sr = engine.synth(str(request.get("text", "")), request)
            path = os.path.join(args.outdir, f"{rid}.wav")
            sf.write(path, audio, sr)
            out({"id": rid, "path": path, "seconds": round(len(audio) / sr, 3),
                 "synth_s": round(time.perf_counter() - started, 3), **reply_extra})
        except Exception as exc:
            out({"id": rid, "error": f"{type(exc).__name__}: {exc}"[:400], **reply_extra})
    return 0


# ------------------------------------------------------------------ microphone
# Whisper writes these when there is no speech (noise, breathing, music).
HALLUCINATIONS = {
    "thank you for watching", "thanks for watching", "thank you for watching this video",
    "please subscribe", "subscribe to my channel", "like and subscribe", "see you next time",
    "subtitles by the amara org community", "subtitles by", "transcribed by", "you", "bye", "so",
    "music", "applause", "silence", "the end",
}


def normalise(text: str) -> str:
    return re.sub(r"[^a-z']+", " ", text.lower()).replace("'", "").strip()


def match_word(text: str, words) -> str | None:
    """Exactly one of the words and nothing else (after removing punctuation)."""
    clean = normalise(text)
    return clean if clean in words else None


def keep_segment(text: str, no_speech: float, avg_logprob: float, compression: float) -> bool:
    """Drop what Whisper invents from non-speech."""
    clean = normalise(text)
    if not clean or clean in HALLUCINATIONS:
        return False
    if compression > 2.4:                       # repetitive output: a loop, not speech
        return False
    if no_speech > 0.6 and avg_logprob < -0.8:
        return False
    if avg_logprob < -1.2:
        return False
    return True


class Transcriber:
    def __init__(self, model: str, compute: str, language: str, words):
        self.language = language or None
        self.hotwords = " ".join(words)
        try:
            from faster_whisper import WhisperModel      # noqa
            self.kind = "faster-whisper"
            device = "cuda" if compute == "cuda" else "cpu"
            if compute == "auto":
                try:
                    import ctranslate2
                    device = "cuda" if ctranslate2.get_cuda_device_count() else "cpu"
                except Exception:
                    device = "cpu"
            self.model = WhisperModel(model, device=device, compute_type="int8" if device == "cpu" else "float16")
            self.device = device
        except ImportError:
            import whisper                              # noqa
            self.kind = "whisper"
            self.model = whisper.load_model(model)
            self.device = "?"

    def run(self, audio) -> list[tuple[str, float, float, float]]:
        """[(text, no_speech_prob, avg_logprob, compression_ratio)]"""
        if self.kind == "faster-whisper":
            kwargs = dict(language=self.language, beam_size=1, vad_filter=True,
                          condition_on_previous_text=False, without_timestamps=True)
            try:
                segments, _info = self.model.transcribe(audio, hotwords=self.hotwords, **kwargs)
            except TypeError:                            # older faster-whisper without hotwords
                segments, _info = self.model.transcribe(audio, **kwargs)
            return [(s.text, s.no_speech_prob, s.avg_logprob, s.compression_ratio) for s in segments]
        result = self.model.transcribe(audio, language=self.language, fp16=False,
                                       condition_on_previous_text=False)
        return [(s["text"], s["no_speech_prob"], s["avg_logprob"], s["compression_ratio"])
                for s in result["segments"]]


class Endpointer:
    """Cuts the microphone stream into utterances by loudness, with a noise floor that adapts."""

    def __init__(self, rate=16000, frame=480, pre_roll_s=0.3, end_silence_s=0.7, max_s=15.0):
        self.rate, self.frame = rate, frame
        self.pre_roll = max(1, int(pre_roll_s * rate / frame))
        self.end_frames = max(1, int(end_silence_s * rate / frame))
        self.max_frames = int(max_s * rate / frame)
        self.noise_db = -60.0
        self.reset()

    def reset(self):
        self.recent, self.speech, self.loud_run, self.silent = [], [], 0, 0

    def push(self, chunk, db: float):
        """Feed one frame; returns a finished utterance (list of frames) or None."""
        threshold = max(-48.0, self.noise_db + 12.0)
        loud = db > threshold
        if not self.speech:
            if not loud:
                self.noise_db = 0.97 * self.noise_db + 0.03 * db
            self.recent = (self.recent + [chunk])[-self.pre_roll:]
            self.loud_run = self.loud_run + 1 if loud else 0
            if self.loud_run >= 3:                       # 90 ms of sound starts an utterance
                self.speech = list(self.recent)
                self.recent, self.silent = [], 0
            return None
        self.speech.append(chunk)
        self.silent = 0 if loud else self.silent + 1
        if self.silent >= self.end_frames or len(self.speech) >= self.max_frames:
            done, self.speech = self.speech, []
            self.loud_run = self.silent = 0
            return done
        return None


def level_db(chunk) -> float:
    import numpy as np
    rms = float(np.sqrt(np.mean(np.square(chunk)))) if len(chunk) else 0.0
    return round(20 * math.log10(max(rms, 1e-6)), 1)


def serve_mic(args) -> int:
    words = tuple(w.strip().lower() for w in args.words.split(",") if w.strip())
    try:
        import numpy as np
        import sounddevice as sd
        transcriber = Transcriber(args.model, args.compute, args.language, words)
    except Exception as exc:
        out({"ready": False, "error": f"{type(exc).__name__}: {exc}"[:400]})
        return 1
    rate, frame = 16000, 480                        # 30 ms frames
    muted = threading.Event()
    stopping = threading.Event()
    frames: queue.Queue = queue.Queue()
    utterances: queue.Queue = queue.Queue()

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
        utterances.put(None)

    def transcribe():
        while True:
            item = utterances.get()
            if item is None:
                return
            audio = np.concatenate(item)
            try:
                segments = transcriber.run(audio)
            except Exception as exc:
                err(f"transcription failed: {exc}")
                continue
            kept = [s for s in segments if keep_segment(*s)]
            if not kept or muted.is_set():
                continue
            text = " ".join(s[0].strip() for s in kept).strip()
            confidence = round(math.exp(sum(s[2] for s in kept) / len(kept)), 2)
            message = {"text": text, "seconds": round(len(audio) / rate, 2), "confidence": confidence}
            word = match_word(text, words)
            if word:
                message["word"] = word
            out(message)

    threading.Thread(target=control, daemon=True).start()
    threading.Thread(target=transcribe, daemon=True).start()

    def callback(indata, _frames, _time, _status):
        frames.put(indata[:, 0].copy())

    device = None if not args.device else (int(args.device) if args.device.isdigit() else args.device)
    try:
        stream = sd.InputStream(samplerate=rate, channels=1, dtype="float32", blocksize=frame,
                                device=device, callback=callback)
        stream.start()
    except Exception as exc:
        out({"ready": False, "error": f"microphone: {type(exc).__name__}: {exc}"[:400]})
        return 1
    try:
        input_name = str(sd.query_devices(stream.device)["name"])
    except Exception:
        input_name = ""
    out({"ready": True, "transcriber": transcriber.kind, "device": transcriber.device, "input": input_name})
    endpoint = Endpointer(rate, frame)
    level_every = max(1, int(0.1 * rate / frame))
    count, peak = 0, -120.0
    while not stopping.is_set():
        try:
            chunk = frames.get(timeout=0.2)
        except queue.Empty:
            continue
        db = level_db(chunk)
        peak = max(peak, db)
        count += 1
        if count % level_every == 0:
            out({"level": peak})
            peak = -120.0
        if muted.is_set():
            endpoint.reset()                         # echo handling: drop everything while the bridge plays
            continue
        done = endpoint.push(chunk, db)
        if done is not None and len(done) * frame / rate >= 0.25:
            utterances.put(done)
    stream.stop()
    return 0


# ------------------------------------------------------------------ setup helpers
def download(args) -> int:
    """Fetch the models so sessions can run offline afterwards."""
    result = {}
    try:
        if args.engine == "chatterbox":
            patch_watermarker()
            from chatterbox.tts import ChatterboxTTS     # noqa
            ChatterboxTTS.from_pretrained(device="cpu")
        elif args.engine == "kokoro":
            KokoroEngine(args.voice, "cpu").synth("Ready.", {"voice": args.voice})
        result[args.engine] = "ok"
        if args.whisper:
            from faster_whisper import WhisperModel      # noqa
            WhisperModel(args.whisper, device="cpu", compute_type="int8")
            result["whisper"] = "ok"
    except Exception as exc:
        import traceback
        traceback.print_exc()                          # shown in the install log
        out({"ok": False, "error": f"{type(exc).__name__}: {exc}"[:400], **result})
        return 1
    out({"ok": True, **result})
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
        if results["cuda"]:
            free, total = torch.cuda.mem_get_info()
            results["gpu"] = torch.cuda.get_device_name(0)
            results["vram_free_gb"] = round(free / 1e9, 1)
            results["vram_total_gb"] = round(total / 1e9, 1)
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
    tts.add_argument("--min-free-gb", type=float, default=4.0)
    tts.add_argument("--outdir", required=True)
    mic = sub.add_parser("mic")
    mic.add_argument("--model", default="small")
    mic.add_argument("--compute", default="cpu")
    mic.add_argument("--language", default="en")
    mic.add_argument("--words", default="close,zero,hold")
    mic.add_argument("--device", default="")
    dl = sub.add_parser("download")
    dl.add_argument("--engine", default="chatterbox")
    dl.add_argument("--voice", default="bm_fable,bm_george")
    dl.add_argument("--whisper", default="")
    sub.add_parser("check")
    sub.add_parser("devices")
    args = parser.parse_args(argv)
    protect_stdout()
    if args.command == "tts":
        return serve_tts(args)
    if args.command == "mic":
        return serve_mic(args)
    if args.command == "download":
        return download(args)
    if args.command == "devices":
        return devices()
    return check()


def devices() -> int:
    """The sound devices as Windows has them NOW (a fresh process reads the list anew, so a headset switched
    on after the bridge started shows up)."""
    try:
        import sounddevice as sd
        found = {"devices": [dict(name=str(d.get("name", "")), hostapi=int(d.get("hostapi", 0)),
                                  max_input_channels=int(d.get("max_input_channels", 0)),
                                  max_output_channels=int(d.get("max_output_channels", 0)))
                             for d in sd.query_devices()],
                 "hostapis": [str(h.get("name", "")) for h in sd.query_hostapis()],
                 "default_input": int(sd.query_devices(kind="input")["hostapi"]),
                 "default_output": int(sd.query_devices(kind="output")["hostapi"])}
        out({"ok": True, **found})
        return 0
    except Exception as exc:
        out({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return 1


if __name__ == "__main__":
    sys.exit(main())
