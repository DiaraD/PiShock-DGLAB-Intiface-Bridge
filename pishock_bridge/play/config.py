"""The ``play`` section of settings.json.

Engines run in a separate Python environment (made by the Voice page's
*Install voice*, or one of your own such as ``G:\\AI\\piper``), because their
dependencies (PyTorch, Chatterbox, Kokoro, Whisper) don't belong in the
bridge's own build:

* ``chatterbox``: Chatterbox (MIT) with an emotion dial per tone, so scold,
  praise and tease sound different. Each voice is a short reference clip it
  copies (the installer records the approved Kokoro blend as one).
* ``kokoro``: Kokoro-82M. Neutral delivery; tones differ by speed and volume.
* ``none``: no speech (cue sounds, metronome and microphone still work).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

ENGINES = ("chatterbox", "kokoro", "none")
TONES = ("scold", "praise", "command", "tease", "soft", "neutral")
# Tones the relay may send, mapped onto the table.
TONE_ALIASES = {"cold": "neutral", "flat": "neutral", "playful": "tease"}
CUES = ("checkin", "tick", "count", "stop")
WORDS = ("close", "zero", "hold")
OUTPUTS = ("speaker", "headphones")

DEFAULT_TONES = {
    #            speed (kokoro)  volume  exaggeration / cfg_weight (chatterbox)
    "scold":   {"speed": 1.15, "volume": 1.2, "exaggeration": 0.9, "cfg_weight": 0.3},
    "praise":  {"speed": 0.9,  "volume": 0.5, "exaggeration": 0.4, "cfg_weight": 0.5},
    "command": {"speed": 1.0,  "volume": 1.0, "exaggeration": 0.6, "cfg_weight": 0.45},
    "tease":   {"speed": 1.0,  "volume": 1.0, "exaggeration": 0.75, "cfg_weight": 0.35},
    "soft":    {"speed": 0.85, "volume": 0.6, "exaggeration": 0.35, "cfg_weight": 0.3},      # close and slow
    "neutral": {"speed": 1.0,  "volume": 1.0, "exaggeration": 0.5, "cfg_weight": 0.5},
}
LIMITS = {"speed": (0.5, 2.0), "volume": (0.0, 2.0), "exaggeration": (0.0, 2.0), "cfg_weight": (0.0, 1.0)}
# Which tone parameters change the sound an engine makes (volume is applied at playback).
ENGINE_PARAMS = {"kokoro": ("speed",), "chatterbox": ("exaggeration", "cfg_weight"), "none": ()}
# Settings the running audio can take over without reloading the voice model; any other change restarts it.
LIVE_KEYS = ("voice", "reference_wav", "voices", "default_voice", "output", "speaker", "mic_enabled", "mic_device",
             "unmute_delay_s", "takes", "take_choice", "bank_on_start", "tones")
VOICE_NAME = re.compile(r"^[A-Za-z0-9 _.-]{1,40}$")


@dataclass
class PlayConfig:
    enabled: bool = False
    engine: str = "kokoro"
    python: str = r"G:\AI\piper\Scripts\python.exe"   # speech environment (engine + Whisper)
    kokoro_python: str = ""                            # Kokoro's own environment, if separate
    hf_home: str = ""                                  # model folder ("" = Hugging Face default)
    offline: bool = False                              # never download (set after installing)
    voice: str = "bm_fable,bm_george"                  # kokoro voice or blend (the default voice)
    reference_wav: str = ""                            # chatterbox clip for the default voice
    voices: dict = field(default_factory=dict)         # name -> {"voice": ..., "reference_wav": ...}
    default_voice: str = ""
    torch_device: str = "auto"                         # auto | cuda | cpu
    min_free_vram_gb: float = 4.0                      # auto: use the GPU only with this much free
    speaker: str = ""                                  # output device name or index; "" = default
    output: str = "speaker"                            # speaker: mute the mic while playing; headphones: never
    mic_enabled: bool = False
    mic_device: str = ""                               # microphone name or index; "" = Windows default
    whisper_model: str = "small"
    whisper_device: str = "cpu"                        # cpu | cuda | auto
    language: str = "en"                               # "" = detect
    unmute_delay_s: float = 0.5
    cache_dir: str = ""                                # "" = next to the settings
    takes: int = 2                                     # recordings per prepared line
    take_choice: str = "best"                          # best: the best-scored take; vary: alternate
    bank_on_start: bool = True                         # prepare numbers and common lines in the background
    tones: dict = field(default_factory=lambda: {k: dict(v) for k, v in DEFAULT_TONES.items()})

    @classmethod
    def from_dict(cls, data: dict | None) -> "PlayConfig":
        data = dict(data or {})
        cfg = cls()
        for key, value in data.items():
            if key == "tones":
                continue
            if not hasattr(cfg, key):
                raise ValueError(f"play: unknown setting {key!r}")
            setattr(cfg, key, value)
        for tone, params in (data.get("tones") or {}).items():
            if tone not in TONES or not isinstance(params, dict):
                raise ValueError(f"play: unknown tone {tone!r}")
            cfg.tones[tone].update(params)
        return cfg.validate()

    def validate(self) -> "PlayConfig":
        if self.engine not in ENGINES:
            raise ValueError(f"play: engine must be one of {', '.join(ENGINES)}")
        if self.torch_device not in ("auto", "cuda", "cpu") or self.whisper_device not in ("auto", "cuda", "cpu"):
            raise ValueError("play: torch_device and whisper_device must be auto, cuda or cpu")
        if self.output not in OUTPUTS:
            raise ValueError("play: output must be speaker or headphones")
        for name in ("enabled", "mic_enabled", "offline", "bank_on_start"):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"play: {name} must be true or false")
        if not 0 <= float(self.unmute_delay_s) <= 5:
            raise ValueError("play: unmute_delay_s must be 0..5")
        if not 0 <= float(self.min_free_vram_gb) <= 80:
            raise ValueError("play: min_free_vram_gb must be 0..80")
        if self.take_choice not in ("best", "vary"):
            raise ValueError("play: take_choice must be best or vary")
        if not (isinstance(self.takes, int) and 1 <= self.takes <= 5):
            raise ValueError("play: takes must be 1..5")
        if not isinstance(self.voices, dict) or len(self.voices) > 20:
            raise ValueError("play: voices must be an object (at most 20)")
        for name, entry in self.voices.items():
            if not VOICE_NAME.match(str(name)) or not isinstance(entry, dict) \
                    or set(entry) - {"voice", "reference_wav"}:
                raise ValueError(f"play: voice {name!r} needs a short name and only voice / reference_wav")
        if self.default_voice and self.default_voice not in self.all_voices():
            raise ValueError(f"play: default_voice {self.default_voice!r} is not in voices")
        for tone, params in self.tones.items():
            for key, (low, high) in LIMITS.items():
                if not low <= float(params.get(key, DEFAULT_TONES[tone][key])) <= high:
                    raise ValueError(f"play: {tone}.{key} must be {low}..{high}")
        return self

    # ------------------------------------------------------------ helpers
    def tone(self, name: str) -> tuple[str, dict]:
        name = TONE_ALIASES.get(str(name).lower(), str(name).lower())
        if name not in self.tones:
            name = "neutral"
        return name, self.tones[name]

    def all_voices(self) -> dict:
        """name -> {"voice", "reference_wav"}; the top-level voice is "default" when none are listed."""
        if self.voices:
            return {name: {"voice": entry.get("voice", self.voice),
                           "reference_wav": entry.get("reference_wav", "")}
                    for name, entry in self.voices.items()}
        return {"default": {"voice": self.voice, "reference_wav": self.reference_wav}}

    def first_voice(self) -> str:
        voices = self.all_voices()
        return self.default_voice if self.default_voice in voices else next(iter(voices))

    def engine_python(self) -> str:
        return self.kokoro_python if self.engine == "kokoro" and self.kokoro_python else self.python

    def needs_restart(self, other: "PlayConfig") -> bool:
        return any(getattr(self, key) != getattr(other, key)
                   for key in self.__dataclass_fields__ if key not in LIVE_KEYS)

    def as_dict(self) -> dict:
        return {k: getattr(self, k) for k in self.__dataclass_fields__}
