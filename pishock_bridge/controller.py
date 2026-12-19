"""Translate Intiface input into finite PiShock commands.

Each accepted shock uses exactly one V2 ``m=s`` and the configured ``d``.
No automatic ``m=e`` command is emitted on release, timeout, mode switch,
exception, or connection loss. Broker errors propagate to the transport.
"""
from __future__ import annotations
import asyncio
import time
from dataclasses import dataclass, field
from .models import MODES, Settings, Shocker


@dataclass
class OutputState:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    zero_seen: dict = field(default_factory=lambda: {mode: False for mode in MODES})
    last_level: dict = field(default_factory=lambda: {mode: 0 for mode in MODES})
    active_mode: str | None = None
    stop_task: asyncio.Task | None = None
    last_shock_at: float = -1e12
    last_beep_at: float = -1e12
    last_output_at: float = -1e12
    last_suppression_log_at: float = -1e12
    vib_task: asyncio.Task | None = None
    vib_desired: int = 0
    vib_last_input: float = -1e12
    vib_last_sent: float = -1e12
    vib_last_sent_level: int = 0
    vib_updates: int = 0
    vib_zero_pending: bool = False
    vib_release_task: asyncio.Task | None = None
    vib_last_log: float = -1e12
    last_level_log: dict = field(default_factory=dict)


def describe_publish_error(exc: BaseException) -> str:
    """Short, credential-free reason for a failed PiShock publish."""
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return "no broker acknowledgement within 3s"
    if isinstance(exc, ConnectionError):
        return "broker disconnected"
    if isinstance(exc, RuntimeError) and "rejected" in str(exc).lower():
        return "broker rejected the command (check IDs/permissions)"
    return type(exc).__name__


