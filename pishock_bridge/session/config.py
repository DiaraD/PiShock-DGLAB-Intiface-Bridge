"""Session settings: the ``session`` section of the bridge's settings.json.

No separate config file and no typed addresses: the Session page fills the
devices in from what the bridge already knows (remembered DG-LAB devices,
paired PawPrints, the civet, PiShock shockers). Every output a session may
drive is listed with its role and its ceiling; the session clamps every write
to that ceiling before anything reaches a device.

The Open WebUI API key is not stored here: it is kept with Windows DPAPI
(``credentials.store_secret("openwebui", ...)``), like the PiShock key.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

BUTTON_LABELS = ("B1", "B2", "B3", "B4")
ROLES = ("level", "pulse")
NAME = re.compile(r"^[a-z][a-z0-9-]{0,23}$")
MAX_PULSE_S = 15.0         # PiShock's longest single command


@dataclass
class OutputRole:
    id: str                    # bridge output id, e.g. "dglab:AA:..:A" or "pishock:12:34:shock"
    name: str                  # what the Master calls it, e.g. "estim-a", "vibe-a", "shock"
    role: str = "level"        # level: held at a level; pulse: zaps only
    ceiling: int = 0           # percent; the session never goes above it (for a pulse output: the max strength)
    max_seconds: float = 1.0   # pulse outputs: the longest zap the Master may give (Diara sets it)
    gap_s: float = 10.0        # pulse outputs: at least this long between two zaps (0 = no gap)

    def validate(self) -> list[str]:
        problems = []
        if not NAME.match(self.name):
            problems.append(f"output name {self.name!r}: lowercase letters, digits and dashes")
        if self.role not in ROLES:
            problems.append(f"{self.name}: role must be level or pulse")
        if not 0 <= int(self.ceiling) <= 100:
            problems.append(f"{self.name}: ceiling must be 0..100")
        if not 0.1 <= float(self.max_seconds) <= MAX_PULSE_S:
            problems.append(f"{self.name}: max length must be 0.1..{MAX_PULSE_S:g} s")
        if not 0 <= float(self.gap_s) <= 600:
            problems.append(f"{self.name}: gap must be 0..600 s")
        return problems


@dataclass
class SessionConfig:
    # Open WebUI (the Master model)
    openwebui_url: str = "http://127.0.0.1:3000"
    api_key: str = ""                 # filled in from DPAPI at start; never saved in settings.json
    master_model_id: str = ""
    chat_title: str = "Session"       # set to the start date when a session starts
    folder: str = "sessions"          # the Open WebUI folder every session chat goes into
    chat_poll_s: float = 1.0          # how often new chat messages are read (a typed stop word lands within this)
    template: str = "hosted"          # the Master hosts every game (the 30-minute template is gone)
    session_minutes: float = 30.0     # Diara's choice per session; 0 = no time limit

    # Devices
    buttons: dict[str, str] = field(default_factory=dict)      # B1..B4 -> sensor id
    beacon: str = ""                                           # B6: the light
    civet: str = ""
    outputs: list[OutputRole] = field(default_factory=list)

    # Pulse (the Master decides when, how strong and how long; each pulse output has Diara's limits)
    pulse_intensity: int = 10         # strength when the Master names none (capped by the output's max)
    pulse_seconds: float = 0.3        # length when the Master names none (capped by the output's max length)
    pulse_min_interval_s: float = 10.0   # the gap a pulse output starts with (each output has its own after)

    # Debt and good-boy points (the Master decides how much; the bridge keeps the count across sessions)
    debt_threshold: int = 5           # debt at or above this: punishment is available (the Master opens it)
    points_threshold: int = 10        # points at or above this: a praise round opens by itself
    master_silent_note_s: float = 300.0   # no reply from the Master this long: say so in the log (no default acts)

    # E-stim patterns: the standard library plus every audio file in this folder ("" = the bridge's own folder)
    wav_folder: str = ""

    # Rules
    checkin_min_s: float = 90.0
    checkin_max_s: float = 180.0
    checkin_window_s: float = 20.0
    checkin_max_defer_s: float = 30.0
    truth_window_s: float = 15.0      # ask: how long the participant has to answer before a check-in replaces it
    valid_press_max_s: float = 3.0
    pull_burst: tuple[int, float] = (3, 5.0)
    b2_burst: tuple[int, float] = (0, 10.0)   # off (Diara, 2026-12-19): B2 is play; B1 stops or pauses
    scheduled_checkins: bool = False   # off (Diara, 2026-12-19): no bridge check-ins and no missed-check-in stop;
                                       # the Master's yes/no questions are the check-ins
    b1_double_s: float = 1.0           # B1 twice within this: the stop becomes a pause (lighter resume)
    title_cards: bool = True           # every game first shows and speaks its rules and waits for B2 ready
    title_ready_line: str = "Press two when ready."
    mic_ok_line: str = "Microphone OK. Press two to begin."
    mic_not_ok_line: str = "Microphone not confirmed. Answers on button two."
    after_game_grace_s: float = 4.0
    line_lead_s: float = 0.8           # a game started with a spoken line waits for the line: this ...
    line_seconds_per_word: float = 0.42  # ... plus this per word    # after a game ends, B2 presses don't count toward a burst this long
    sustained_tension_s: float = 3.0
    stale_frame_s: float = 3.0        # B1/B2 heartbeat (~1/s): silence this long = link lost
    default_prelude: str = "Diara. Press Button 2."   # before each check-in, until the Master sets its own
    min_confidence: float = 0.4       # heard speech below this is too unsure to act on (the safeword always counts)
    held_grace_s: float = 120.0       # the heartbeat pauses while a button is held (HOLD tasks, long presses);
                                      # a real loss still stops at once via the Bluetooth disconnect
    require_frames: bool = True       # B1/B2 heartbeats must be arriving before a session can open
    reconnect_settle_s: float = 1.5   # ignore B2-B4 game presses this long after a button reconnects
    decision_timeout_s: float = 10.0
    master_max_tokens: int = 1500     # the Master's longest answer (thinking counts); the model stops there
    display: str = "auto"             # Session Display: auto | window | off | 1, 2, ... (full screen on that screen)
    master_thinking: bool = False     # let the Master think before answering (slow; off: asks the server not to)
    update_every_s: float = 10.0      # also send the Master what happened when it has been quiet this long (0 = off)
    civet_cut: bool = True

    # Words typed into the chat
    stop_words: list[str] = field(default_factory=lambda: ["stop", "red", "safeword"])
    continue_word: str = "continue"
    end_word: str = "end"
    confirm_min_words: int = 3         # Diara, 2026-12-20: "everything good continue" must resume

    # Words spoken into the microphone (hear.text)
    spoken_stop_words: list[str] = field(default_factory=lambda: ["red"])   # stop, like B1; never resume
    heard_to_master: bool = True
    heard_max_chars: int = 200

    # Speech: the Master's lines and the bridge's own out-of-character lines
    silent_replies_note: int = 3       # this many replies in a row with nothing to say aloud: tell the Master
    speak_max_words: int = 20          # longer speak lines are only shown (tts is always spoken)
    prepare_max: int = 8               # prepare: lines made per reply (each costs the voice model time)
    checkin_line: str = "Check-in. Press two."   # the bridge's own words at every check-in, after the prelude
    yesno_line: str = "One press yes, two presses no."          # after every ask:yesno question
    yesno_unclear_line: str = "Unclear. One press yes, two presses no."
    yesno_gap_s: float = 1.5           # after a press, wait this long for another before reading the answer
    card_ready_line: str = "Press two when ready."               # after a card's text (and its rule)
    card_ready_s: float = 30.0         # a card waits this long for B2 "ready", then starts anyway
    card_max_words: int = 30           # a card's text is spoken up to this many words, else only shown
    card_max_s: float = 300.0          # an unmeasured card stands at most this long without a judge:
    card_defer_s: float = 160.0        # check-ins wait for a card's ready and check up to this long
    mic_silent_s: float = 5.0          # no microphone readings this long: the microphone is not confirmed
    ooc_stop_line: str = "Stopped. Everything is off. Are you with me?"
    ooc_pause_line: str = "Pause. Everything is off. Hold two to go on."
    pause_hold_s: float = 2.0          # B2 held this long while paused: resume (Diara, 2026-12-19)
    pause_voice_window_s: float = 30.0  # a spoken "continue" and a B2 press within this of each other: resume

    # Filled in when a session starts (never saved)
    kinds: dict = field(default_factory=dict)        # output id -> "coyote" | "opossum" | "pishock"
    patterns: dict = field(default_factory=dict)     # "coyote"/"opossum" -> [names]; "audio" -> {name: path}

    # Unused inside the bridge (kept so the state machine stays the same)
    alert_url: str = ""
    alert_after_s: float = 120.0
    session_dir: str = ""

    # ------------------------------------------------------------ derived
    @property
    def level_outputs(self) -> list[str]:
        return [o.id for o in self.outputs if o.role == "level"]

    @property
    def pulse_output(self) -> str:
        return next((o.id for o in self.outputs if o.role == "pulse" and o.ceiling > 0), "")

    @property
    def pulse_outputs(self) -> list["OutputRole"]:
        return [o for o in self.outputs if o.role == "pulse" and o.ceiling > 0]

    def output(self, output_id: str) -> "OutputRole | None":
        return next((o for o in self.outputs if o.id == output_id), None)

    def pulse_named(self, name: str) -> list[str]:
        """Pulse outputs matching a name the Master used: exact ("shock") or a group ("estim")."""
        name = name.lower()
        exact = [o.id for o in self.pulse_outputs if o.name == name]
        return exact or [o.id for o in self.pulse_outputs if o.name.split("-")[0] == name]

    def any_named(self, name: str) -> list[str]:
        """Any output (level or pulse) matching a name or group."""
        name = name.lower()
        exact = [o.id for o in self.outputs if o.name == name]
        return exact or [o.id for o in self.outputs if o.name.split("-")[0] == name]

    @property
    def ceilings(self) -> dict[str, int]:
        return {o.id: int(o.ceiling) for o in self.outputs}

    def output_name(self, output_id: str) -> str:
        return next((o.name for o in self.outputs if o.id == output_id), output_id)

    def outputs_named(self, name: str) -> list[str]:
        """Level outputs matching a name the Master used: exact ("estim-a") or a group ("estim")."""
        name = name.lower()
        exact = [o.id for o in self.outputs if o.role == "level" and o.name == name]
        return exact or [o.id for o in self.outputs if o.role == "level" and o.name.split("-")[0] == name]

    def validate(self) -> "SessionConfig":
        problems = []
        for label in ("B1", "B2"):
            if not self.buttons.get(label):
                problems.append(f"{label} is not assigned (stop and response buttons)")
        unknown = set(self.buttons) - set(BUTTON_LABELS)
        if unknown:
            problems.append(f"unknown button labels: {', '.join(sorted(unknown))}")
        used = [s for s in self.buttons.values() if s]
        if len(used) != len(set(used)):
            problems.append("one button is assigned twice")
        names = [o.name for o in self.outputs]
        if len(names) != len(set(names)):
            problems.append("two outputs have the same name")
        for output in self.outputs:
            problems += output.validate()
        if not 0 <= self.pulse_intensity <= 100:
            problems.append("pulse_intensity must be 0..100")
        if not 0.1 <= self.pulse_seconds <= 15:
            problems.append("pulse_seconds must be 0.1..15")
        if not 0 <= float(self.session_minutes) <= 1440:
            problems.append("session_minutes must be 0..1440 (0 = no limit)")
        if not 1 <= int(self.debt_threshold) <= 1000 or not 1 <= int(self.points_threshold) <= 1000:
            problems.append("the debt and points thresholds must be 1..1000")
        if not 0 < self.checkin_min_s <= self.checkin_max_s:
            problems.append("check-in interval must satisfy 0 < min <= max")
        if not (self.display in ("auto", "window", "off") or (str(self.display).isdigit() and 1 <= int(self.display) <= 9)):
            problems.append("display must be auto, window, off or a screen number")
        if not 10 <= float(self.truth_window_s) <= 120:
            problems.append("truth_window_s must be 10..120")
        if any(not str(w).strip() or " " in str(w).strip() for w in self.spoken_stop_words):
            problems.append("spoken_stop_words must be single words")
        if self.chat_poll_s <= 0 or self.chat_poll_s > 2:
            problems.append("chat_poll_s must be in (0, 2]")
        if not 128 <= int(self.master_max_tokens) <= 16384:
            problems.append("master_max_tokens must be 128..16384")
        if problems:
            raise ValueError("Session: " + "; ".join(problems))
        return self

    def label_of(self, sensor: str) -> str | None:
        for label, sid in self.buttons.items():
            if sid and sid.lower() == str(sensor).lower():
                return label
        return None

    # ------------------------------------------------------------ settings.json
    SAVED = ("openwebui_url", "master_model_id", "folder", "template", "buttons", "beacon", "civet",
             "pulse_intensity", "pulse_min_interval_s", "pulse_seconds", "session_minutes", "debt_threshold",
             "points_threshold", "wav_folder", "checkin_min_s", "checkin_max_s", "update_every_s",
             "truth_window_s", "spoken_stop_words", "heard_to_master", "civet_cut", "master_max_tokens", "master_thinking", "display",
             "default_prelude")

    @classmethod
    def from_settings(cls, data: dict | None) -> "SessionConfig":
        data = dict(data or {})
        cfg = cls()
        for key in cls.SAVED:
            if key in data:
                setattr(cfg, key, data[key])
        cfg.buttons = {k: v for k, v in dict(cfg.buttons or {}).items() if v}
        if cfg.template == "thirty-minutes":   # gone (Diara, 2026-12-20): the Master hosts every game
            cfg.template = "hosted"
        gap = float(data.get("pulse_min_interval_s", cls.pulse_min_interval_s))
        cfg.outputs = [OutputRole(id=o["id"], name=o["name"], role=o.get("role", "level"),
                                  ceiling=int(o.get("ceiling", 0)),
                                  max_seconds=float(o.get("max_seconds", 1.0)),
                                  gap_s=float(o.get("gap_s", gap)))
                       for o in data.get("outputs", []) if o.get("use", True)]
        return cfg

    def to_settings(self) -> dict:
        data = {key: getattr(self, key) for key in self.SAVED}
        data["outputs"] = [{"id": o.id, "name": o.name, "role": o.role, "ceiling": o.ceiling,
                            "max_seconds": o.max_seconds, "gap_s": o.gap_s, "use": True}
                           for o in self.outputs]
        return data
