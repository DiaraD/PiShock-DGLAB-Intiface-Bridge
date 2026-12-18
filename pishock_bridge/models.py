"""Runtime models and persistable, non-secret settings."""
from __future__ import annotations
from dataclasses import dataclass, field, asdict
import json
import os
from pathlib import Path

MAX_DURATION_MS = 15_000  # PiShock's per-command maximum

# Lovense models Intiface knows as exactly one 0-20 vibrator (Buttplug device
# config). Any of them works for these virtual devices; only the name differs.
LOVENSE_MODELS = {"Z": "Hush", "S": "Lush", "W": "Domi", "L": "Ambi", "X": "Ferri",
                  "R": "Diamo", "T": "Calor", "Q": "Tenera", "V": "Mission", "ED": "Gush"}

MODES = ("vibration", "beep", "shock")


def config_directory() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home() / ".config")
    return Path(base) / "PiShockIntifaceBridge"


@dataclass
class Shocker:
    client_id: int
    shocker_id: int
    name: str
    hub_name: str = "PiShock"
    paused: bool = False

    @property
    def uid(self) -> str:
        return f"{self.client_id}:{self.shocker_id}"

    @staticmethod
    def from_dict(obj: dict) -> "Shocker":
        c, s = int(obj["client_id"]), int(obj["shocker_id"])
        if c <= 0 or s <= 0:
            raise ValueError("Device IDs must be positive")
        return Shocker(c, s, str(obj.get("name", f"Shocker {s}"))[:80],
                       str(obj.get("hub_name", "PiShock"))[:80], bool(obj.get("paused", False)))


def _valid_angles(value) -> bool:
    """None, or three Pawprint angle bytes (-128..127)."""
    return value is None or (isinstance(value, (list, tuple)) and len(value) == 3
                             and all(type(a) is int and -128 <= a <= 127 for a in value))