class Controller:
    def __init__(self, settings: Settings, broker, emit):
        self.settings = settings
        self.broker = broker
        self.emit = emit
        self.states: dict[str, OutputState] = {}
        self.session_keys: set[str] = set()   # "uid:mode" a running session chose (its own permission)

    def _state(self, shocker: Shocker) -> OutputState:
        if shocker.uid not in self.states:
            self.states[shocker.uid] = OutputState()
        return self.states[shocker.uid]

    def allowed(self, uid: str, mode: str) -> bool:
        """Exposed to Intiface, allowed for external control (API/OSC/scenes), or chosen by the running
        session on its Session page (that permission ends with the session)."""
        return (self.settings.is_enabled(uid, mode) or self.settings.external_allowed(f"{uid}:{mode}")
                or f"{uid}:{mode}" in self.session_keys)

    def _duration(self, ms: int) -> int:
        """Configured duration, capped by "Max duration" (0 = no extra cap)."""
        cap = int(self.settings.max_pulse_ms)
        return int(ms) if cap <= 0 else min(cap, int(ms))

    def _not_sent(self, shocker: Shocker, mode: str, why: str) -> None:
        self.emit("log", f"{shocker.name} / {mode}: not sent ({why})")
        self._report(shocker, mode, f"Not sent: {why}", ok=False)

    def _report(self, shocker: Shocker, mode: str, text: str, ok: bool = True) -> None:
        """Structured per-mode activity for the dashboard (in addition to the log)."""
        self.emit("command", {"uid": shocker.uid, "mode": mode, "text": text, "ok": ok})

    def _suppressed(self, state: OutputState, dev: Shocker, mode: str, reason: str) -> None:
        now = time.monotonic()
        if now - state.last_suppression_log_at >= 5:
            state.last_suppression_log_at = now
            self.emit("log", f"{dev.name} / {mode}: request ignored ({reason}); no PiShock output dispatched")

    def _cancel_vibration(self, state: OutputState) -> None:
        if (state.vib_release_task and state.vib_release_task is not asyncio.current_task()
                and not state.vib_release_task.done()):
            state.vib_release_task.cancel()
        state.vib_release_task = None
        state.vib_desired = 0
        state.vib_updates = 0
        state.vib_zero_pending = False
        task = state.vib_task
        if task and task is not asyncio.current_task() and not task.done():
            task.cancel()
        state.vib_task = None

    async def shutdown_stop(self) -> None:
        """Cancel queued local commands, without transmitting an extra device command."""
        for state in self.states.values():
            self._cancel_vibration(state)
            self._cancel_timer(state)
            state.active_mode = None
            state.zero_seen = {m: False for m in MODES}
            state.last_level = {m: 0 for m in MODES}

    async def stop(self, shocker: Shocker, reason: str = "stop") -> bool:
        """Explicit STOP (m=e) for one shocker: cancel everything local, then send it.

        Only an explicit stop request does this (API ``pishock.stop``/``stop.all``,
        OSC ``/bridge/stop``, *Release all external*); nothing sends a STOP on its
        own. The hardware test showed a STOP cuts a running pulse.
        """
        state = self._state(shocker)
        self._cancel_vibration(state)
        self._cancel_timer(state)
        state.active_mode = None
        state.zero_seen = {m: False for m in MODES}
        state.last_level = {m: 0 for m in MODES}
        if not self.broker.connected:
            self.emit("log", f"{shocker.name}: STOP not sent ({reason}): PiShock is not connected")
            return False
        sent = bool(await self.broker.send_stop(shocker))
        self.emit("log", f"{shocker.name}: STOP {'sent' if sent else 'NOT sent'} ({reason})")
        self._report(shocker, "shock", "STOP sent" if sent else "STOP not sent", ok=sent)
        return sent

    async def stop_all(self, reason: str = "stop") -> dict[str, bool]:
        devices = list(self.settings.devices)
        results = await asyncio.gather(*(self.stop(d, reason) for d in devices), return_exceptions=True)
        return {d.uid: (r is True) for d, r in zip(devices, results)}

    def _cancel_timer(self, state: OutputState) -> None:
        if state.stop_task and state.stop_task is not asyncio.current_task():
            state.stop_task.cancel()
        state.stop_task = None

    async def broker_lost(self) -> None:
        for state in self.states.values():
            self._cancel_vibration(state)
            state.vib_last_sent_level = 0
            self._cancel_timer(state)
            state.active_mode = None
            state.zero_seen = {m: False for m in MODES}
            state.last_level = {m: 0 for m in MODES}
        self.emit("log", "Broker connection lost; cleared pending output. Exposure preferences retained. Physical output unknown")

    async def test_beep(self, shocker: Shocker) -> None:
        """Explicit, short, beep-only ID check. No shock or vibrate output."""
        if (not self.broker.connected or
                shocker.paused or shocker.uid not in {d.uid for d in self.settings.devices}):
            self.emit("log", f"Test beep blocked for {shocker.uid}: disconnected, paused, or unknown ID")
            return
        state = self._state(shocker)
        async with state.lock:
            if not self.broker.connected:
                return
            self._cancel_vibration(state)
            self._cancel_timer(state)
            state.active_mode = None
            # Test duration can be set separately; still obey the global duration ceiling.
            duration = self._duration(self.settings.test_beep_ms)
            if duration <= 0:
                self._not_sent(shocker, "beep", "test beep duration is 0 s")
                return
            now = time.monotonic()
            if now - state.last_beep_at < self.settings.beep_cooldown_ms / 1000 or now - state.last_output_at < 0.8:
                self._suppressed(state, shocker, "beep", "beep cooldown")
                return
            state.last_beep_at = now
            state.last_output_at = now
            state.active_mode = "beep"
            state.stop_task = asyncio.create_task(self._deadline_stop(shocker, state, "beep", duration))
            await self.broker.publish(shocker, "beep", 0, duration)
            self.emit("log", f"Test beep request -> hub:shocker {shocker.uid} "
                             f"for {duration}ms (broker ACK only, no hardware confirmation)")
            self._report(shocker, "beep", f"Test beep {duration / 1000:g}s · ACK")

    async def disable(self, shocker: Shocker, mode: str) -> None:
        state = self._state(shocker)
        state.zero_seen[mode] = False
        state.last_level[mode] = 0
        if mode == "vibration":
            self._cancel_vibration(state)
            state.vib_last_sent_level = 0
        async with state.lock:
            if state.active_mode == mode:
                self._cancel_timer(state)
                state.active_mode = None
                # Existing PiShock command has its own finite duration.
                # A mode checkbox does not synthesize m=e.

    async def command(self, shocker: Shocker, mode: str, level: int) -> None:
        if mode not in MODES or not (0 <= level <= 20):
            return
        state = self._state(shocker)
        if not self.allowed(shocker.uid, mode) or shocker.paused:
            return
        if mode == "vibration":
            # Never preempt an already accepted fixed-duration shock merely
            # because another virtual-device slider is moving.
            if state.active_mode == "shock":
                self._suppressed(state, shocker, mode, "fixed-duration shock in progress")
                return
            await self._vibration_input(shocker, state, level)
            return
        # All modes use a threshold and a minimum interval. Upstream applications
        # need not oscillate through zero just to retrigger the shock or beep
        # output; the current fresh command is the trigger.
        threshold = (self.settings.shock_threshold_percent if mode == "shock"
                     else self.settings.beep_threshold_percent)
        # level 0 is a release, never a trigger (even with a 0 % trigger setting)
        is_high = level > 0 and level * 5 >= threshold
        if not is_high:
            state.last_level[mode] = level
            # Intiface slider zero and sub-threshold samples are NOT PiShock
            # stop commands in fixed-duration mode. The accepted ``d`` value
            # completes on the device. No implicit stop request is sent.
            return
        if not self.broker.connected:
            return
        state.last_level[mode] = level
        self._cancel_vibration(state)
        async with state.lock:
            if not self.broker.connected:
                return
            if not self.allowed(shocker.uid, mode):
                return
            # The three virtual devices share one physical shocker. A beep
            # must not abort a fixed-duration shock via a mode-switch STOP.
            if mode != "shock" and state.active_mode == "shock":
                self._suppressed(state, shocker, mode, "fixed-duration shock in progress")
                return
            # Exposure checkbox is the only authorization toggle.
            # Do not renew a shock command while the previous pulse remains
            # active; this would extend physical output beyond the duration cap.
            if mode == "shock" and state.active_mode == "shock":
                self._suppressed(state, shocker, mode, "pulse still active")
                return
            now = time.monotonic()
            if mode == "shock" and now - state.last_shock_at < self.settings.shock_cooldown_ms / 1000:
                self._suppressed(state, shocker, mode, "shock cooldown")
                return
            if mode == "beep" and now - state.last_beep_at < self.settings.beep_cooldown_ms / 1000:
                self._suppressed(state, shocker, mode, "beep cooldown")
                return
            if mode == "beep" and now - state.last_output_at < 0.8:
                self._suppressed(state, shocker, mode, "beep rate limit")
                return
            # One actual physical shocker cannot reliably run multiple modes.
            self._cancel_vibration(state)
            self._cancel_timer(state)
            # Superseding a finite command never sends a separate m=e.
            state.active_mode = None
            intensity = level * 5
            if mode == "shock":
                intensity = min(intensity, self.settings.max_shock_percent)
            if mode == "beep":
                intensity = 0  # beeps have no meaningful adjustable intensity
            duration = self._duration(getattr(self.settings, f"{mode}_ms"))
            if duration <= 0:
                self._not_sent(shocker, mode, f"{mode} duration is 0 s")
                return
            if mode == "shock" and intensity <= 0:
                self._not_sent(shocker, mode, "max shock is 0 %")
                return
            state.active_mode = mode
            state.last_output_at = now
            if mode == "shock":
                state.last_shock_at = now
            elif mode == "beep":
                state.last_beep_at = now
            state.stop_task = asyncio.create_task(self._deadline_stop(shocker, state, mode, duration))
            # Command errors propagate. Do not manufacture a STOP on error.
            await self.broker.publish(shocker, mode, intensity, duration)
            output = (f"beep duration {duration}ms" if mode == "beep" else
                      f"{intensity}% duration {duration}ms (PiShock V2 {('s' if mode == 'shock' else 'v')}, d={duration})")
            self.emit("log", f"{shocker.name} / {mode}: {output} (broker ACK only)")
            self._report(shocker, mode, (f"Beep {duration / 1000:g}s · ACK" if mode == "beep" else
                                         f"{intensity}% for {duration / 1000:g}s · ACK"))

    async def _vibration_input(self, shocker: Shocker, state: OutputState, level: int) -> None:
        """Coalesce OSC slider updates and ignore brief zero glitches.

        A physical vibration is generated from the latest nonzero input after
        a short coalescing interval. A stream of high-level samples can repeat
        a bounded vibration, but a silent/stale OSC client cannot.
        """
        if level == 0:
            state.last_level["vibration"] = 0
            state.vib_zero_pending = True
            # Do NOT cancel an unsent pulse immediately. OSC can deliver brief
            # zero samples between positive samples. Hold a short grace period.
            if state.vib_release_task is None or state.vib_release_task.done():
                state.vib_release_task = asyncio.create_task(
                    self._release_vibration(shocker, state))
            return
        if not self.broker.connected:
            return
        if state.vib_release_task and not state.vib_release_task.done():
            state.vib_release_task.cancel()
        state.vib_release_task = None
        state.vib_zero_pending = False
        state.last_level["vibration"] = level
        state.vib_desired = level
        state.vib_last_input = time.monotonic()
        state.vib_updates += 1
        if state.vib_task is None or state.vib_task.done():
            state.vib_task = asyncio.create_task(self._flush_vibration(shocker, state))

    async def _release_vibration(self, shocker: Shocker, state: OutputState) -> None:
        try:
            await asyncio.sleep(self.settings.input_zero_grace_ms / 1000)
            state.vib_desired = 0
            state.vib_zero_pending = False
            state.vib_updates = 0
            task = state.vib_task
            if task and not task.done() and task is not asyncio.current_task():
                task.cancel()
            state.vib_task = None
            state.vib_last_sent_level = 0
            async with state.lock:
                if state.active_mode == "vibration":
                    self._cancel_timer(state)
                    state.active_mode = None
        except asyncio.CancelledError:
            pass
        finally:
            if state.vib_release_task is asyncio.current_task():
                state.vib_release_task = None

    async def _flush_vibration(self, shocker: Shocker, state: OutputState) -> None:
        try:
            await asyncio.sleep(0.14)  # collect noisy burst, retain newest value
            while self._vibration_is_fresh(shocker, state):
                if state.vib_zero_pending:
                    await asyncio.sleep(0.04)
                    continue
                gap_s = self.settings.vibration_gap_ms / 1000
                now = time.monotonic()
                remaining = max(gap_s - (now - state.vib_last_sent),
                                0.8 - (now - state.last_output_at))
                if remaining > 0:
                    # Do not queue a stale command after a long hub cooldown.
                    await asyncio.sleep(min(remaining, 0.35))
                    continue
                async with state.lock:
                    if not self._vibration_is_fresh(shocker, state):
                        return
                    if state.vib_zero_pending:
                        continue
                    level = state.vib_desired
                    now = time.monotonic()
                    if now - state.last_output_at < 0.8:
                        continue
                    # Only update if level changed or fresh upstream samples
                    # continued through the repeat gap; never replay stale input.
                    state.vib_last_sent = now
                    state.last_output_at = now
                    state.vib_last_sent_level = level
                    absorbed = state.vib_updates
                    state.vib_updates = 0
                    self._cancel_timer(state)
                    state.active_mode = None
                    if not self._vibration_is_fresh(shocker, state):
                        return
                    duration = self._duration(self.settings.vibration_ms)
                    if duration <= 0:
                        self._not_sent(shocker, "vibration", "vibration duration is 0 s")
                        return
                    state.active_mode = "vibration"
                    state.stop_task = asyncio.create_task(
                        self._deadline_stop(shocker, state, "vibration", duration))
                    try:
                        await self.broker.publish(shocker, "vibration", level * 5, duration)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        # Visible diagnostic only. No retry and no STOP is generated;
                        # the next fresh Intiface sample may produce a new command.
                        reason = describe_publish_error(exc)
                        self.emit("log", f"{shocker.name} / vibration: PiShock command failed ({reason})")
                        self._report(shocker, "vibration", f"Failed: {reason}", ok=False)
                        continue
                    self.emit("log", f"{shocker.name} / vibration: {level*5}% for {duration}ms "
                                     f"(coalesced {absorbed} samples; broker ACK only)")
                    self._report(shocker, "vibration", f"{level * 5}% for {duration / 1000:g}s · ACK")
                # Only repeat if fresh samples keep arriving; stale input
                # never causes a later automatic cloud stimulation.
                await asyncio.sleep(0.05)
        except asyncio.CancelledError:
            return
        finally:
            if state.vib_task is asyncio.current_task():
                state.vib_task = None

    def _vibration_is_fresh(self, shocker: Shocker, state: OutputState) -> bool:
        return (state.vib_desired > 0 and
                self.allowed(shocker.uid, "vibration") and not shocker.paused and
                self.broker.connected and
                time.monotonic() - state.vib_last_input <= 2.5)

    async def test_vibration(self, shocker: Shocker) -> None:
        """Direct fixed vibration diagnostic, bypassing Intiface but not limits."""
        if (not self.broker.connected or shocker.paused
                or shocker.uid not in {d.uid for d in self.settings.devices}):
            self.emit("log", f"Test vibration blocked for {shocker.uid}: disconnected or paused")
            return
        state = self._state(shocker)
        async with state.lock:
            if (state.active_mode is not None or
                    time.monotonic() - state.last_output_at < self.settings.vibration_gap_ms / 1000):
                self._suppressed(state, shocker, "vibration", "another output or hub cooldown")
                return
            duration = self._duration(self.settings.vibration_ms)
            if duration <= 0:
                self._not_sent(shocker, "vibration", "vibration duration is 0 s")
                return
            state.last_output_at = time.monotonic()
            state.vib_last_sent = state.last_output_at
            state.active_mode = "vibration"
            state.stop_task = asyncio.create_task(
                self._deadline_stop(shocker, state, "vibration", duration))
            await self.broker.publish(shocker, "vibration", 50, duration)
            self.emit("log", f"TEST VIBRATION -> {shocker.uid}: 50% for {duration}ms "
                             "(broker ACK only, no hardware confirmation)")
            self._report(shocker, "vibration", f"Test 50% for {duration / 1000:g}s · ACK")

    async def pulse(self, shocker: Shocker, mode: str, intensity: int, duration_ms: int) -> tuple[bool, str]:
        """One explicit command from the API, OSC or a scene.

        Same rules as Intiface input: authorisation, pause, max shock, duration
        cap, cooldowns, the 0.8 s spacing between commands to one shocker, and a
        running shock is never pre-empted. Never sends a STOP. Returns (sent, text).
        """
        from .models import MAX_DURATION_MS
        if mode not in MODES:
            return False, "unknown mode"
        if not self.allowed(shocker.uid, mode):
            return False, "external control is not allowed for this output"
        if shocker.paused:
            return False, "shocker is paused in PiShock"
        if not self.broker.connected:
            return False, "PiShock is not connected"
        intensity = max(0, min(100, int(intensity)))
        if mode == "shock":
            intensity = min(intensity, self.settings.max_shock_percent)
        elif mode == "beep":
            intensity = 0
        duration = self._duration(max(0, min(MAX_DURATION_MS, int(duration_ms))))
        if duration <= 0:
            self._not_sent(shocker, mode, "duration is 0 s")
            return False, "duration is 0 s"
        if mode != "beep" and intensity <= 0:
            return False, "intensity is 0 %" + (" (max shock)" if mode == "shock" else "")
        state = self._state(shocker)
        self._cancel_vibration(state)
        async with state.lock:
            if not self.broker.connected:
                return False, "PiShock is not connected"
            now = time.monotonic()
            reason = None
            if state.active_mode == "shock":
                reason = "fixed-duration shock in progress"
            elif mode == "shock" and now - state.last_shock_at < self.settings.shock_cooldown_ms / 1000:
                reason = "shock cooldown"
            elif mode == "beep" and now - state.last_beep_at < self.settings.beep_cooldown_ms / 1000:
                reason = "beep cooldown"
            elif mode == "vibration" and now - state.vib_last_sent < self.settings.vibration_gap_ms / 1000:
                reason = "vibration cooldown"
            elif now - state.last_output_at < 0.8:
                reason = "rate limit (0.8 s between commands)"
            if reason:
                self._suppressed(state, shocker, mode, reason)
                return False, reason
            self._cancel_timer(state)
            state.active_mode = mode
            state.last_output_at = now
            if mode == "shock":
                state.last_shock_at = now
            elif mode == "beep":
                state.last_beep_at = now
            else:
                state.vib_last_sent = now
            state.stop_task = asyncio.create_task(self._deadline_stop(shocker, state, mode, duration))
            await self.broker.publish(shocker, mode, intensity, duration)
            text = (f"Beep {duration / 1000:g}s · ACK" if mode == "beep"
                    else f"{intensity}% for {duration / 1000:g}s · ACK")
            self.emit("log", f"{shocker.name} / {mode}: external pulse {text} (broker ACK only)")
            self._report(shocker, mode, text)
            return True, text

    async def _deadline_stop(self, shocker: Shocker, state: OutputState, mode: str, duration: int):
        try:
            await asyncio.sleep(duration / 1000)
            async with state.lock:
                if state.active_mode == mode:
                    state.active_mode = None
                    # Every API command already carries a finite duration.
                    # In particular, an ``e`` at the deadline can arrive
                    # EARLY at the hub (relative to a delayed ``s`` packet)
                    # and truncate a four-second shock to a fraction of it.
                    # Do not send an automatic STOP at normal completion.
                    if mode == "shock":
                        state.last_shock_at = time.monotonic()  # cooldown starts at local end
                        self.emit("log", f"{shocker.name} / shock: fixed-duration window complete; "
                                         "no automatic PiShock STOP sent (hardware duration unconfirmed)")
        except asyncio.CancelledError:
            return
