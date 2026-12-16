"""The ``play`` section of settings.json.

Engines run in a separate Python environment (default ``G:\\AI\\piper``),
because their dependencies (PyTorch, Kokoro, Chatterbox, Whisper) don't
belong in the bridge's own build:

* ``kokoro``: Kokoro-82M, the approved voice blend. Neutral delivery; tones
  differ only by speed and volume.
* ``chatterbox``: Chatterbox (MIT), with an emotion "exaggeration" dial per
  tone, so scold, praise and tease actually sound different. Give it a short
  reference clip to keep a voice (``python -m pishock_bridge.play
  make-reference`` records the Kokoro blend for this).
* ``none``: no speech (cue sounds still play).
"""
from __future__ import annotations

from dataclasses import dataclass, field

ENGINES = ("kokoro", "chatterbox", "none")
TONES = ("scold", "praise", "command", "tease", "neutral")
# Tones the relay may send, mapped onto the table.
TONE_ALIASES = {"cold": "neutral", "flat": "neutral", "playful": "tease"}
CUES = ("checkin", "tick", "count")
WORDS = ("close", "zero", "hold")

DEFAULT_TONES = {
    #            speed (kokoro)  volume  exaggeration / cfg_weight (chatterbox)
    "scold":   {"speed": 1.15, "volume": 1.2, "exaggeration": 0.9, "cfg_weight": 0.3},
    "praise":  {"speed": 0.9,  "volume": 0.5, "exaggeration": 0.4, "cfg_weight": 0.5},
    "command": {"speed": 1.0,  "volume": 1.0, "exaggeration": 0.6, "cfg_weight": 0.45},
    "tease":   {"speed": 1.0,  "volume": 1.0, "exaggeration": 0.75, "cfg_weight": 0.35},
    "neutral": {"speed": 1.0,  "volume": 1.0, "exaggeration": 0.5, "cfg_weight": 0.5},
}
LIMITS = {"speed": (0.5, 2.0), "volume": (0.0, 2.0), "exaggeration": (0.0, 2.0), "cfg_weight": (0.0, 1.0)}


@dataclass
class PlayConfig:
    enabled: bool = False
    python: str = r"G:\AI\piper\Scripts\python.exe"
    engine: str = "kokoro"
    voice: str = "bm_fable,bm_george"            # kokoro voice or blend
    reference_wav: str = ""                       # chatterbox: voice reference clip
    torch_device: str = "auto"                    # auto | cuda | cpu
    speaker: str = ""                             # output device name or index; "" = system default
    mic_enabled: bool = False
    mic_device: str = ""
    whisper_model: str = "small"
    unmute_delay_s: float = 0.5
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
        if self.torch_device not in ("auto", "cuda", "cpu"):
            raise ValueError("play: torch_device must be auto, cuda or cpu")
        if not isinstance(self.enabled, bool) or not isinstance(self.mic_enabled, bool):
            raise ValueError("play: enabled and mic_enabled must be true or false")
        if not 0 <= float(self.unmute_delay_s) <= 5:
            raise ValueError("play: unmute_delay_s must be 0..5")
        for tone, params in self.tones.items():
            for key, (low, high) in LIMITS.items():
                if not low <= float(params.get(key, DEFAULT_TONES[tone][key])) <= high:
                    raise ValueError(f"play: {tone}.{key} must be {low}..{high}")
        return self

    def tone(self, name: str) -> tuple[str, dict]:
        name = TONE_ALIASES.get(str(name).lower(), str(name).lower())
        if name not in self.tones:
            name = "neutral"
        return name, self.tones[name]

    def as_dict(self) -> dict:
        return {k: getattr(self, k) for k in self.__dataclass_fields__}