@dataclass
class Settings:
    username: str = ""
    user_id: int = 0
    intiface_url: str = "ws://127.0.0.1:54817"
    max_shock_percent: int = 20
    max_pulse_ms: int = 4000
    vibration_ms: int = 2000
    beep_ms: int = 2000
    shock_ms: int = 4000  # default for new installations; stored settings remain unchanged
    shock_cooldown_ms: int = 1000
    beep_cooldown_ms: int = 2000  # minimum interval between audible beeps
    vibration_gap_ms: int = 2000  # user-facing vibration cooldown (legacy JSON field name)
    input_zero_grace_ms: int = 300  # ignore transient OSC zero samples
    test_beep_ms: int = 1500
    beep_threshold_percent: int = 90
    shock_threshold_percent: int = 90
    enabled: dict = field(default_factory=dict)
    devices: list[Shocker] = field(default_factory=list)
    dglab_remembered: dict = field(default_factory=dict)  # v0.1.6 legacy migration
    dglab_remembered_devices: list[dict] = field(default_factory=list)
    dglab_auto_connect: bool = True
    dglab_manual: list[str] = field(default_factory=list)   # remembered devices that don't reconnect by themselves
    dglab_enabled: dict = field(default_factory=dict)  # BLE address -> A/B expose flags
    dglab_coyote_strength: int = 20  # strength at Intiface 100%, device-native 0..200
    dglab_coyote_frequency: int = 80  # V3 frequency encoding 10..240
    dglab_coyote_waveform: int = 30  # waveform amplitude 0..100
    dglab_patterns: dict = field(default_factory=dict)  # address -> A/B individual waveform profiles
    dglab_swap: dict = field(default_factory=dict)  # address -> True: Coyote 2.0 channels reversed
    civet: dict = field(default_factory=dict)  # address -> {"squeeze_kpa": 1..200}
    ui_geometry: str = ""  # last window size/position (cosmetic only)
    ui_dark: bool = True   # dark or light window theme (cosmetic only)
    # Lovense model letter each virtual device announces to Intiface ("Shows as").
    # Keys: "<hub>:<shocker>:<mode>" for PiShock, "dg:<ADDRESS>:<A|B>" for DG-LAB.
    intiface_models: dict = field(default_factory=dict)
    # v0.5 standalone hub. Everything is off by default.
    # Outputs external tools may drive (local API, OSC, scenes). Same keys as
    # intiface_models. Separate from "Expose to Intiface" on purpose.
    external_enabled: dict = field(default_factory=dict)
    api_enabled: bool = False
    api_port: int = 54830
    api_token: str = ""          # generated when the API is first enabled
    allow_lan: bool = False      # API/OSC listen on all interfaces instead of 127.0.0.1
    osc_enabled: bool = False
    http_enabled: bool = False   # plain HTTP requests (same token and request types as the API)
    http_port: int = 54831
    osc_listen_port: int = 9420
    osc_send_host: str = "127.0.0.1"
    osc_send_port: int = 9421
    osc_hold_seconds: float = 0.0  # 0 = an OSC level holds until changed
    osc_avatar_map: dict = field(default_factory=dict)  # VRChat parameter name -> output id
    pawprint: dict = field(default_factory=dict)  # address -> {"color": 1..6}
    pishock_autoconnect: bool = False  # connect PiShock at launch (needs a saved key)
    # Speech, cue sounds and microphone (see pishock_bridge/play). Off unless "enabled": true.
    # Checked when audio starts, not here: a typo must switch audio off, not reset every setting.
    play: dict = field(default_factory=dict)
    # Sessions (Session page): Open WebUI address and model, devices, roles and ceilings. The API key is
    # kept with Windows DPAPI (credentials.store_secret("openwebui", ...)), never here.
    session: dict = field(default_factory=dict)
    scene_ai: dict = field(default_factory=dict)   # “Write with AI” (Scenes page): model_id, max_tokens, timeout_s

    def validate(self) -> None:
        # v0.3.1: every value may be 0. A duration of 0 (or max shock 0 %) means
        # that output is simply not sent; max duration 0 means "no extra cap".
        # Upper bounds follow PiShock's own limits (15 s per command).
        if not (0 <= self.max_shock_percent <= 100):
            raise ValueError("Shock ceiling must be 0–100%")
        for name in ("max_pulse_ms", "vibration_ms", "beep_ms", "shock_ms", "test_beep_ms"):
            if not (0 <= int(getattr(self, name)) <= MAX_DURATION_MS):
                raise ValueError(f"{name} must be 0–{MAX_DURATION_MS} ms")
        for name in ("shock_cooldown_ms", "beep_cooldown_ms", "vibration_gap_ms"):
            if not (0 <= int(getattr(self, name)) <= 600_000):
                raise ValueError(f"{name} must be 0–600000 ms")
        if not (0 <= self.input_zero_grace_ms <= 5000):
            raise ValueError("Transient zero grace must be 0–5000 ms")
        for key in ("beep_threshold_percent", "shock_threshold_percent"):
            if not (0 <= int(getattr(self,key)) <= 100):
                raise ValueError(f"{key} must be 0–100%")
        if not isinstance(self.intiface_models, dict) or len(self.intiface_models) > 500:
            raise ValueError("Invalid Intiface model settings")
        for key, letter in self.intiface_models.items():
            if not isinstance(key, str) or letter not in LOVENSE_MODELS:
                raise ValueError("Unknown Intiface model")
        if not (self.intiface_url.startswith("ws://127.0.0.1:") or
                self.intiface_url.startswith("ws://localhost:") or
                self.intiface_url.startswith("ws://[::1]:")):
            raise ValueError("For safety, Intiface Device WebSocket URL must be loopback")
        if not self.intiface_url.rsplit(":", 1)[-1].isdigit():
            raise ValueError("Intiface URL must include a port")
        if self.user_id < 0:
            raise ValueError("User ID must be nonnegative")
        from .dglab_connection import RememberedDevice
        if self.dglab_remembered:
            RememberedDevice.parse(self.dglab_remembered)
        if len(self.dglab_remembered_devices) > 12:
            raise ValueError("At most 12 remembered DG-LAB devices")
        ids = [RememberedDevice.parse(item).address.upper().replace('-', ':')
               for item in self.dglab_remembered_devices]
        if len(set(ids)) != len(ids):
            raise ValueError("Duplicate DG-LAB device address")
        from .dglab_connection import ADDRESS_RE
        if not isinstance(self.dglab_manual, list) or not all(
                isinstance(a, str) and ADDRESS_RE.fullmatch(a) for a in self.dglab_manual):
            raise ValueError("Invalid list of devices that don't reconnect by themselves")
        if not isinstance(self.dglab_enabled, dict):
            raise ValueError("Invalid DG-LAB exposure settings")
        for address, channels in self.dglab_enabled.items():
            if not isinstance(address, str) or not isinstance(channels, dict) or any(
                    ch not in ('A', 'B') or not isinstance(value, bool)
                    for ch, value in channels.items()):
                raise ValueError("Invalid DG-LAB channel exposure")
        from .dglab_patterns import ChannelProfile
        if not isinstance(self.dglab_patterns, dict):
            raise ValueError('Invalid DG-LAB waveform profiles')
        for address, channels in self.dglab_patterns.items():
            if not isinstance(address, str) or not isinstance(channels, dict):
                raise ValueError('Invalid DG-LAB profile address')
            for channel, profile in channels.items():
                if channel not in ('A', 'B') or not isinstance(profile, dict):
                    raise ValueError('Invalid DG-LAB channel profile')
                ChannelProfile.parse(profile)
        from .dglab_output import OutputOptions
        OutputOptions(self.dglab_coyote_strength, self.dglab_coyote_frequency,
                      self.dglab_coyote_waveform).validate()
        if not isinstance(self.ui_geometry, str) or len(self.ui_geometry) > 40:
            raise ValueError("Invalid window geometry")
        if not isinstance(self.ui_dark, bool):
            raise ValueError("Invalid theme setting")
        if not isinstance(self.external_enabled, dict) or len(self.external_enabled) > 500 or any(
                not isinstance(k, str) or not isinstance(v, bool) for k, v in self.external_enabled.items()):
            raise ValueError("Invalid external control settings")
        for name in ("api_enabled", "allow_lan", "osc_enabled", "http_enabled", "pishock_autoconnect"):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"Invalid {name} setting")
        for name in ("api_port", "osc_listen_port", "osc_send_port", "http_port"):
            value = getattr(self, name)
            if type(value) is not int or not (1024 <= value <= 65535 or (name == "osc_send_port" and value == 0)):
                raise ValueError(f"{name} must be 1024–65535" + (" (or 0)" if name == "osc_send_port" else ""))
        if not isinstance(self.api_token, str) or len(self.api_token) > 128:
            raise ValueError("Invalid API token")
        if not isinstance(self.osc_send_host, str) or not 1 <= len(self.osc_send_host) <= 253 \
                or any(c.isspace() for c in self.osc_send_host):
            raise ValueError("Invalid OSC send host")
        if not isinstance(self.osc_hold_seconds, (int, float)) or not 0 <= self.osc_hold_seconds <= 3600:
            raise ValueError("OSC hold time must be 0–3600 s")
        if not isinstance(self.osc_avatar_map, dict) or len(self.osc_avatar_map) > 200 or any(
                not isinstance(k, str) or not isinstance(v, str) or not 1 <= len(k) <= 128 or len(v) > 64
                for k, v in self.osc_avatar_map.items()):
            raise ValueError("Invalid OSC avatar parameter map")
        if not isinstance(self.dglab_swap, dict) or any(not isinstance(v, bool) for v in self.dglab_swap.values()):
            raise ValueError("Invalid DG-LAB channel swap settings")
        if not isinstance(self.civet, dict):
            raise ValueError("Invalid Civet settings")
        for options in self.civet.values():
            if (not isinstance(options, dict) or not 1 <= options.get("squeeze_kpa", 10) <= 200
                    or options.get("sensitivity", "medium") not in ("low", "medium", "high")
                    or not isinstance(options.get("adaptive", True), bool)
                    or not isinstance(options.get("leak", {}), dict)):
                raise ValueError("Invalid Civet settings")
            if options.get("calibration"):
                from .civet_detect import Calibration
                Calibration.from_dict(options["calibration"])
        if not isinstance(self.pawprint, dict) or any(
                not isinstance(v, dict) or v.get("color", 1) not in range(1, 7)
                or v.get("motion_threshold", 40) not in range(5, 256)
                or v.get("long_press_ms", 800) not in range(300, 5001)
                or v.get("detection", "trigger") not in ("trigger", "raw")
                or v.get("tilt_threshold", 30) not in range(5, 129)
                or not _valid_angles(v.get("tilt_reference")) for v in self.pawprint.values()):
            raise ValueError("Invalid Pawprint settings")
        if not isinstance(self.scene_ai, dict) or not isinstance(self.scene_ai.get("model_id", ""), str) \
                or len(self.scene_ai.get("model_id", "")) > 200 \
                or self.scene_ai.get("max_tokens", 4096) not in range(256, 32769) \
                or self.scene_ai.get("timeout_s", 120) not in range(15, 901):
            raise ValueError("Invalid scene AI settings")
        if not isinstance(self.play, dict):
            raise ValueError("Invalid play settings")
        if not isinstance(self.session, dict):
            raise ValueError("Invalid session settings")

    def model_letter(self, key: str, default: str) -> str:
        """Lovense model letter for a virtual device ("Shows as" in the app)."""
        letter = self.intiface_models.get(key)
        return letter if letter in LOVENSE_MODELS else default

    def set_model_letter(self, key: str, letter: str, default: str) -> None:
        if letter not in LOVENSE_MODELS:
            raise ValueError("Unknown Intiface model")
        if letter == default:
            self.intiface_models.pop(key, None)
        else:
            self.intiface_models[key] = letter

    def external_allowed(self, key: str) -> bool:
        """May the API / OSC / scenes drive this output? (see hub.ids for keys)"""
        return bool(self.external_enabled.get(key, False))

    def set_external(self, key: str, value: bool) -> None:
        if value:
            self.external_enabled[key] = True
        else:
            self.external_enabled.pop(key, None)

    def is_enabled(self, uid: str, mode: str) -> bool:
        return bool(self.enabled.get(uid, {}).get(mode, False))

    def set_enabled(self, uid: str, mode: str, value: bool) -> None:
        if mode not in MODES:
            raise ValueError("Unknown mode")
        self.enabled.setdefault(uid, {})[mode] = bool(value)


