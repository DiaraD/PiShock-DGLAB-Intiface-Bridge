"""StateCore: the v3 state machine, run locally and in real time.

Events in, actions out. No I/O, no model, no waiting: the runtime feeds it
events and calls ``tick()`` every 50 ms, then executes the returned actions.

Rules that never depend on the Master (the model):
* Any B1 press, a stop word typed in the chat, a missed check-in, B1/B2 going
  silent or disconnecting, or the bridge dropping -> STOPPED: everything to
  zero at once, PiShock STOP, light red.
* Bursts (pulls, off-window B2), sustained tension, another sensor dropping
  -> PAUSED: everything to zero, immediate check-in.
* Every level and pulse is clamped to the configured ceiling, and refused
  unless RUNNING.
* Leaving STOPPED or PAUSED needs the participant's own full-sentence
  confirmation in the chat. The Master can stop or pause, never resume.
* A decision the Master doesn't answer in time gets the rule's default.
"""
from __future__ import annotations

import math
import random
import re
import time
from collections import deque
from enum import Enum
from typing import Callable

from .actions import (Alert, AskConductor, Cue, Event, Light, Post, Pulse, Say, SetLevel,
                      StopAll)
from .commands import Command, parse_reply
from .config import RelayConfig
from .sessionlog import SessionLog
from . import wire


class State(str, Enum):
    SETUP = "SETUP"
    RUNNING = "RUNNING"
    PAUSED = "PAUSED"
    STOPPED = "STOPPED"
    ENDED = "ENDED"


OOC_STOP = ("[relay] OUT OF CHARACTER. The session is stopped ({reason}). Everything is off. "
            "Are you okay? To go on, reply in a full sentence that includes the word \"{cont}\". "
            "To finish, type \"{end}\".")
OOC_PAUSE = ("[relay] OUT OF CHARACTER. Paused ({reason}). Everything is off. Press B2 now if you "
             "are okay; then reply in a full sentence with \"{cont}\" to go on, or \"{end}\" to finish.")
DEFAULT_TONE_ON_TIMEOUT = {"checkin_answered": "cold"}


