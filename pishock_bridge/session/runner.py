"""A session running inside the bridge.

One thread with its own asyncio loop. It never waits for the Master: the
state machine runs on the clock (every 50 ms) and on the bridge's events, and
the Master is asked in the background at decision points; its reply comes
back as an event whenever it arrives.

The stop path doesn't depend on any of this. B1 is also handled by the hub
itself, on the main thread, before the event reaches the session (see
``HubCore._session_b1``); here a stop runs first in every batch of actions,
and each of its steps (levels released, PiShock STOP, audio silenced) runs on
its own, so one failing can't keep the others from running. A bug in the
session's own code stops everything and keeps the loops running. If the loop
itself stalls, the hub's watchdog releases every session level.
"""
from __future__ import annotations

import asyncio
import collections
import concurrent.futures
import datetime as _dt
import json
import threading
import time
from pathlib import Path
from typing import Callable

from ..models import config_directory
from .actions import (AskConductor, Countdown, Cue, Event, GameNote, Light, Metronome, Pattern, Post, Prepare,
                      Pulse, Say, SetLevel, SkipSpeech, StopAll, Voice)
from .config import SessionConfig
from .core import State, StateCore
from .ledger import Ledger
from .library import SavedGames, games_path
from .sessionlog import SessionLog
from .template import Template, brief

TICK_S = 0.05
SOURCE = "session"
CUE_NAMES = {"stop": "stop", "checkin": "checkin", "count": "count", "countdown": "count", "tick": "tick",
             "click": "tick", "resume": None}
WORDS = ("close", "zero", "hold")


def sessions_dir() -> Path:
    return config_directory() / "sessions"


def history_path() -> Path:
    return config_directory() / "session_history.json"


def ledger_path() -> Path:
    return config_directory() / "session_ledger.json"


def failure_reason(exc: BaseException) -> str:
    """The Master's four reasons: not connected / refused / no answer (timeout) / device error."""
    text = str(exc)
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)) or "timed out" in text.lower():
        return "no answer (timeout)"
    if isinstance(exc, ConnectionError) or "not connected" in text.lower() or "not available" in text.lower():
        return "not connected"
    if isinstance(exc, (PermissionError, LookupError)):
        return f"refused: {text[:80]}"
    return f"device error: {type(exc).__name__}: {text[:80]}"


def refusal_reason(text: str) -> str:
    low = text.lower()
    if "not connected" in low or "disconnected" in low:
        return "not connected"
    if "timeout" in low or "timed out" in low:
        return "no answer (timeout)"
    return f"refused: {text[:80]}"