def load_settings(path: Path | None = None) -> Settings:
    path = path or config_directory() / "settings.json"
    if not path.is_file():
        return Settings()
    obj = json.loads(path.read_text(encoding="utf-8"))
    valid = set(Settings.__dataclass_fields__) - {"devices"}
    data = {k: v for k, v in obj.items() if k in valid}
    s = Settings(**data)
    s.devices = [Shocker.from_dict(x) for x in obj.get("devices", [])]
    if not s.dglab_remembered_devices and s.dglab_remembered:
        # Preserve a device selected in v0.1.6 without requiring pairing again.
        s.dglab_remembered_devices = [s.dglab_remembered]
    # Exposure preferences survive restarts; command submission depends only on new input.
    s.validate()
    return s


def load_settings_or_default(path: Path | None = None) -> tuple[Settings, str | None]:
    """Load settings; if the file is unreadable, keep a backup and use defaults.

    Returns (settings, warning). The broken file is renamed rather than being
    silently overwritten by the next save, so nothing the user set is lost.
    """
    path = path or config_directory() / "settings.json"
    try:
        return load_settings(path), None
    except Exception as exc:  # corrupt JSON, invalid values, unreadable file
        backup = None
        try:
            import time
            backup = path.with_name(f"settings.invalid-{time.strftime('%Y%m%d-%H%M%S')}.json")
            os.replace(path, backup)
        except OSError:
            backup = None
        detail = str(exc)[:160] if isinstance(exc, ValueError) else type(exc).__name__
        where = f" A copy was kept as {backup.name}." if backup else ""
        return Settings(), f"Saved settings could not be loaded ({detail}); defaults are in use.{where}"


def save_settings(settings: Settings, path: Path | None = None) -> None:
    settings.validate()
    path = path or config_directory() / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    # Persist explicit exposure preferences, never the unencrypted API key.
    data = asdict(settings)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(temp, path)