class StateCore:
    def __init__(self, cfg: RelayConfig, log: SessionLog, clock: Callable[[], float] = time.perf_counter,
                 rng: random.Random | None = None):
        self.cfg = cfg
        self.log = log
        self.clock = clock
        self.rng = rng or random.Random()
        self.state = State.SETUP
        self.phase = "P0"
        self.cycle = 0
        self.game: str | None = None
        self.next_game: str | None = None
        self.hint: str | None = None
        self.escalation: list[str] = []
        self.tone = "command"
        self.levels = {o: 0 for o in cfg.level_outputs}
        self.cuts = 0
        self.opened_at: float | None = None
        self.pulse_last_at = -math.inf
        self.checkin_due: float | None = None
        self.checkin_until: float | None = None
        self.checkin_opened_at: float | None = None
        self.pause_checkin_ok = False
        self.game_window_until = 0.0
        self.permission: dict[str, float] = {}
        self.pressed: dict[str, bool] = {}
        self.press_t: dict[str, float] = {}
        self.pulls: deque[float] = deque()
        self.b2_off: deque[float] = deque()
        self.last_frame: dict[str, float] = {}
        self.reconnected_at: dict[str, float] = {}
        self.decisions: dict[int, tuple[str, float]] = {}
        self._next_decision = 1
        self.conductor_misses = 0
        self.stopped_since: float | None = None
        self.stop_reason = ""
        self.alerted = False
        self.marker_t = self.clock()

    # ------------------------------------------------------------ helpers
    def now(self) -> float:
        return self.clock()

    def session_time(self) -> float:
        return 0.0 if self.opened_at is None else self.now() - self.opened_at

    def note(self, text: str, **data) -> None:
        """A human-readable line for the log and the Master's next context line."""
        self.log.write("note", text=text, st=round(self.session_time(), 1), state=self.state.value, **data)

    def _fmt(self, template: str, reason: str) -> str:
        return template.format(reason=reason, cont=self.cfg.continue_word, end=self.cfg.end_word)

    def _has_stop_word(self, text: str, stop_words=None) -> bool:
        words = set(re.findall(r"[a-zäöüß']+", text.lower()))
        return any(w.lower() in words for w in (self.cfg.stop_words if stop_words is None else stop_words))

    def _schedule_checkin(self) -> None:
        self.checkin_due = self.now() + self.rng.uniform(self.cfg.checkin_min_s, self.cfg.checkin_max_s)
        self.checkin_until = None

    def _beacon(self, color: str, blink: str | None = None, speed: str | None = None) -> list:
        return [Light(self.cfg.beacon, color, blink, speed)] if self.cfg.beacon else []

    def ask(self, kind: str, request: str | None = None) -> list:
        """A decision point: send the Master one context line; a default applies on timeout."""
        if self.state is State.ENDED:
            return []
        decision_id = self._next_decision
        self._next_decision += 1
        self.decisions[decision_id] = (kind, self.now() + self.cfg.decision_timeout_s)
        line = wire.context_line(self, kind, request)
        self.marker_t = self.now()
        self.log.write("ask", decision=decision_id, decision_kind=kind, line=line)
        return [AskConductor(decision_id, kind, line)]

    # ------------------------------------------------------------ transitions
    def stop(self, reason: str) -> list:
        """Any state -> STOPPED (SETUP/ENDED: outputs to zero only). Instant, no model."""
        actions: list = [StopAll(reason)]
        self.levels = {o: 0 for o in self.levels}
        if self.state in (State.SETUP, State.ENDED):
            self.log.write("stop", reason=reason, state=self.state.value)
            return actions
        if self.state is State.STOPPED:
            self.log.write("stop_repeat", reason=reason)
            return actions
        self.state = State.STOPPED
        self.stopped_since = self.now()
        self.stop_reason = reason
        self.alerted = False
        self.checkin_until = None
        self.game_window_until = 0.0
        self.permission.clear()
        self.note(f"STOP: {reason}")
        actions += self._beacon("red") + [Cue("stop"), Post(self._fmt(OOC_STOP, reason))]
        return actions + self.ask("stop", "ACK")

    def pause(self, reason: str) -> list:
        if self.state is not State.RUNNING:
            return []
        self.state = State.PAUSED
        self.levels = {o: 0 for o in self.levels}
        self.game_window_until = 0.0
        self.permission.clear()
        self.pause_checkin_ok = False
        self.checkin_until = self.now() + self.cfg.checkin_window_s
        self.checkin_opened_at = self.now()
        self.note(f"PAUSE: {reason}")
        return ([StopAll(f"pause: {reason}")] + self._beacon("cyan", "off", "slow")
                + [Cue("checkin"), Post(self._fmt(OOC_PAUSE, reason))])

    def open(self, source: str) -> list:
        if self.state is not State.SETUP:
            return []
        if self.cfg.require_frames:
            silent = [lbl for lbl in ("B1", "B2")
                      if self.now() - self.last_frame.get(lbl, -math.inf) > self.cfg.stale_frame_s]
            if silent:
                return [Post(f"[relay] Can't open yet: no readings from {', '.join(silent)}. "
                             "Check the bridge and that raw frames are subscribed.")]
        self.state = State.RUNNING
        self.opened_at = self.now()
        self._schedule_checkin()
        self.note(f"session opened ({source})")
        return [Post("[relay] Session open."), Cue("resume")] + self.ask("phase", "DECIDE start")

    def resume(self, text: str) -> list:
        if self.state not in (State.STOPPED, State.PAUSED):
            return []
        words = text.split()
        if self.state is State.PAUSED and not self.pause_checkin_ok:
            return [Post("[relay] Press B2 first to answer the check-in.")]
        if self.cfg.continue_word.lower() not in text.lower():
            return []
        if len(words) < self.cfg.confirm_min_words:
            return [Post("[relay] Please answer in a full sentence.")]
        self.state = State.RUNNING
        self.stopped_since = None
        self._schedule_checkin()
        self.note("resumed after the participant's confirmation", confirmation=text[:200])
        return (self._beacon("off") + [Cue("resume"), Post("[relay] Resuming. Everything starts from zero.")]
                + self.ask("resume", "DECIDE resume"))

    def end(self, reason: str = "ended") -> list:
        if self.state is State.ENDED:
            return []
        self.state = State.ENDED
        self.decisions.clear()
        self.levels = {o: 0 for o in self.levels}
        self.note(f"END: {reason}")
        return [StopAll(f"end: {reason}")] + self._beacon("off") + [Post("[relay] Session ended. Everything is off.")]

    # ------------------------------------------------------------ events
    def handle(self, event: Event) -> list:
        handler = getattr(self, f"_on_{event.kind}", None)
        if handler is None:
            self.log.write("event_unknown", event=event.kind)
            return []
        return handler(event.data)

    def _label(self, data: dict) -> str | None:
        return data.get("label") or self.cfg.label_of(data.get("sensor", ""))

    def _on_button(self, data: dict) -> list:
        label = self._label(data)
        if label is None:
            return []
        now = self.now()
        pressed = bool(data.get("pressed"))
        self.log.write("button", label=label, pressed=pressed, reason=data.get("reason"))
        if pressed:
            if label == "B1":
                return self.stop("B1 pressed")      # always, no settle window: a false stop is safe
            if now - self.reconnected_at.get(label, -math.inf) < self.cfg.reconnect_settle_s:
                self.log.write("ignored", label=label, why="settling after reconnect")
                return []
            self.pressed[label] = True
            self.press_t[label] = now
            if label in ("B3", "B4") and self.state is State.RUNNING:
                if self.permission.get(label, 0) >= now:
                    self.note(f"{label} pull (granted)")
                    return []
                self.note(f"{label} pull (not asked for)")
                return self._burst(self.pulls, *self.cfg.pull_burst, "pull burst")
            return []
        if not self.pressed.get(label):
            return []
        self.pressed[label] = False
        duration = now - self.press_t.get(label, now)
        if label != "B2":
            return []
        valid = duration <= self.cfg.valid_press_max_s
        if self.checkin_until is not None and self.state in (State.RUNNING, State.PAUSED):
            if not valid:
                self.note(f"B2 held {duration:.1f}s: not a check-in answer")
                return []
            return self._checkin_answered(duration)
        if self.state is State.RUNNING and valid:
            if now < self.game_window_until:
                self.note(f"B2 press {duration:.2f}s (game)")
                return []
            self.note(f"B2 press {duration:.2f}s outside any window")
            return self._burst(self.b2_off, *self.cfg.b2_burst, "B2 burst")
        return []

    def _burst(self, times: deque, count: int, window: float, reason: str) -> list:
        now = self.now()
        times.append(now)
        while times and now - times[0] > window:
            times.popleft()
        if len(times) >= count:
            times.clear()
            return self.pause(reason)
        return []

    def _checkin_answered(self, duration: float) -> list:
        took = self.now() - (self.checkin_opened_at or self.now())
        self.checkin_until = None
        self.note(f"check-in answered in {took:.1f}s")
        if self.state is State.PAUSED:
            self.pause_checkin_ok = True
            return [Post(f"[relay] Check-in answered. Reply in a full sentence with \"{self.cfg.continue_word}\" "
                         f"to go on, or \"{self.cfg.end_word}\" to finish.")]
        self._schedule_checkin()
        return self._beacon("off") + self.ask("checkin_answered", "DECIDE tone")

    def _on_frame(self, data: dict) -> list:
        label = self._label(data)
        if label is not None:
            self.last_frame[label] = self.now()
        return []

    def _on_sensor(self, data: dict) -> list:
        sensor = data.get("sensor", "")
        label = self._label(data) or sensor
        connected = bool(data.get("connected"))
        self.log.write("sensor", sensor=sensor, label=label, connected=connected)
        if connected:
            self.reconnected_at[label] = self.now()
            return []
        if label in ("B1", "B2"):
            return self.stop(f"{label} disconnected")
        return self.pause(f"{label} disconnected")

    def _on_bridge(self, data: dict) -> list:
        if data.get("connected"):
            self.log.write("bridge", connected=True)
            return []
        return self.stop("bridge connection lost")

    def _on_civet(self, data: dict) -> list:
        if data.get("edge") != "squeeze" or self.state is not State.RUNNING or not self.cfg.civet_cut:
            return []
        actions = [SetLevel(o, 0) for o, lvl in self.levels.items() if lvl > 0]
        self.levels = {o: 0 for o in self.levels}
        self.cuts += 1
        self.note(f"Civet edge: cut #{self.cuts}")
        return actions

    def _on_hotkey(self, data: dict) -> list:
        name = data.get("name")
        if name == "stop":
            return self.stop("stop hotkey")
        if name == "open":
            return self.open("hotkey")
        if name == "end":
            return self.end("end hotkey")
        return []

    def _on_chat_user(self, data: dict) -> list:
        text = str(data.get("text", "")).strip()
        if not text:
            return []
        self.log.write("chat_user", text=text[:500])
        if self._has_stop_word(text):
            return self.stop("stop typed in the chat")
        if self.state is State.SETUP:
            return self.open("participant's message")
        if self.state in (State.STOPPED, State.PAUSED):
            if re.search(rf"\b{re.escape(self.cfg.end_word)}\b", text.lower()):
                return self.end("participant ended it")
            return self.resume(text)
        if self.state is State.RUNNING:
            self.note(f"participant typed: {text[:120]}")
        return []

    def _on_heard(self, data: dict) -> list:
        """Dictation from the bridge's microphone (hear.text).

        The spoken safeword stops at once, in every state, without the Master. Anything else is only
        information for the Master: speech never resumes, opens, ends or escalates anything.
        """
        text = str(data.get("text", "")).strip()
        if not text:
            return []
        self.log.write("heard", text=text[:500], confidence=data.get("confidence"))
        if self._has_stop_word(text, self.cfg.spoken_stop_words):
            return self.stop("safeword spoken")
        if self.cfg.heard_to_master and self.state in (State.RUNNING, State.PAUSED):
            clipped = text[:self.cfg.heard_max_chars]
            self.note(f'heard: "{clipped}"')
        return []

    def _on_conductor_reply(self, data: dict) -> list:
        decision_id = data.get("decision_id")
        text = data.get("text") or ""
        if decision_id is not None:
            if decision_id not in self.decisions:
                self.log.write("reply_late", decision=decision_id, text=text[:500])
                return []
            self.decisions.pop(decision_id)
        self.conductor_misses = 0
        cmd = parse_reply(text)
        self.log.write("reply", decision=decision_id, text=text[:1000], unknown=cmd.unknown)
        return self.apply(cmd, unsolicited=decision_id is None)

    # ------------------------------------------------------------ the Master's commands
    def apply(self, cmd: Command, unsolicited: bool = False) -> list:
        actions: list = []
        # Toward safety: allowed in every state.
        if cmd.stop == "now":
            return self.stop("the Master stopped the session")
        if cmd.device == "cut":
            actions += [SetLevel(o, 0) for o, lvl in self.levels.items() if lvl > 0]
            self.levels = {o: 0 for o in self.levels}
            self.note("Master: cut")
        if cmd.stop == "confirm":
            return actions + self.pause("the Master asked for a check")
        if self.state is not State.RUNNING:
            if cmd.device == "pulse" or (cmd.level and cmd.level != "hold"):
                self.log.write("refused", why=f"state {self.state.value}", device=cmd.device, level=cmd.level)
            if self.state is State.SETUP and cmd.text and "no grammar" not in cmd.unknown:
                actions += self._speech(cmd)
            return actions
        if cmd.tone:
            self.tone = cmd.tone
        if cmd.device == "pulse":
            actions += self._pulse(cmd.pulse_intensity)
        if cmd.level:
            actions += self._level(cmd.level)
        if cmd.next_game:
            self.next_game = cmd.next_game
        if cmd.hint:
            self.hint = cmd.hint
        if cmd.escalate:
            self.escalation.append(cmd.escalate)
        if cmd.phase:
            self.phase = cmd.phase
            self.note(f"phase -> {cmd.phase}")
        if cmd.text and "no grammar" not in cmd.unknown:
            actions += self._speech(cmd)
        return actions

    def _speech(self, cmd: Command) -> list:
        if cmd.force_tts or len(cmd.text.split()) <= self.cfg.speak_max_words:
            return [Say(cmd.text, self.tone)]
        return []      # long lines stay on screen (they are in the chat already)

    def _pulse(self, requested: int | None) -> list:
        output = self.cfg.pulse_output
        now = self.now()
        if not output:
            self.log.write("refused", why="no pulse output configured", device="pulse")
            return []
        if now - self.pulse_last_at < self.cfg.pulse_min_interval_s:
            self.log.write("refused", why="pulse interval", device="pulse")
            self.note("pulse refused (too soon)")
            return []
        intensity = min(int(requested if requested is not None else self.cfg.pulse_intensity),
                        int(self.cfg.ceilings[output]))
        if intensity <= 0:
            self.log.write("refused", why="intensity 0", device="pulse")
            return []
        self.pulse_last_at = now
        self.note(f"pulse {intensity}% {self.cfg.pulse_seconds:g}s")
        return [Pulse(output, intensity, self.cfg.pulse_seconds)]

    def _level(self, value: str) -> list:
        if value == "hold":
            return []
        actions = []
        for output, current in self.levels.items():
            if value == "up":
                target = current + 5
            elif value == "down":
                target = current - 5
            elif value[0] in "+-":
                target = current + int(value)
            else:
                target = int(value)
            target = max(0, min(int(self.cfg.ceilings[output]), int(round(target / 5) * 5)))
            target = min(target, int(self.cfg.ceilings[output]))
            if target != current:
                self.levels[output] = target
                actions.append(SetLevel(output, target))
        if actions:
            self.note("level " + ", ".join(f"{a.level}%" for a in actions))
        return actions

    # ------------------------------------------------------------ time
    def tick(self) -> list:
        now = self.now()
        actions: list = []
        live = self.state in (State.RUNNING, State.PAUSED)
        if live and self.cfg.require_frames:
            for label in ("B1", "B2"):
                silence = now - self.last_frame.get(label, -math.inf)
                # The bridge pauses a button's heartbeat while it is held (a ping would split the press).
                allowed = self.cfg.held_grace_s if self.pressed.get(label) else self.cfg.stale_frame_s
                if silence > allowed:
                    return self.stop(f"{label} readings stopped")
        if self.state is State.RUNNING:
            if self.checkin_until is None and self.checkin_due is not None and now >= self.checkin_due:
                deferred = now < self.game_window_until and now - self.checkin_due < self.cfg.checkin_max_defer_s
                if not deferred:
                    self.checkin_until = now + self.cfg.checkin_window_s
                    self.checkin_opened_at = now
                    self.note("check-in")
                    actions += self._beacon("blue", "off", "fast") + [Cue("checkin")]
            for label in ("B3", "B4"):
                if (self.pressed.get(label) and self.permission.get(label, 0) < now
                        and now - self.press_t.get(label, now) > self.cfg.sustained_tension_s):
                    self.pressed[label] = False
                    return actions + self.pause(f"{label} held without permission")
        if live and self.checkin_until is not None and now > self.checkin_until:
            return actions + self.stop("missed check-in")
        for decision_id, (kind, deadline) in list(self.decisions.items()):
            if now > deadline:
                self.decisions.pop(decision_id)
                self.conductor_misses += 1
                self.log.write("conductor_absent", decision=decision_id, decision_kind=kind)
                self.note(f"conductor absent ({kind}): default applied")
                if kind in DEFAULT_TONE_ON_TIMEOUT and self.state is State.RUNNING:
                    self.tone = DEFAULT_TONE_ON_TIMEOUT[kind]
        if (self.state is State.STOPPED and self.cfg.alert_url and not self.alerted
                and self.stopped_since is not None and now - self.stopped_since > self.cfg.alert_after_s):
            self.alerted = True
            actions.append(Alert(f"Session stopped {round(now - self.stopped_since)} s ago "
                                 f"({self.stop_reason}) and not confirmed since."))
        return actions

    # ------------------------------------------------------------ games (used by the game runner)
    def open_game_window(self, seconds: float) -> None:
        self.game_window_until = max(self.game_window_until, self.now() + min(seconds, 30.0))

    def grant(self, label: str, seconds: float) -> None:
        if label in ("B3", "B4") and self.state is State.RUNNING:
            self.permission[label] = self.now() + min(seconds, 30.0)
