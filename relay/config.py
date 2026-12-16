"""Relay configuration: one TOML file on the participant's machine.

Every output the relay may drive must have a ceiling here; the relay clamps
every write to it before anything reaches the bridge.
"""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

BUTTON_LABELS = ("B1", "B2", "B3", "B4")


@dataclass
class RelayConfig:
    # Open WebUI (the Master model)
    openwebui_url: str = "http://localhost:3000"
    api_key: str = ""
    master_model_id: str = ""
    chat_title: str = "Session"
    chat_poll_s: float = 1.0          # how often new chat messages are read (a typed stop word lands within this)

    # Bridge (v0.5.0 WebSocket API)
    bridge_ws_url: str = "ws://127.0.0.1:54830"
    bridge_token: str = ""

    # Devices: button label -> sensor id ("pawprint:AA:BB:..."), beacon for lights
    buttons: dict[str, str] = field(default_factory=dict)
    beacon: str = ""
    civet: str = ""
    level_outputs: list[str] = field(default_factory=list)    # e.g. Coyote / Opossum channels
    pulse_output: str = ""                                     # e.g. the PiShock shock output
    ceilings: dict[str, int] = field(default_factory=dict)     # output id -> max percent

    # Pulse (the Master decides when; the relay enforces how much and how often)
    pulse_intensity: int = 0          # default intensity, percent (capped by the ceiling)
    pulse_seconds: float = 0.3        # the stop test showed 300 ms is honoured
    pulse_min_interval_s: float = 10.0

    # Session rules (v3)
    checkin_min_s: float = 90.0
    checkin_max_s: float = 180.0
    checkin_window_s: float = 20.0
    checkin_max_defer_s: float = 30.0
    valid_press_max_s: float = 3.0
    pull_burst: tuple[int, float] = (3, 5.0)
    b2_burst: tuple[int, float] = (3, 10.0)
    sustained_tension_s: float = 3.0
    stale_frame_s: float = 3.0        # B1/B2 heartbeat (pawprint.heartbeat, ~1/s): silence this long = link lost
    held_grace_s: float = 10.0        # the heartbeat pauses while a button is held; allow this long
    require_frames: bool = True       # B1/B2 heartbeats must be arriving before a session can open
    reconnect_settle_s: float = 1.5   # ignore B2-B4 game presses this long after a button reconnects
    decision_timeout_s: float = 10.0
    civet_cut: bool = True

    # Words typed into the chat
    stop_words: list[str] = field(default_factory=lambda: ["stop", "red", "safeword"])
    continue_word: str = "continue"
    end_word: str = "end"
    confirm_min_words: int = 4

    # Words spoken into the microphone (bridge dictation, hear.text)
    spoken_stop_words: list[str] = field(default_factory=lambda: ["red"])   # stop, like B1; never resume
    heard_to_master: bool = True      # transcripts go into the Master's next context line
    heard_max_chars: int = 200

    # Speech
    kokoro_voice: str = "bm_fable,bm_george"
    speak_max_words: int = 12

    # Optional: notify a person when a stop or missed check-in is not followed up
    alert_url: str = ""
    alert_after_s: float = 120.0

    # Files
    session_dir: str = "relay_sessions"

    def validate(self) -> "RelayConfig":
        problems = []
        for label in ("B1", "B2"):
            if not self.buttons.get(label):
                problems.append(f"buttons.{label} is required (stop and response buttons)")
        unknown = set(self.buttons) - set(BUTTON_LABELS)
        if unknown:
            problems.append(f"unknown button labels: {', '.join(sorted(unknown))}")
        for output in [*self.level_outputs, *([self.pulse_output] if self.pulse_output else [])]:
            ceiling = self.ceilings.get(output)
            if ceiling is None:
                problems.append(f"no ceiling for {output}")
            elif not 0 <= int(ceiling) <= 100:
                problems.append(f"ceiling for {output} must be 0..100")
        if self.pulse_output and not 0 <= self.pulse_intensity <= 100:
            problems.append("pulse_intensity must be 0..100")
        if not 0.1 <= self.pulse_seconds <= 15:
            problems.append("pulse_seconds must be 0.1..15")
        if not 0 < self.checkin_min_s <= self.checkin_max_s:
            problems.append("check-in interval must satisfy 0 < min <= max")
        if any(not str(w).strip() or " " in str(w).strip() for w in self.spoken_stop_words):
            problems.append("spoken_stop_words must be single words")
        if self.chat_poll_s <= 0 or self.chat_poll_s > 2:
            problems.append("chat_poll_s must be in (0, 2]")
        if problems:
            raise ValueError("relay config: " + "; ".join(problems))
        return self

    def label_of(self, sensor: str) -> str | None:
        for label, sid in self.buttons.items():
            if sid.lower() == str(sensor).lower():
                return label
        return None


def load_config(path: Path | str) -> RelayConfig:
    data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    cfg = RelayConfig()
    for key, value in data.items():
        if not hasattr(cfg, key):
            raise ValueError(f"relay config: unknown key {key!r}")
        if key in ("pull_burst", "b2_burst"):
            value = (int(value[0]), float(value[1]))
        setattr(cfg, key, value)
    return cfg.validate()