class SessionRunner:
    def __init__(self, hub, cfg: SessionConfig, template: Template, conductor=None,
                 clock: Callable[[], float] = time.perf_counter, rng=None, log_path: Path | None = None,
                 history: dict | None = None, ledger: Ledger | None = None, saved: SavedGames | None = None):
        self.hub = hub
        self.cfg = cfg
        self.template = template
        self.clock = clock
        started = _dt.datetime.now()
        self.started_wall = started
        cfg.chat_title = started.strftime("%Y-%m-%d %H:%M")
        if log_path is None:
            log_path = sessions_dir() / f"{started.strftime('%Y-%m-%d_%H-%M-%S')}.jsonl"
        self.log = SessionLog(log_path, clock)
        self.history = history if history is not None else self._load_history()
        self.ledger = ledger if ledger is not None else Ledger.load(ledger_path())
        self.saved = saved if saved is not None else SavedGames(games_path())
        self.core = StateCore(cfg, self.log, clock, rng, template, self.history, self.ledger, self.saved)
        if conductor is None:
            from .chat import OpenWebUIConductor
            conductor = OpenWebUIConductor(cfg)
        self.conductor = conductor
        self.b1 = (cfg.buttons.get("B1") or "").lower()
        self.loop: asyncio.AbstractEventLoop | None = None
        self.thread: threading.Thread | None = None
        self.alive_at = time.monotonic()
        self.error: str | None = None
        self.chat_url: str | None = None
        self.phase_note = "starting"
        self.dry_run = type(conductor).__name__ == "ScriptedConductor"
        self.transcript: collections.deque = collections.deque(maxlen=200)   # (clock, who, text)
        self.last_pulse: dict | None = None        # the display's shocker panel
        # Sound and voice calls run here, one after the other, never on the session's own loop: a busy voice
        # engine (a model loading) once held the whole session, and Stop/End from the page waited behind it.
        self._audio = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="SessionAudio")
        # Patterns too (an audio file is read and converted first): never on the session's loop.
        self._patterns = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="SessionPatterns")
        # What became of every spoken line: id -> {"text", "who", "tag", "at"}, until the player reports it
        self._lines: collections.OrderedDict = collections.OrderedDict()
        self._lines_lock = threading.Lock()
        self._early: collections.OrderedDict = collections.OrderedDict()   # reported before we knew the id
        self.last_voice: dict | None = None
        self.dirty = False                         # something happened since the last published snapshot
        self._offline: set | None = None            # outputs not connected at the last look
        self._outputs_checked_at = 0.0
        self._tasks: set = set()
        self._stop = threading.Event()
        self._started = threading.Event()
        self._sink = None

    # ------------------------------------------------------------ control (any thread)
    def start(self) -> None:
        self.thread = threading.Thread(target=self._thread_main, daemon=True, name="Session")
        self.thread.start()
        self._started.wait(5)

    def hotkey(self, name: str) -> None:
        """stop / open / end from the Session page."""
        if name == "stop":
            self.hard_stop("stopped on the Session page")   # at once, from this thread too
        self.feed_threadsafe(Event("hotkey", {"name": name}))

    def feed_threadsafe(self, event: Event) -> None:
        loop = self.loop
        if loop is not None:
            try:
                asyncio.run_coroutine_threadsafe(self.feed(event), loop)
            except RuntimeError:
                pass

    def close(self, wait: float = 3.0) -> None:
        self._stop.set()
        if self.thread is not None:
            self.thread.join(timeout=wait)

    @property
    def running(self) -> bool:
        return self.thread is not None and self.thread.is_alive() and not self._stop.is_set()

    def snapshot(self) -> dict:
        core = self.core
        now = core.now()
        run = core.game_run
        return {
            "state": core.state.value, "phase": core.phase, "phase_id": core.phase_id,
            "session_s": round(core.session_time()), "minutes": self.template.minutes,
            "template": self.template.title,
            # during a count-in no time left: next to the spoken count it was a second, different number
            "game": core.game, "game_left_s": (round(run.ends_at - now) if run and now >= run.starts_at else None),
            "levels": {self.cfg.output_name(o): lvl for o, lvl in core.levels.items()},
            "next_checkin_s": (round(core.checkin_due - now) if core.checkin_due and core.state is State.RUNNING
                               and core.checkin_until is None else None),
            "checkin_open": core.checkin_until is not None,
            "question_open": core.truth_question if core.truth_until is not None else None,
            "prelude": core.prelude,
            "cuts": core.cuts, "stop_reason": core.stop_reason if core.state is State.STOPPED else "",
            "results": [r for r in core.results[-5:]], "misses": core.conductor_misses,
            "waiting_for_master": bool(core.decisions), "chat_url": self.chat_url, "error": self.error,
            "latency_s": round(getattr(self.conductor, "last_latency", None) or 0, 1) or None,
            "dry_run": self.dry_run,
            "tone": core.tone, "line": core.line, "lines": list(core.lines), "next_game": core.next_game,
            "game_progress": run.progress(now) if run else "",
            "offline": [o.name for o in self.cfg.outputs if not self._connected(o.id)],
            "pulse": self._pulse_panel(), "voice": self.last_voice,
            "game_describe": run.spec.describe if run else "", "game_seconds": run.spec.seconds if run else None,
            "card": self._card(now),
            "title": (dict(core.title, shown_s=round(now - core.title["shown_at"])) if core.title else None),
            "yesno": bool(core.truth_yesno and core.truth_until is not None),
            "yesno_presses": len(core.yesno_presses),
            "mic_confirmed": core.mic_confirmed,
            "heard": ({"text": core.heard_last["text"], "how": core.heard_last["how"]}
                      if core.heard_last and now - core.heard_last["at"] < 15 else None),
            "buttons": self._buttons(), "display": list(getattr(self.template, "display", []) or []),
            "ledger": {"debt": self.ledger.debt, "points": self.ledger.points,
                       "debt_threshold": self.cfg.debt_threshold, "points_threshold": self.cfg.points_threshold},
            "round": core.round,
            "wish": list(core.truth_wish) if core.truth_wish is not None and core.truth_until is not None else None,
            "patterns": {self.cfg.output_name(o): p for o, p in core.patterns_now.items()},
            "screen": [{"who": who, "text": text} for _t, who, text in list(self.transcript)[-12:]],
        }

    def _pulse_panel(self) -> dict | None:
        """The shocker for the display: its name, whether it is connected, and the last pulse with its result."""
        output = next((o for o in self.cfg.outputs if o.role == "pulse" and o.ceiling > 0), None)
        if output is None:
            return None
        last = self.last_pulse
        return {"name": output.name, "connected": self._connected(output.id),
                "last": None if last is None else {"intensity": last["intensity"], "seconds": last["seconds"],
                                                   "result": last["result"],
                                                   "ago_s": round(time.monotonic() - last["at"])}}

    def _card(self, now: float) -> dict | None:
        """The card for the display: while it stands, and its result for a few seconds after."""
        card = self.core.card
        if card is None:
            return None
        if card.ended and not (card.result and card.ended_at is not None and now - card.ended_at < 8):
            return None
        if card.ended:
            state = "done"
        elif card.ready_until is not None:
            state = "ready"
        elif card.game:
            state = "game"
        elif card.run is not None:
            state = "checking"
        else:
            state = "standing"
        run = card.run
        return {"text": card.text, "state": state, "game": card.game,
                "rule": card.check.rule() if card.check else "",
                "progress": run.progress(now) if run is not None else "",
                "left_s": (max(0, round(run.ends_at - now)) if run is not None and run.result is None
                           and now >= run.starts_at and run.spec.kind != "hold" else None),
                "result": dict(card.result) if card.result else None}

    def _connected(self, output_id: str) -> bool:
        check = getattr(self.hub, "output_connected", None)
        try:
            return True if check is None else bool(check(output_id))
        except Exception:
            return False

    def _buttons(self) -> list[dict]:
        """B1..B4 and the civet as the participant needs them: name, connected, held, and what it does now."""
        core, cfg = self.core, self.cfg
        run, state = core.game_run, core.state
        devices = getattr(getattr(self.hub, "ble_manager", None), "devices", {}) or {}
        status = getattr(self.hub, "dg_status", {}) or {}
        out = []
        for label, sensor in [(b, cfg.buttons.get(b, "")) for b in ("B1", "B2", "B3", "B4")] + [("civet", cfg.civet)]:
            if not sensor:
                continue
            address = sensor.split(":", 1)[1]                    # "pawprint:AA:BB:..." / "civet:AA:BB:..."
            device = devices.get(address.upper())
            if label == "B1":
                role = "STOP. Always. (twice: pause)"
            elif label == "B2":
                card = core._card_owns("B2") if state is State.RUNNING else None
                if core.checkin_until is not None:
                    role = "PRESS NOW: check-in"
                elif core.title is not None and state is State.RUNNING:
                    role = f"PRESS NOW: ready for {core.title['name']}"
                elif core.truth_wish is not None and core.truth_until is not None:
                    role = "PRESS NOW: your wish's number"
                elif core.truth_yesno and core.truth_until is not None:
                    role = "PRESS NOW: once = yes, twice = no"
                elif card is not None and card.ready_until is not None:
                    role = "PRESS NOW: ready for the card"
                elif card is not None and card.run is not None:
                    role = {"still": "DON'T PRESS (card)", "hold": "HOLD (card)",
                            "count": "PRESS (card)"}.get(card.run.spec.kind, "card")
                elif state is State.SETUP:
                    role = "press to open the session"
                elif state is State.PAUSED:
                    role = "hold 2 s to go on"
                elif run is not None and run.spec.b2:
                    role = f"press: {run.spec.name}"
                else:
                    role = "answers check-ins"
            elif label in ("B3", "B4") and state is State.RUNNING and core._card_owns(label) is not None:
                role = "DON'T PULL (card)"
            elif label in ("B3", "B4"):
                role = f"PULL: {run.spec.name}" if run is not None and run.spec.pulls else "don't pull now (it pauses)"
            else:
                role = ("don't squeeze: a squeeze is a miss" if run is not None and run.spec.grade == "cuts"
                        else "a squeeze cuts everything")
            out.append({"label": label, "name": device.label if device else address, "role": role,
                        "connected": status.get(address.upper()) == "Connected", "held": bool(core.held.get(label)),
                        "pressed_ago": (round(core.now() - core.press_t[label], 2) if label in core.press_t
                                        else None)})
        return out

    def _say(self, who: str, text: str) -> None:
        self.transcript.append((time.monotonic(), who, str(text)[:4000]))   # whole replies, not the first lines

    def typed(self, text: str) -> None:
        """The participant typed on the Session page (dry runs, or as well as the chat)."""
        text = str(text or "").strip()
        if text:
            self._say("participant", text)
            self.feed_threadsafe(Event("chat_user", {"text": text}))

    # ------------------------------------------------------------ the stop path
    def hard_stop(self, reason: str) -> None:
        """Every session level to zero, PiShock STOP, audio silenced. Each step on its own; never raises."""
        steps = (("release", lambda: self.hub.release(SOURCE)),
                 ("release zaps", lambda: self.hub.release(SOURCE + "-pulse")),
                 ("pishock stop", lambda: self.hub.pishock_stop(reason=f"session: {reason}")),
                 ("audio", lambda: self.hub.play_stop()))
        for name, step in steps:
            try:
                step()
            except Exception as exc:
                self._safe_log("stop_step", step=name, error=f"{type(exc).__name__}: {str(exc)[:200]}")

    def _safe_log(self, kind: str, **data) -> None:
        try:
            self.log.write(kind, **data)
        except Exception:
            pass

    # ------------------------------------------------------------ execution
    def execute(self, actions: list) -> None:
        for action in [a for a in actions if isinstance(a, StopAll)]:
            self._safe_log("action", action="stop_all", reason=action.reason)
            self.hard_stop(action.reason)
        for action in actions:
            if isinstance(action, StopAll):
                continue
            self._safe_log("action", action=type(action).__name__, detail=dict(vars(action)))
            try:
                self._do(action)
            except Exception as exc:
                self._safe_log("error", where=type(action).__name__, error=f"{type(exc).__name__}: {str(exc)[:300]}")
                if isinstance(action, (SetLevel, Pulse)):
                    self._failed(action, failure_reason(exc))

    def _failed(self, action, why: str) -> None:
        what = "pulse" if isinstance(action, Pulse) else "level"
        if what == "pulse" and self.last_pulse:
            self.last_pulse["result"] = f"failed: {why}"
        self.core.handle(Event("action_failed", {"what": what, "output": self.core.output_name(action.output),
                                                 "why": why}))

    def _do(self, action) -> None:
        hub = self.hub
        if isinstance(action, SetLevel):
            hub.session_level(action.output, action.level)
            if action.level > 0 and not self._connected(action.output):
                # Held, and set once the device is back; but nothing is felt now, and the Master must know.
                self._failed(action, "not connected (set when it reconnects)")
        elif isinstance(action, Pulse):
            self.last_pulse = {"output": self.core.output_name(action.output), "intensity": action.intensity,
                               "seconds": action.seconds, "at": time.monotonic(), "result": "sent"}
            if not self._connected(action.output):
                raise ConnectionError("not connected")
            future = hub.session_pulse(action.output, action.intensity, action.seconds)
            if future is not None and hasattr(future, "add_done_callback"):
                future.add_done_callback(lambda f, a=action: self._pulse_done(a, f))
        elif isinstance(action, Pattern):
            self._pattern(action)
        elif isinstance(action, Light):
            hub.sensor_light(action.sensor, action.color, action.blink, action.speed or "slow")
        elif isinstance(action, (Cue, Say, SkipSpeech, Metronome, Countdown, Prepare, Voice)):
            self._audio_call(action)
        elif isinstance(action, GameNote):
            text = f"[bridge] Game: {action.name} ({action.seconds:g} s). {action.describe}"
            self._say("bridge", text)
            self._spawn(self._safe("post", self.conductor.post(text)))
        elif isinstance(action, Post):
            self._say("bridge", action.text)
            self._spawn(self._safe("post", self.conductor.post(action.text)))
        elif isinstance(action, AskConductor):
            self._spawn(self._ask(action))

    def _pattern(self, action: Pattern) -> None:
        def run():
            try:
                self.hub.session_pattern(action.output, action.key, action.audio)
            except Exception as exc:
                self._safe_log("error", where="Pattern", error=f"{type(exc).__name__}: {str(exc)[:300]}")
                self.feed_threadsafe(Event("action_failed", {"what": "pattern", "output": self.core.output_name(
                    action.output), "why": f"{action.label}: {failure_reason(exc)}"}))
        try:
            self._patterns.submit(run)
        except RuntimeError:
            pass

    def _audio_call(self, action) -> None:
        """Hand a sound or voice action to the audio thread; errors are logged there, never raised here."""
        hub = self.hub

        def run():
            try:
                if isinstance(action, Cue):
                    name = CUE_NAMES.get(action.name, action.name)
                    if name:
                        hub.play_sound(name)
                elif isinstance(action, Say):
                    self._line_sent(action, hub.play_speak(action.text, action.tone))
                elif isinstance(action, SkipSpeech):
                    with self._lines_lock:
                        ids = [i for i, line in self._lines.items() if line["tag"] == action.tag]
                    if ids:
                        hub.play_skip(ids)
                elif isinstance(action, Metronome):
                    if action.bpm:
                        hub.play_metronome("start", bpm=action.bpm, seconds=action.seconds or None)
                    else:
                        hub.play_metronome("stop")
                elif isinstance(action, Countdown):
                    hub.play_countdown("start", start=action.start, interval_s=1.0, zero=True,
                                       wait_s=min(3.0, action.start - 1.0))
                elif isinstance(action, Prepare):
                    # one take each in a session: the voice model shares the graphics card with the Master
                    hub.play_prepare([{"text": text, "tone": tone} for tone, text in action.lines], takes=1)
                elif isinstance(action, Voice):
                    hub.play_voice(action.name)
            except Exception as exc:
                self._safe_log("error", where=type(action).__name__, error=f"{type(exc).__name__}: {str(exc)[:300]}")
                if isinstance(action, Say):
                    self._voice_result({"text": action.text, "who": "bridge" if action.ooc else "Master",
                                        "at": time.monotonic()}, "failed", f"{type(exc).__name__}: {str(exc)[:120]}")
        try:
            self._audio.submit(run)
        except RuntimeError:            # shut down (the session is over)
            pass

    # ------------------------------------------------------------ what was really heard
    def _line_sent(self, action: Say, answer) -> None:
        """Remember a line under the player's id (audio thread)."""
        line = {"text": action.text, "who": "bridge" if action.ooc else "Master", "tag": action.tag,
                "at": time.monotonic()}
        if not isinstance(answer, dict):
            return
        if not answer.get("queued", True):
            self._voice_result(line, "failed", str(answer.get("reason") or "not queued"))
            return
        if answer.get("speech") is None:
            return
        with self._lines_lock:
            early = self._early.pop(answer["speech"], None)
            if early is None:
                self._lines[answer["speech"]] = line
                while len(self._lines) > 200:
                    self._lines.popitem(last=False)
        if early is not None:
            self._line_reported(line, early)

    def _on_spoken(self, data: dict) -> None:
        """play.spoken: a line is over. Lines of other sources (a scene, the Voice page) aren't ours."""
        speech = data.get("id")
        if speech is None:
            return
        with self._lines_lock:
            line = self._lines.pop(speech, None)
            if line is None:
                self._early[speech] = dict(data)
                while len(self._early) > 50:
                    self._early.popitem(last=False)
                return
        self._line_reported(line, data)

    def _line_reported(self, line: dict, data: dict) -> None:
        error = data.get("error")
        if error in ("stopped", "skipped"):
            self._voice_result(line, error)
        elif error:
            self._voice_result(line, "failed", str(error)[:120])
        elif data.get("interrupted"):
            self._voice_result(line, "cut off", "another sound had to be heard")
        else:
            self._voice_result(line, "played")

    def _voice_result(self, line: dict, result: str, why: str = "") -> None:
        self.last_voice = {"text": line["text"], "who": line["who"], "result": result, "why": why}
        self.feed_threadsafe(Event("voice", {**self.last_voice, "wait_s": round(time.monotonic() - line["at"], 1)}))

    def _spawn(self, coro) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _safe(self, what: str, coro) -> None:
        try:
            await coro
        except Exception as exc:
            self._safe_log("error", where=what, error=f"{type(exc).__name__}: {str(exc)[:300]}")

    async def _ask(self, ask: AskConductor) -> None:
        self._say("bridge", ask.line)
        try:
            reply = await asyncio.wait_for(self.conductor.decide(ask.line),
                                           timeout=self.cfg.decision_timeout_s + 50)
        except Exception as exc:
            self._safe_log("conductor_error", decision=ask.decision_id, error=f"{type(exc).__name__}: {exc}"[:300])
            return
        if reply is None:
            self._report_stopped(ask.decision_id)
        if reply is not None:
            self._say("Master", reply)
            await self.feed(Event("conductor_reply", {"decision_id": ask.decision_id, "text": reply}))

    def _report_stopped(self, decision) -> None:
        """The conductor gave up on a reply and stopped its generation: say so (session log, Activity log)."""
        stopped = getattr(self.conductor, "stopped", None)
        if not stopped:
            return
        what = stopped[-1]
        self._safe_log("conductor_stopped", decision=decision, how=what)
        try:
            self.hub.log(f"Session: the Master's reply was stopped on the server ({what})", source="session",
                         level="warn")
        except Exception:
            pass

    def _pulse_done(self, action, future) -> None:
        """The PiShock answers later: report a pulse that wasn't sent (from the PiShock thread)."""
        try:
            sent, text = future.result()
            why = None if sent else refusal_reason(str(text))
        except Exception as exc:
            why = failure_reason(exc)
        if self.last_pulse:
            self.last_pulse["result"] = f"failed: {why}" if why else "delivered"
        if why:
            self.feed_threadsafe(Event("action_failed", {"what": "pulse", "why": why,
                                                         "output": self.core.output_name(action.output)}))

    async def feed(self, event: Event) -> None:
        self.dirty = True                  # the display gets the change at once, not at the next half second
        try:
            self.execute(self.core.handle(event))
        except Exception as exc:
            self._fail_safe(f"{event.kind}: {type(exc).__name__}: {exc}")

    def _fail_safe(self, what: str) -> None:
        """A bug must never leave outputs running: stop everything, then keep going."""
        self._safe_log("internal_error", error=what[:500])
        self.hard_stop("session internal error")
        try:
            actions = self.core.stop("session internal error")
            self.execute([a for a in actions if not isinstance(a, StopAll)])
        except Exception as exc:
            self._safe_log("internal_error", error=f"fail-safe: {type(exc).__name__}: {exc}"[:500])

    # ------------------------------------------------------------ bridge events -> session events
    def translate(self, topic: str, data: dict) -> Event | None:
        sensor = str((data or {}).get("sensor", "")).lower()
        if topic == "pawprint.button":
            if data.get("reason") == "disconnected":
                return Event("sensor", {"sensor": sensor, "connected": False}) if self.cfg.label_of(sensor) else None
            return Event("button", {"sensor": sensor, "pressed": bool(data.get("pressed"))})
        if topic == "pawprint.heartbeat":
            return Event("frame", {"sensor": sensor})
        if topic == "pawprint.link":
            return Event("sensor", {"sensor": sensor, "connected": not data.get("silent")})
        if topic == "civet.squeeze" and (not self.cfg.civet or sensor == self.cfg.civet.lower()):
            return Event("civet", {"edge": "squeeze"})
        if topic == "civet.relax" and data.get("reason") == "disconnected" and sensor == self.cfg.civet.lower():
            return Event("sensor", {"sensor": sensor, "connected": False})
        if topic == "hear.text":
            return Event("heard", dict(data))
        # hear.close/zero/hold: not used any more - the game's words are read from the whole sentence (hear.text)
        if topic == "hear.level":
            return Event("level", dict(data))
        if topic == "play.countdown" and data.get("n"):
            return Event("countdown", {"n": data["n"]})
        if topic == "play.metronome":
            return Event("metronome", dict(data))
        return None

    # ------------------------------------------------------------ loops
    def _thread_main(self) -> None:
        try:
            asyncio.run(self._main())
        except Exception as exc:
            self.error = f"{type(exc).__name__}: {exc}"
            self.hard_stop("session loop failed")
        finally:
            self.loop = None
            self._started.set()
            self._audio.shutdown(wait=False)
            self._patterns.shutdown(wait=False)
            try:
                self.hub.clear_patterns(SOURCE)     # the saved patterns come back when the session ends
            except Exception:
                pass
            self._save_history()
            try:
                self.log.close()
            except Exception:
                pass

    async def _main(self) -> None:
        self.loop = asyncio.get_running_loop()
        queue, self._sink = self.hub.bus.subscribe_async(self.loop, maxsize=5000)
        self._started.set()
        self.alive_at = time.monotonic()
        loops = [asyncio.create_task(self._tick_loop())]
        try:
            await self._open_chat()
            loops += [asyncio.create_task(self._bus_loop(queue)), asyncio.create_task(self._chat_loop())]
            while not self._stop.is_set() and self.core.state is not State.ENDED:
                await asyncio.sleep(0.1)
        finally:
            self.hub.bus.unsubscribe(self._sink)
            for task in loops:
                task.cancel()
            await asyncio.gather(*loops, return_exceptions=True)
            if self.core.state is not State.ENDED:
                self.execute(self.core.end("session closed"))
            if self._tasks:
                await asyncio.wait(list(self._tasks), timeout=2.0)
            for task in list(self._tasks):
                task.cancel()
            await asyncio.gather(*self._tasks, return_exceptions=True)
            await self._safe("conductor close", self.conductor.close())

    async def _open_chat(self) -> None:
        self.phase_note = "opening the session chat"
        try:
            await self.conductor.start()
            self.chat_url = self.conductor.url()
            for note in getattr(self.conductor, "notes", []):
                self._safe_log("chat_note", text=note)
        except Exception as exc:
            self.error = f"Open WebUI: {exc}"[:300]
            self._safe_log("chat_error", error=self.error)
            try:
                self.hub.log(f"Session: no chat with the Master ({self.error}); the session runs on its own rules",
                             source="session", level="warn")
            except Exception:
                pass
            self.phase_note = "no chat (the session runs on its own rules)"
            return
        voices = None
        try:
            loop = asyncio.get_running_loop()
            answer = await asyncio.wait_for(loop.run_in_executor(self._audio, self.hub.play_voice), timeout=3.0)
            voices = answer.get("voices")
        except Exception:
            pass                        # no voice list (voice off or busy): the brief goes without it
        self.phase_note = "waiting for the Master's opening"
        text = brief(self.template, self.cfg, voices, self.ledger, self.saved,
                     {o.id: self._connected(o.id) for o in self.cfg.outputs})
        self.core.brief_pending = True
        self._spawn(self._opening(text))

    async def _opening(self, text: str) -> None:
        self._say("bridge", text)
        try:
            reply = await asyncio.wait_for(self.conductor.decide(text), timeout=120)
        except Exception as exc:
            self._safe_log("conductor_error", decision="brief", error=f"{type(exc).__name__}: {exc}"[:300])
            reply = None
        if reply:
            self._say("Master", reply)
        await self.feed(Event("brief_reply", {"text": reply}))
        self.phase_note = "ready"
        if self.core.state is not State.SETUP:
            return                      # opened (or stopped) while the Master was still answering
        await self._safe("post", self.conductor.post(
            "[bridge] Ready. Get into position; press B2 (or type here) when you are, and the session opens."))

    async def _bus_loop(self, queue) -> None:
        while True:
            topic, data = await queue.get()
            if topic == "play.spoken":
                self._on_spoken(data or {})
                continue
            try:
                event = self.translate(topic, data or {})
            except Exception:
                event = None
            if event is not None:
                await self.feed(event)

    def _watch_outputs(self) -> None:
        """An output that drops or comes back during the session: the Master hears it, once each time."""
        now = time.monotonic()
        if now - self._outputs_checked_at < 1.0:
            return
        self._outputs_checked_at = now
        offline = {o.name for o in self.cfg.outputs if not self._connected(o.id)}
        if self._offline is not None and offline != self._offline:
            self.execute(self.core.handle(Event("outputs_changed", {
                "lost": sorted(offline - self._offline), "back": sorted(self._offline - offline)})))
        self._offline = offline

    async def _tick_loop(self) -> None:
        while True:
            self.alive_at = time.monotonic()
            try:
                self._watch_outputs()
                self.execute(self.core.tick())
            except Exception as exc:
                self._fail_safe(f"tick: {type(exc).__name__}: {exc}")
            await asyncio.sleep(TICK_S)

    async def _chat_loop(self) -> None:
        while True:
            try:
                items = await self.conductor.poll()
            except Exception as exc:
                self._safe_log("chat_error", error=f"{type(exc).__name__}: {exc}"[:300])
                items = []
            for role, text in items:
                self._say("participant" if role == "user" else "Master", text)
                if role == "user":
                    await self.feed(Event("chat_user", {"text": text}))
                elif role == "assistant":
                    await self.feed(Event("conductor_reply", {"decision_id": None, "text": text}))
            await asyncio.sleep(self.cfg.chat_poll_s)

    # ------------------------------------------------------------ history (best race counts)
    def _load_history(self) -> dict:
        try:
            return json.loads(history_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save_history(self) -> None:
        try:
            history_path().parent.mkdir(parents=True, exist_ok=True)
            history_path().write_text(json.dumps(self.history, indent=1), encoding="utf-8")
        except OSError:
            pass
