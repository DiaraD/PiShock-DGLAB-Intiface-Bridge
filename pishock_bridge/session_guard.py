"""Bridge-side session safety gate.

The session console (not yet built) owns the full state machine. This module
is the part of it that lives *in the bridge*, next to the hardware, so the
safety rules hold even if the console misbehaves or another program talks to
Intiface:

* **Stopped/paused state.** While a session is paused or stopped, every
  DG-LAB output frame carries level 0 (checked on every 100 ms frame) and
  PiShock commands are refused. Entering either state also dispatches a
  PiShock STOP (``m=e``) to every configured shocker.
* **Ceilings.** While a session is active, the Coyote "Strength at 100 %",
  the Opossum intensity and the PiShock shock level are clamped to the
  session ceilings, whatever the profile or the request says.
* **The console is the only client.** From the moment a session begins, the
  bridge withdraws every virtual device from Intiface (Expose is forced off),
  so no Intiface client can reach the hardware. Outputs then come only from
  the console, through this guard. Exposure stays off after the session ends
  until :meth:`SessionGuard.unlock_exposure` is called explicitly.
* **Fallbacks.** The thigh pulse stays disabled until test k (press/release
  timing) has passed in the PawPrint test harness. Until the PiShock STOP
  test has passed, a stop is assumed to land up to one pulse late.

Thread safety: every method may be called from any thread (GUI, BLE worker,
PiShock worker, console). Listeners run on the calling thread and must only
hand work off to their own loop.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, replace
from enum import Enum
from typing import Callable, Iterable

# The PiShock V2 broker takes durations in milliseconds, but not every hub is
# known to honour short pulses. 1000 ms is the shortest duration this bridge
# relies on. The harness's STOP test also checks a 300 ms pulse; only once the
# hub has been seen to honour it ("short_pulse") may a session use a shorter
# pulse (never below MIN_PULSE_MS).
DEFAULT_PULSE_MS = 1000
MIN_PULSE_MS = 100
MAX_SESSION_PULSE_MS = 1000


class GuardState(str, Enum):
    IDLE = "idle"          # no session: the bridge behaves exactly as before
    RUNNING = "running"    # session outputs allowed, within ceilings
    PAUSED = "paused"      # all outputs at zero; resume needs confirmation
    STOPPED = "stopped"    # all outputs at zero; resume needs confirmation


@dataclass(frozen=True)
class Ceilings:
    """Hard per-device limits for one session (device-native units)."""
    coyote_strength: int = 0      # Coyote V3 absolute strength at Intiface 100 %, 0..200
    opossum_intensity: int = 0    # Opossum B3 channel intensity, 0..200
    shock_percent: int = 0        # PiShock shock intensity, 0..100
    pulse_ms: int = DEFAULT_PULSE_MS

    def validate(self) -> "Ceilings":
        for name, top in (("coyote_strength", 200), ("opossum_intensity", 200),
                          ("shock_percent", 100)):
            value = getattr(self, name)
            if not isinstance(value, int) or not 0 <= value <= top:
                raise ValueError(f"{name} must be 0..{top}")
        if not isinstance(self.pulse_ms, int) or not MIN_PULSE_MS <= self.pulse_ms <= MAX_SESSION_PULSE_MS:
            raise ValueError(f"pulse_ms must be {MIN_PULSE_MS}..{MAX_SESSION_PULSE_MS}")
        return self


Listener = Callable[[GuardState, GuardState, str], None]


def _norm(address: str) -> str:
    return address.upper().replace("-", ":")


def _harness_passed() -> set[str]:
    """Test ids the PawPrint harness has recorded as passed (empty on any error)."""
    try:
        from .pawprint_harness.status import passed_tests
        return passed_tests()
    except Exception:
        return set()


class SessionGuard:
    def __init__(self, emit: Callable[[str], None] | None = None,
                 passed_tests: Callable[[], Iterable[str]] | None = None,
                 clock: Callable[[], float] = time.monotonic):
        self._lock = threading.RLock()
        self._state = GuardState.IDLE
        self._ceilings = Ceilings()
        self._exposure_locked = False
        self._listeners: list[Listener] = []
        self._dg_sinks: dict[str, Callable[[str, int], None]] = {}
        self._dg_claims: dict[str, frozenset[str]] = {}
        self._passed: frozenset[str] = frozenset()
        self._passed_provider = passed_tests or _harness_passed
        self._emit = emit or (lambda _msg: None)
        self._clock = clock
        self.last_reason = ""
        self.changed_at = clock()

    # ----------------------------------------------------------------- state
    @property
    def state(self) -> GuardState:
        return self._state

    @property
    def session_active(self) -> bool:
        return self._state is not GuardState.IDLE

    @property
    def outputs_allowed(self) -> bool:
        return self._state is GuardState.RUNNING

    @property
    def hold_outputs(self) -> bool:
        """True while a session exists but outputs must be zero."""
        return self._state in (GuardState.PAUSED, GuardState.STOPPED)

    @property
    def intiface_suppressed(self) -> bool:
        """No virtual device may be registered with Intiface."""
        return self.session_active or self._exposure_locked

    @property
    def ceilings(self) -> Ceilings:
        return self._ceilings

    # ------------------------------------------------------------- fallbacks
    def refresh_fallbacks(self) -> frozenset[str]:
        try:
            passed = frozenset(str(t) for t in self._passed_provider())
        except Exception:
            passed = frozenset()
        with self._lock:
            self._passed = passed
        return passed

    @property
    def pulse_allowed(self) -> bool:
        """Thigh pulse: only while running, and only once test k has passed."""
        return self.outputs_allowed and "k" in self._passed

    @property
    def stop_late_bound_ms(self) -> int:
        """How late a stop may land on the PiShock (one pulse until the STOP test passes)."""
        return 0 if "stop" in self._passed else self._ceilings.pulse_ms

    # ------------------------------------------------------------ listeners
    def add_listener(self, listener: Listener) -> None:
        with self._lock:
            if listener not in self._listeners:
                self._listeners.append(listener)

    def remove_listener(self, listener: Listener) -> None:
        with self._lock:
            if listener in self._listeners:
                self._listeners.remove(listener)

    def _transition(self, new: GuardState, reason: str, *, allowed_from: tuple[GuardState, ...] | None) -> bool:
        with self._lock:
            old = self._state
            if allowed_from is not None and old not in allowed_from:
                return False
            self._state = new
            self.last_reason = reason
            self.changed_at = self._clock()
            listeners = list(self._listeners)
        self._emit(f"Session guard: {old.value} -> {new.value} ({reason})")
        for listener in listeners:
            try:
                listener(old, new, reason)
            except Exception as exc:  # a broken listener must never block a stop
                self._emit(f"Session guard listener failed ({type(exc).__name__})")
        return True

    # ----------------------------------------------------------- transitions
    def begin(self, ceilings: Ceilings, reason: str = "session opened") -> bool:
        """IDLE -> RUNNING with the given ceilings. Locks Intiface exposure."""
        ceilings.validate()
        self.refresh_fallbacks()
        with self._lock:
            if self._state is not GuardState.IDLE:
                return False
            if ceilings.pulse_ms < DEFAULT_PULSE_MS and "short_pulse" not in self._passed:
                # Shorter pulses only once the harness has seen the hub honour them.
                ceilings = replace(ceilings, pulse_ms=DEFAULT_PULSE_MS)
            self._ceilings = ceilings
            self._exposure_locked = True
            self._dg_claims.clear()
        return self._transition(GuardState.RUNNING, reason, allowed_from=(GuardState.IDLE,))

    def pause(self, reason: str) -> bool:
        return self._transition(GuardState.PAUSED, reason, allowed_from=(GuardState.RUNNING,))

    def stop(self, reason: str) -> bool:
        """Any session state -> STOPPED. Re-sending a stop is allowed and repeats the STOP."""
        return self._transition(GuardState.STOPPED, reason,
                                allowed_from=(GuardState.RUNNING, GuardState.PAUSED, GuardState.STOPPED))

    def resume(self, confirmation: str) -> bool:
        """PAUSED/STOPPED -> RUNNING. ``confirmation`` records the out-of-character
        confirmation the operator obtained; an empty one is refused."""
        if not confirmation or not confirmation.strip():
            self._emit("Session guard: resume refused (no confirmation recorded)")
            return False
        self.refresh_fallbacks()
        return self._transition(GuardState.RUNNING, f"resumed: {confirmation.strip()[:120]}",
                                allowed_from=(GuardState.PAUSED, GuardState.STOPPED))

    def end(self, reason: str = "session ended") -> bool:
        """Any session state -> IDLE. Outputs stop; Intiface exposure stays locked."""
        with self._lock:
            if self._state is GuardState.IDLE:
                return False
            self._dg_claims.clear()
        return self._transition(GuardState.IDLE, reason, allowed_from=None)

    def unlock_exposure(self) -> bool:
        """Allow Intiface exposure again (only outside a session)."""
        with self._lock:
            if self.session_active:
                return False
            self._exposure_locked = False
        self._emit("Session guard: Intiface exposure unlocked")
        for listener in list(self._listeners):
            try:
                listener(GuardState.IDLE, GuardState.IDLE, "exposure unlocked")
            except Exception:
                pass
        return True

    def set_ceilings(self, ceilings: Ceilings) -> None:
        """Change ceilings mid-session (e.g. a new waveform at a cycle boundary)."""
        ceilings.validate()
        with self._lock:
            if ceilings.pulse_ms < DEFAULT_PULSE_MS and "short_pulse" not in self._passed:
                ceilings = replace(ceilings, pulse_ms=DEFAULT_PULSE_MS)
            self._ceilings = ceilings
        self._emit(f"Session guard: ceilings set to {ceilings}")

    # -------------------------------------------------------------- clamps
    def dg_strength_cap(self, kind: str) -> int | None:
        """Device-native ceiling for a DG-LAB controller kind, or None outside a session."""
        if not self.session_active:
            return None
        if "Coyote" in kind:
            return self._ceilings.coyote_strength
        if "Opossum" in kind:
            return self._ceilings.opossum_intensity
        return 0

    def shock_percent(self, requested: int) -> int:
        return max(0, min(int(requested), self._ceilings.shock_percent))

    # ----------------------------------------------------- console DG path
    def claim_dg(self, address: str, channels: Iterable[str]) -> None:
        """The console claims DG-LAB channels; the bridge streams them without Intiface."""
        chans = frozenset(c for c in channels if c in ("A", "B"))
        with self._lock:
            if not self.session_active:
                raise RuntimeError("No session: DG-LAB channels can only be claimed during a session")
            self._dg_claims[_norm(address)] = chans

    def session_channels(self, address: str) -> frozenset[str]:
        with self._lock:
            return self._dg_claims.get(_norm(address), frozenset()) if self.session_active else frozenset()

    def register_dg_sink(self, address: str, sink: Callable[[str, int], None]) -> None:
        with self._lock:
            self._dg_sinks[_norm(address)] = sink

    def unregister_dg_sink(self, address: str) -> None:
        with self._lock:
            self._dg_sinks.pop(_norm(address), None)

    def set_dg_level(self, address: str, channel: str, level: int) -> bool:
        """Console -> DG-LAB level (Intiface scale 0..20). Refused unless RUNNING."""
        if channel not in ("A", "B") or not 0 <= int(level) <= 20:
            raise ValueError("channel must be A/B and level 0..20")
        with self._lock:
            if not self.outputs_allowed or channel not in self._dg_claims.get(_norm(address), ()):
                return False
            sink = self._dg_sinks.get(_norm(address))
        if sink is None:
            return False
        sink(channel, int(level))
        return True


_default: SessionGuard | None = None
_default_lock = threading.Lock()


def default_guard() -> SessionGuard:
    """The process-wide guard shared by the PiShock service and every DG-LAB worker."""
    global _default
    with _default_lock:
        if _default is None:
            _default = SessionGuard()
        return _default
