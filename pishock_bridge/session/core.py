"""StateCore: the session's state machine, run locally and in real time.

Events in, actions out. No I/O, no model, no waiting: the runner feeds it
events and calls ``tick()`` every 50 ms, then executes the returned actions.

Rules that never depend on the Master (the model):
* Any B1 press, the spoken safeword, a stop word typed in the chat, a missed
  check-in -> STOPPED: everything to zero; B1/B2 going silent or disconnecting -> PAUSED
  at once, PiShock STOP, audio silenced, the stop cue, and the bridge's own
  out-of-character line.
* Bursts (pulls, off-window B2), sustained tension, another sensor dropping,
  the Master's stop:confirm -> PAUSED: everything to zero, immediate check-in.
* Every level and pulse is clamped to the output's ceiling, and refused
  unless RUNNING.
* Leaving STOPPED or PAUSED needs the participant's own typed, full-sentence
  confirmation. The Master can stop or pause, never resume. Speech never
  opens, resumes, ends or escalates anything.
* A decision the Master doesn't answer in time gets the rule's default; the
  template's schedule and games run on without it.
* Check-ins are the bridge's own: it schedules them, and a missed one stops.
  The Master's truth-channel questions (ask:) are marked by the command, not
  by any phrase; one left unanswered for its window becomes an ordinary
  check-in. Check-ins and questions start with the Master's prelude (a voice
  line, never a trigger). Their answers are "truth" entries, kept apart from
  what is merely heard. ask:yesno is answered on B2 (once yes, twice no); while
  it is open B2 belongs to the answer and never counts toward a pause.
* Cards (cards.py): the Master's own tasks. A check the bridge measures
  stands; judge: scores only what isn't measured, within the current phase.
  While a card waits for "ready" or its check runs, its button belongs to it.
* The microphone counts as confirmed only once the bridge has heard clear
  speech, and only while readings keep arriving. Until then the checks and
  questions that need it are refused.
"""
from __future__ import annotations

import math
import random
import re
import time
from collections import deque
from enum import Enum
from typing import Callable

from . import wire
from .cards import NEEDS_MIC, Card, CheckRun, parse_check, short
from .actions import (Alert, AskConductor, Countdown, Cue, Event, GameNote, Light, Metronome, Pattern, Post,
                      Prepare, Pulse, Say, SetLevel, SkipSpeech, StopAll, Voice)
from .commands import Command, parse_reply
from .config import SessionConfig
from .games import GameRun, GameSpec, custom_spec
from .ledger import Ledger
from .library import SavedGames, find_pattern
from .sessionlog import SessionLog
from .template import Template


class State(str, Enum):
    SETUP = "SETUP"
    RUNNING = "RUNNING"
    PAUSED = "PAUSED"
    STOPPED = "STOPPED"
    ENDED = "ENDED"


OOC_STOP = ("[bridge] OUT OF CHARACTER. The session is stopped ({reason}). Everything is off. "
            "Are you okay? To go on, write at least {words} words, including \"{cont}\" "
            "(for example \"I'm good, {cont}\"). "
            "To finish, type \"{end}\".")
OOC_PAUSE = ("[bridge] OUT OF CHARACTER. Paused ({reason}). Everything is off. To go on: hold B2 for 2 seconds, "
             "or say \"{cont}\" and press B2, or press B2 and type a sentence with \"{cont}\". "
             "To finish, type \"{end}\".")
DEFAULT_TONE_ON_TIMEOUT = {"checkin_answered": "cold"}


class StateCore:
    def __init__(self, cfg: SessionConfig, log: SessionLog, clock: Callable[[], float] = time.perf_counter,
                 rng: random.Random | None = None, template: Template | None = None,
                 history: dict | None = None, ledger: Ledger | None = None, saved: SavedGames | None = None):
        self.cfg = cfg
        self.log = log
        self.clock = clock
        self.rng = rng or random.Random()
        self.template = template
        self.history = history if history is not None else {}     # game -> best race count
        self.state = State.SETUP
        self.phase = "P0"
        self.phase_id: str | None = None
        self.cycle = 0
        self.game: str | None = None
        self.game_run: GameRun | None = None
        self.next_game: str | None = None
        self.rest_until = 0.0
        self.played: dict[str, int] = {}
        self.results: list[dict] = []
        self.hint: str | None = None
        self.escalation: list[str] = []
        self.tone = "command"
        self.levels = {o: 0 for o in cfg.level_outputs}
        self.cuts = 0
        self.opened_at: float | None = None
        self.ended_at: float | None = None          # the session clock stops here
        self.pulse_last_at = -math.inf
        self.checkin_due: float | None = None
        self.checkin_until: float | None = None
        self.checkin_opened_at: float | None = None
        self.pause_checkin_ok = False
        self.pause_continue_at: float | None = None   # a spoken "continue" while paused, waiting for B2
        self.prelude = str(cfg.default_prelude or "")[:120]   # the phrase before every check-in and question;
                                                   # the Session page's default until the Master sets its own
        self.prelude_from_master = False           # questions use only the Master's prelude (the default is for
                                                   # check-ins and names Button 2; a question is answered aloud)
        self.line: dict | None = None              # the line on the display: {"text", "tone", "spoken", "note"}
        self.lines: list[dict] = []                # the last three, oldest first (the display dims the older two)
        self.held: dict[str, bool] = {}            # buttons held down right now (display only)
        self.truth_question: str | None = None     # ask: open question
        self.truth_until: float | None = None
        self.truth_opened_at: float | None = None
        self.truth_yesno = False                   # the open question is answered on B2
        self.yesno_presses: list[float] = []
        self.yesno_retries = 0
        self.last_answer: dict | None = None       # the latest answer, for judge: when no card is there
        self.card: Card | None = None              # the current card, or the last one
        self.pending_card: Card | None = None      # waits for the running game to end
        self.mic_confirmed = False                 # heard clear speech, and readings still arrive
        self.mic_level_at = -math.inf
        self.heard_last: dict | None = None        # for the display: what was heard and what it was used for
        self.game_window_until = 0.0
        self.grace_until = 0.0              # just after a game: late presses don't count toward a B2 burst
        self.pending_game: tuple[str, float] | None = None   # game:X in a reply that also speaks: starts after it
        self.title: dict | None = None             # a game's title card: shown and spoken, waiting for B2 ready
        self.permission: dict[str, float] = {}
        self.pressed: dict[str, bool] = {}
        self.press_t: dict[str, float] = {}
        self.pulls: deque[float] = deque()
        self.b2_off: deque[float] = deque()
        self.last_frame: dict[str, float] = {}
        self.reconnected_at: dict[str, float] = {}
        self.link_down: set[str] = set()   # buttons reported disconnected and not back yet
        self.decisions: dict[int, tuple[str, float]] = {}
        self.expired: dict[int, str] = {}          # decisions whose default applied: id -> kind
        self._next_decision = 1
        self.last_ask_at = -math.inf
        self.conductor_misses = 0
        self.stopped_since: float | None = None
        self.stop_reason = ""
        self.alerted = False
        self.marker_t = self.clock()
        # 2026-12-20 round (Diara's decisions and the Master's answers)
        self.ledger = ledger if ledger is not None else Ledger()
        self.saved = saved if saved is not None else SavedGames()
        self.custom: dict[str, GameSpec] = {}           # games the Master invented this session
        self.save_asked: set[str] = set()
        self.save_question: str | None = None           # the open yes/no is "keep this game?"
        self.judge_game: dict | None = None             # a judge-measured game waiting for judge:
        self.interrupted: str | None = None             # the game a stop or pause broke off: it comes back
        self.round: str | None = None                   # punishment | praise
        self.praise_pending = False
        self.truth_wish: list[str] | None = None        # the open question is a wish list (praise round)
        self.pulse_last: dict[str, float] = {}          # output id -> last zap
        self.patterns_now: dict[str, str] = {}          # output id -> the pattern the session set
        self.last_reply_at = self.clock()
        self.silent_noted_at = -math.inf
        self.limits_now = False                         # send a "Limits now" block with the next message
        self.brief_pending = False                      # the Master is still answering the brief (runner)
        self.start_owed = False                         # opened meanwhile: the first decision waits for that
        self.silent_replies = 0                         # replies in a row with nothing said aloud

    # ------------------------------------------------------------ helpers
    def now(self) -> float:
        return self.clock()

    def session_time(self) -> float:
        if self.opened_at is None:
            return 0.0
        return (self.ended_at if self.ended_at is not None else self.now()) - self.opened_at

    def note(self, text: str, **data) -> None:
        """A human-readable line for the log and the Master's next context line."""
        self.log.write("note", text=text, st=round(self.session_time(), 1), state=self.state.value, **data)

    def show_line(self, text: str, tone: str, spoken: bool, note: str = "") -> None:
        """What the display shows as the current line (and keeps as one of the last three)."""
        self.line = {"text": text, "tone": tone, "spoken": spoken, "note": note}
        self.lines = (self.lines + [self.line])[-3:]

    def truth(self, text: str, **data) -> None:
        """A truth-channel entry: check-ins and the Master's questions, and their answers. Logged as their
        own kind and sent to the Master on their own line, never mixed with what is merely heard."""
        self.log.write("truth", text=text, st=round(self.session_time(), 1), state=self.state.value, **data)

    def _checkin_cue(self) -> list:
        """Every check-in the bridge opens itself: the cue, the prelude (a voice line, not a trigger), then the
        bridge's own plain instruction, so a prelude can never leave the participant unsure what to do."""
        window = f"{self.cfg.checkin_window_s:g}"
        return ([Cue("checkin")] + ([Say(self.prelude, "neutral")] if self.prelude else [])
                + [Say(self.cfg.checkin_line, "neutral", ooc=True),
                   Post(f"[bridge] Check-in: press B2 within {window} s.")])

    def _open_checkin(self) -> list:
        self.checkin_until = self.now() + self.cfg.checkin_window_s
        self.checkin_opened_at = self.now()
        self.truth("check-in")
        return self._beacon("blue", "off", "fast") + self._checkin_cue()

    def _withdraw_truth(self, why: str) -> None:
        if self.truth_until is not None:
            self.truth(f"question withdrawn ({why})", question=self.truth_question)
        self._close_truth()

    def _close_truth(self) -> None:
        self.truth_question = self.truth_until = self.truth_opened_at = None
        self.truth_yesno = False
        self.truth_wish = None
        self.save_question = None
        self.yesno_presses = []
        self.yesno_retries = 0

    def _withdraw_card(self, why: str) -> None:
        self.pending_card = None
        card = self.card
        if card is not None and not card.ended:
            card.ended = True
            self.note(f'card "{card.short()}" withdrawn ({why})')

    def _fmt(self, template: str, reason: str) -> str:
        return template.format(reason=reason, cont=self.cfg.continue_word, end=self.cfg.end_word,
                               words=self.cfg.confirm_min_words)

    def _has_stop_word(self, text: str, stop_words=None) -> bool:
        words = set(re.findall(r"[a-zäöüß']+", text.lower()))
        return any(w.lower() in words for w in (self.cfg.stop_words if stop_words is None else stop_words))

    def _schedule_checkin(self) -> None:
        self.checkin_until = None
        if not self.cfg.scheduled_checkins:
            self.checkin_due = None
            return
        self.checkin_due = self.now() + self.rng.uniform(self.cfg.checkin_min_s, self.cfg.checkin_max_s)

    def _beacon(self, color: str, blink: str | None = None, speed: str | None = None) -> list:
        return [Light(self.cfg.beacon, color, blink, speed)] if self.cfg.beacon else []

    def _zero_levels(self) -> None:
        self.levels = {o: 0 for o in self.levels}

    def ask(self, kind: str, request: str | None = None) -> list:
        """A decision point: send the Master everything since its last turn; a default applies on timeout."""
        if self.state is State.ENDED:
            return []
        decision_id = self._next_decision
        self._next_decision += 1
        self.decisions[decision_id] = (kind, self.now() + self.cfg.decision_timeout_s)
        line = wire.context_line(self, kind, request)
        if self.limits_now:
            from .template import outputs_text, pulse_text
            self.limits_now = False
            line += ("\nLimits now (Diara changed them; these replace the brief's):\n"
                     + outputs_text(self.cfg) + "\n" + pulse_text(self.cfg)
                     + f"\n  Debt threshold {self.cfg.debt_threshold}, points threshold {self.cfg.points_threshold}.")
        self.marker_t = self.now()
        self.last_ask_at = self.now()
        self.log.write("ask", decision=decision_id, decision_kind=kind, line=line)
        return [AskConductor(decision_id, kind, line)]

    # ------------------------------------------------------------ transitions
    def _remember_interrupted(self) -> None:
        """The game a stop or pause breaks off (running, on its title card, or about to start) comes back with
        a fresh clock after the pause (Diara: otherwise a pause skips the game)."""
        if self.state is not State.RUNNING:
            return
        name = (self.game_run.spec.name if self.game_run is not None else
                self.title["name"] if self.title is not None else
                self.pending_game[0] if self.pending_game is not None else None)
        if name:
            self.interrupted = name

    def stop(self, reason: str) -> list:
        """Any state -> STOPPED (ENDED: outputs to zero only). Instant, no model. A stop before the session
        opened is a real stop too: B2 can't open it until the participant confirms in his own words."""
        self._remember_interrupted()
        actions: list = [StopAll(reason)]
        self._zero_levels()
        self._end_game(silent=True)
        if self.state is State.ENDED:
            self.log.write("stop", reason=reason, state=self.state.value)
            return actions
        if self.state is State.STOPPED:
            self.log.write("stop_repeat", reason=reason)
            return actions
        self._withdraw_truth("stopped")
        self._withdraw_card("stopped")
        if self.round == "praise":
            self.round = None                   # a wish open at a stop is dropped (the Master can open another)
        self.pending_game = None
        self.title = None
        self.state = State.STOPPED
        self.stopped_since = self.now()
        self.stop_reason = reason
        self.alerted = False
        self.checkin_until = None
        self.game_window_until = 0.0
        self.permission.clear()
        self.note(f"STOP: {reason}")
        self.show_line(self.cfg.ooc_stop_line, "ooc", True)
        actions += (self._beacon("red") + [Cue("stop"), Say(self.cfg.ooc_stop_line, "neutral", ooc=True),
                                           Post(self._fmt(OOC_STOP, reason))])
        return actions + self.ask("stop", "ACK")

    def _stop_to_pause(self, reason: str) -> list:
        """B1 twice: the first press already switched everything off (a stop); the second makes it a pause, so
        B2 and a "continue" sentence resume it. Nothing turns on: only the way back changes."""
        self.state = State.PAUSED
        self.stopped_since = None
        self.stop_reason = ""
        self.pause_checkin_ok = False
        self.checkin_until = None
        self.checkin_opened_at = self.now()
        self.note(f"PAUSE: {reason} (instead of the stop)")
        self.show_line(self.cfg.ooc_pause_line, "ooc", True)
        return ([StopAll(f"pause: {reason}")] + self._beacon("cyan", "off", "slow")
                + [Say(self.cfg.ooc_pause_line, "neutral", ooc=True), Post(self._fmt(OOC_PAUSE, reason))])

    def pause(self, reason: str) -> list:
        if self.state is not State.RUNNING:
            return []
        self._remember_interrupted()
        self._withdraw_truth("paused")
        if self.round == "praise":
            self.round = None
        self._withdraw_card("paused")
        self.pending_game = None
        self.title = None
        self.state = State.PAUSED
        self._zero_levels()
        self._end_game(silent=True)
        self.game_window_until = 0.0
        self.permission.clear()
        self.pause_checkin_ok = False
        self.checkin_until = self.now() + self.cfg.checkin_window_s
        self.checkin_opened_at = self.now()
        self.note(f"PAUSE: {reason}")
        self.show_line(self.cfg.ooc_pause_line, "ooc", True)
        return ([StopAll(f"pause: {reason}")] + self._beacon("cyan", "off", "slow")
                + [Cue("checkin"), Say(self.cfg.ooc_pause_line, "neutral", ooc=True),
                   Post(self._fmt(OOC_PAUSE, reason))])

    def open(self, source: str) -> list:
        if self.state is not State.SETUP:
            return []
        if self.cfg.require_frames:
            silent = [lbl for lbl in ("B1", "B2")
                      if self.now() - self.last_frame.get(lbl, -math.inf) > self.cfg.stale_frame_s]
            if silent:
                return [Post(f"[bridge] Can't open yet: no readings from {', '.join(silent)}. "
                             "Check that the buttons are connected on the Dashboard.")]
        self.state = State.RUNNING
        self.opened_at = self.now()
        self.last_reply_at = self.now()
        self.rest_until = self.now() + (self.template.rest_s if self.template else 0)
        self._schedule_checkin()
        self.note(f"session opened ({source})")
        actions = [Post("[bridge] Session open."), Cue("resume")]
        if not self.mic_confirmed:
            actions.append(Say(self.cfg.mic_not_ok_line, "neutral", ooc=True))   # never "speak" into a dead mic
        actions += self._phase_tick(announce=False)
        if self.brief_pending:
            # B2 came before the Master had answered the brief (2026-12-21: 7 s after Start). Asking now queued a
            # second answer behind the first: one arrived as if unasked, the other too late. Ask once it is done.
            self.start_owed = True
            self.note("the Master is still reading the brief: its first decision follows")
            return actions
        return actions + self.ask("phase", "DECIDE start")

    def _on_brief_reply(self, data: dict) -> list:
        """The answer to the brief (or none). Before the session opens it is applied as usual; if the session
        opened meanwhile, only its silent parts (prelude, voice, prepared lines) count: it was written for a
        session that hadn't begun."""
        self.brief_pending = False
        owed, self.start_owed = self.start_owed, False
        text = data.get("text") or ""
        actions: list = []
        if text and self.state is not State.ENDED:
            cmd = parse_reply(text)
            self.last_reply_at = self.now()
            self.log.write("reply", decision="brief", text=text[:1000], unknown=cmd.unknown)
            if self.opened_at is not None:
                cmd = Command(prepare=cmd.prepare, voice=cmd.voice, prelude=cmd.prelude)
            actions += self.apply(cmd, silent=True)
        if owed and self.state is State.RUNNING:
            actions += self.ask("phase", "DECIDE start")
        return actions

    def resume(self, text: str) -> list:
        if self.state not in (State.STOPPED, State.PAUSED):
            return []
        words = text.split()
        if self.state is State.PAUSED and not self.pause_checkin_ok:
            return [Post("[bridge] Press B2 first to answer the check-in.")]
        if self.cfg.continue_word.lower() not in text.lower():
            return []
        if len(words) < self.cfg.confirm_min_words:
            return [Post(f"[bridge] To go on, write at least {self.cfg.confirm_min_words} words, including "
                         f"\"{self.cfg.continue_word}\" (for example \"I'm good, {self.cfg.continue_word}\").")]
        if self.opened_at is None:          # stopped before it opened: back to waiting, not into the session
            self.state = State.SETUP
            self.stopped_since = None
            self.note("ready again after a stop before the start", confirmation=text[:200])
            return self._beacon("off") + [Post("[bridge] Ready again. Press B2 (or type here) when you are, "
                                               "and the session opens.")]
        if self.state is State.STOPPED:
            # Diara, 2026-12-20: a stop leads into a pause, so he can get back into position before anything
            # starts. From the pause he goes on the usual way (hold B2, or "continue" and B2).
            self.state = State.PAUSED
            self.stopped_since = None
            self.stop_reason = ""
            self.pause_checkin_ok = False
            self.pause_continue_at = None
            self.checkin_until = None
            self.checkin_opened_at = self.now()
            self.note("stop confirmed by the participant: now paused", confirmation=text[:200])
            self.show_line(self.cfg.ooc_pause_line, "ooc", True)
            return (self._beacon("cyan", "off", "slow")
                    + [Say(self.cfg.ooc_pause_line, "neutral", ooc=True),
                       Post(f"[bridge] Thank you. Paused now, so you can get back into position. To go on: hold "
                            f"B2 for {self.cfg.pause_hold_s:g} seconds, or say \"{self.cfg.continue_word}\" and "
                            "press B2.")])
        return self._resume_now("typed", text)

    def _resume_now(self, how: str, text: str = "") -> list:
        """Back to RUNNING. From a STOP only after a typed sentence (resume()); from a PAUSE also by B2 held
        2 s or a spoken "continue" with B2 (Diara's choice). Everything starts from zero either way."""
        if self.opened_at is None or self.state not in (State.STOPPED, State.PAUSED):
            return []
        if self._b1_missing():
            # Never back to play without the stop button. The spoken safeword and typed stop words still work.
            self.note("resume refused: B1 is not connected")
            return [Post("[bridge] B1 isn't connected, so everything stays off. When B1 is back, go on the "
                         "same way.")]
        self.state = State.RUNNING
        self.stopped_since = None
        self.pause_continue_at = None
        self.rest_until = self.now() + (self.template.rest_s if self.template else 0)
        self._schedule_checkin()
        if text:
            self.note("resumed after the participant's confirmation", confirmation=text[:200])
        else:
            self.note(f"resumed after the pause ({how})")
        actions = self._beacon("off") + [Cue("resume"), Post("[bridge] Resuming. Everything starts from zero.")]
        name, self.interrupted = self.interrupted, None
        if name and self._game_spec(name) is not None:
            self.note(f"{name} restarted after the pause")
            actions += self.start_game(name, "restarted after the pause")
        return actions + self.ask("resume", "DECIDE resume")

    def _b1_missing(self) -> bool:
        if "B1" in self.link_down:
            return True
        return (self.cfg.require_frames
                and self.now() - self.last_frame.get("B1", -math.inf) > self.cfg.stale_frame_s)

    def end(self, reason: str = "ended") -> list:
        if self.state is State.ENDED:
            return []
        self._withdraw_truth("ended")
        self._withdraw_card("ended")
        self.title = None
        self.state = State.ENDED
        self.ended_at = self.now()
        self._end_game(silent=True)
        self.interrupted = None
        self.decisions.clear()
        self._zero_levels()
        self.note(f"END: {reason}")
        return [StopAll(f"end: {reason}")] + self._beacon("off") + [Post("[bridge] Session ended. Everything is off.")]

    # ------------------------------------------------------------ games and schedule
    def _game_spec(self, name: str) -> GameSpec | None:
        """A game by name: the template's library, then the Master's games of this session, then saved ones."""
        spec = self.template.game(name) if self.template is not None else None
        if spec is not None:
            return spec
        low = str(name).lower()
        spec = next((g for n, g in self.custom.items() if n.lower() == low), None)
        if spec is not None:
            return spec
        fields = next((f for n, f in self.saved.games.items() if n.lower() == low), None)
        if fields is not None:
            spec, _why = custom_spec({**fields, "save": "no"})
            if spec is not None:
                self.custom[spec.name] = spec
            return spec
        return None

    def start_game(self, name: str, source: str) -> list:
        """With title cards (the default): first the game's rules, shown and spoken, then B2 starts its clock.
        Nobody is thrown into a game whose rules they haven't seen."""
        if self.state is not State.RUNNING:
            return []
        spec = self._game_spec(name)
        if spec is None:
            self.note(f"unknown game {name!r} ({source})")
            return []
        if spec.grade in ("words", "quiet") and not self.mic_confirmed:
            self.note(f"game {spec.name} refused: microphone not confirmed (it listens)")
            return []
        if spec.pulls and not (self.cfg.buttons.get("B3") or self.cfg.buttons.get("B4")):
            self.note(f"game {spec.name} refused: no B3/B4 today")
            return []
        if not self.cfg.title_cards:
            return self._begin_game(spec.name, source)
        actions = self._end_game(silent=True) if self.game_run else []
        if self.card is not None and not self.card.ended and self.card.game != spec.name:
            self._withdraw_card(f"game {spec.name} started")
        if self.next_game and self.next_game.lower() == spec.name.lower():
            self.next_game = None
        self.title = {"name": spec.name, "source": source, "describe": spec.describe, "seconds": spec.seconds,
                      "shown_at": self.now()}
        self.note(f"game {spec.name} shown ({source}): waiting for B2 ready")
        rules = (f"Next: {spec.name}. {spec.describe}" if len(spec.describe.split()) <= 30
                 else f"Next: {spec.name}. The rules are on the screen.")
        return actions + [Say(rules, "neutral", ooc=True, tag="title"),
                          Say(self.cfg.title_ready_line, "neutral", ooc=True, tag="title"),
                          Post(f"[bridge] Next game: {spec.name} ({spec.seconds:g} s). {spec.describe} "
                               "Press B2 when ready.")]

    def _title_ready(self, how: str) -> list:
        title, self.title = self.title, None
        if title is None:
            return []
        # Ready before the rules were read out: the rest of them would run into the game and hold up every line
        # after them.
        return [SkipSpeech("title")] + self._begin_game(title["name"], f'{title["source"]}, ready {how}')

    def _begin_game(self, name: str, source: str) -> list:
        spec = self._game_spec(name)
        actions = self._end_game(silent=True) if self.game_run else []
        if self.card is not None and not self.card.ended and self.card.game != spec.name:
            self._withdraw_card(f"game {spec.name} started")
        now = self.now()
        run = GameRun(spec, now, self.history.get(spec.name))
        self.game_run, self.game = run, spec.name
        self.played[spec.name] = self.played.get(spec.name, 0) + 1
        if self.next_game and self.next_game.lower() == spec.name.lower():
            self.next_game = None
        if spec.b2:
            self.game_window_until = max(self.game_window_until, run.ends_at)
        if spec.pulls:
            for label in ("B3", "B4"):
                self.permission[label] = run.ends_at
        self.note(f"game {spec.name} started ({source})")
        actions += self._beacon("green") + [GameNote(spec.name, spec.describe, spec.seconds)]
        if spec.countdown:
            actions.append(Countdown(spec.countdown))
        if spec.metronome_bpm:
            # a little longer after a count-in (it may wait for a line); the game's end stops it anyway
            actions.append(Metronome(spec.metronome_bpm, spec.countdown + spec.seconds + (4 if spec.countdown else 0)))
        return actions

    def _on_countdown(self, data: dict) -> list:
        """The player: a number of the count-in is being heard. The first one sets the game's clock."""
        run = self.game_run
        if run is None or data.get("n") != run.spec.countdown:
            return []
        old_end, before = run.ends_at, run.starts_at
        run.anchor(self.now())
        if run.ends_at != old_end:
            if self.game_window_until == old_end:
                self.game_window_until = run.ends_at
            for label in ("B3", "B4"):
                if self.permission.get(label) == old_end:
                    self.permission[label] = run.ends_at
            self.log.write("count_in", game=run.spec.name, shift_s=round(run.starts_at - before, 2))
        return []

    def _on_metronome(self, data: dict) -> list:
        """The player: a metronome started. A rhythm game's beats are the ticks that are heard."""
        if self.game_run is not None and data.get("running"):
            self.game_run.metronome_started(float(data.get("bpm") or 0), self.now() + 0.05)
        return []

    def _on_voice(self, data: dict) -> list:
        """What became of a line: played, or why it wasn't heard. The Master hears about its own lost lines, so
        it never builds on words that never came out."""
        self.log.write("voice", **{k: data.get(k) for k in ("text", "who", "result", "why", "wait_s")})
        if data.get("who") == "Master" and data.get("result") in ("cut off", "failed"):
            why = f": {data['why']}" if data.get("why") else ""
            self.note(f'your line "{short(str(data.get("text") or ""))}" was not heard in full '
                      f'({data["result"]}{why})')
        return []

    def _end_game(self, silent: bool = False) -> list:
        run, self.game_run = self.game_run, None
        if run is None:
            return []
        self.game = None
        self.game_window_until = min(self.game_window_until, self.now())
        self.grace_until = self.now() + self.cfg.after_game_grace_s
        for label in ("B3", "B4"):
            if self.permission.get(label) == run.ends_at:
                self.permission.pop(label, None)
        card = self.card if (self.card is not None and not self.card.ended and self.card.game == run.spec.name
                             and self.card.made_at <= run.armed_at) else None   # not one made for a newer run
        if silent:
            self.note(f"game {run.spec.name} stopped early")
            if card is not None:
                self._withdraw_card(f"game {run.spec.name} stopped")
            return [Metronome(0, 0)] if run.spec.metronome_bpm else []
        result = run.result()
        self.results.append(result)
        if result.get("grade") == "judge":
            result["phase"] = self.phase_id
            self.judge_game = result
        if card is not None:                # the game's grade is the card's measured result
            card.result, card.ended = {"what": "card", "card": card.short(), "by": "measured",
                                       "result": result.get("grade", "none")}, True
        if run.spec.grade == "race":
            self.history[run.spec.name] = max(self.history.get(run.spec.name, 0), len(run.presses))
        if result.get("grade") == "judge":
            self.note(f"result: {run.spec.name} ended: not measured, score it with judge:pass|miss")
        else:
            self.note("result: " + GameRun.summary(result))
        self.rest_until = self.now() + (self.template.rest_s if self.template else 0)
        actions = self._beacon("off")
        if run.spec.metronome_bpm:
            actions.append(Metronome(0, 0))
        actions += self.ask("game_done", "DECIDE next")
        spec = run.spec
        if (spec.custom and spec.save == "ask" and spec.name not in self.save_asked
                and spec.name not in self.saved.games):
            # Diara: ask after the game whether to keep it
            self.save_asked.add(spec.name)
            actions += self._ask_truth(f"Keep the game {spec.name} for later sessions?", yesno=True)
            if self.truth_until is not None:
                self.save_question = spec.name
        return actions

    def _default_game(self) -> str | None:
        """The rule's default when the Master hasn't chosen: next: if set, else the phase's least-played game."""
        if self.template is None or self.phase_id is None:
            return None
        phase = next((p for p in self.template.phases if p.id == self.phase_id), None)
        if phase is None or phase.is_break:
            return None
        if self.next_game and self._game_spec(self.next_game) is not None:
            return self.next_game           # also in a hosted session, which has no default games
        if not phase.games:
            return None
        return min(phase.games, key=lambda g: (self.played.get(g, 0), phase.games.index(g)))

    def _phase_tick(self, announce: bool = True) -> list:
        if self.template is None or self.opened_at is None:
            return []
        minutes = self.session_time() / 60.0
        if self.template.minutes and minutes >= self.template.minutes:
            return self.end("the session's time is up")
        phase = self.template.phase_at(minutes)
        if phase.id == self.phase_id:
            return []
        card = self.card
        if card is not None and not card.ended and not card.measured and card.ready_until is None:
            card.ended = True
            self.note(f'card "{card.short()}" ended at the phase change without a result')
        self.phase_id = phase.id
        self.phase = phase.id
        self.note(f"phase {phase.id}: {phase.title}")
        actions: list = []
        if phase.is_break and self.game_run is None:
            actions.append(Post(f"[bridge] {phase.title}."))
        return actions + (self.ask("phase", f"DECIDE {phase.id}" + (" (send prepare: lines)" if phase.is_break
                                                                       else "")) if announce else [])

    # ------------------------------------------------------------ events
    def handle(self, event: Event) -> list:
        handler = getattr(self, f"_on_{event.kind}", None)
        if handler is None:
            self.log.write("event_unknown", event=event.kind)
            return []
        return handler(event.data)

    def _on_action_failed(self, data: dict) -> list:
        """A level or pulse that didn't happen. The Master hears which output and why, so it never speaks of a
        consequence that never came."""
        self.note(f"{data.get('what', 'action')} failed: {data.get('output', '?')} - {data.get('why', 'unknown')}")
        return []

    def _on_outputs_changed(self, data: dict) -> list:
        """An output dropped or came back during the session (Bluetooth, Wi-Fi). Information for the Master."""
        for name in data.get("lost", []):
            self.note(f"{name} not connected any more: levels and pulses to it do nothing until it is back")
        for name in data.get("back", []):
            self.note(f"{name} connected again")
        return []

    LIVE_RULES = ("pulse_intensity", "pulse_seconds", "truth_window_s", "update_every_s", "debt_threshold",
                  "points_threshold", "spoken_stop_words", "heard_to_master", "civet_cut", "session_minutes")

    def _on_settings(self, data: dict) -> list:
        """Diara changed something on the Session page during the session: limits and rules apply at once
        (outputs and buttons stay as the session started). A level above a lowered ceiling comes down now."""
        fresh = data.get("cfg")
        if fresh is None:
            return []
        actions: list = []
        changed = []
        for role in self.cfg.outputs:
            new = fresh.output(role.id)
            if new is None:
                continue
            for attr, unit, label in (("ceiling", " %", "max"), ("max_seconds", " s", "max length"),
                                      ("gap_s", " s", "gap")):
                before, after = getattr(role, attr), getattr(new, attr)
                if before != after:
                    setattr(role, attr, after)
                    changed.append(f"{role.name} {label} {before:g}{unit} -> {after:g}{unit}")
            if role.id in self.levels and self.levels[role.id] > role.ceiling:
                self.levels[role.id] = int(role.ceiling)
                actions.append(SetLevel(role.id, int(role.ceiling)))
        for attr in self.LIVE_RULES:
            before, after = getattr(self.cfg, attr), getattr(fresh, attr)
            if before != after:
                setattr(self.cfg, attr, after)
                changed.append(f"{attr} {before} -> {after}")
        if "session_minutes" in " ".join(changed) and self.template is not None and getattr(self.template,
                                                                                               "hosted", False):
            self.template.minutes = float(self.cfg.session_minutes)
        if changed:
            self.note("Diara changed the settings: " + "; ".join(changed))
            self.limits_now = True       # the next message carries the full current table (wire)
        return actions

    def output_name(self, output_id: str) -> str:
        return next((o.name for o in self.cfg.outputs if o.id == output_id), output_id)

    def _label(self, data: dict) -> str | None:
        return data.get("label") or self.cfg.label_of(data.get("sensor", ""))

    def _on_button(self, data: dict) -> list:
        label = self._label(data)
        if label is None:
            return []
        now = self.now()
        pressed = bool(data.get("pressed"))
        self.held[label] = pressed
        # A press or release is itself a sign of life. While a button is held it sends no readings; without this
        # the silence of a long hold counted against it the moment it was let go (a 12.8 s B2 hold paused).
        self.last_frame[label] = now
        self.log.write("button", label=label, pressed=pressed, reason=data.get("reason"))
        if pressed:
            if label == "B1":
                if (self.state is State.STOPPED and self.stop_reason == "B1 pressed" and self.opened_at is not None
                        and self.stopped_since is not None and now - self.stopped_since <= self.cfg.b1_double_s):
                    return self._stop_to_pause("B1 pressed twice")
                return self.stop("B1 pressed")      # always, no settle window: a false stop is safe
            if now - self.reconnected_at.get(label, -math.inf) < self.cfg.reconnect_settle_s:
                self.log.write("ignored", label=label, why="settling after reconnect")
                return []
            self.pressed[label] = True
            self.press_t[label] = now
            if label == "B2" and self.state is State.SETUP:
                return self.open("B2 pressed")
            if self.state is State.RUNNING:
                if label == "B2" and (self.truth_yesno or self.title is not None):
                    return []                   # the answer (or "ready") is read from the release
                owned = self._card_owns(label)
                if owned is not None:
                    if owned.run is not None:
                        result = owned.run.press(label, now)
                        if result:
                            return self._card_result(owned, result)
                    return []                   # the card's button: not a game press, pull or burst
            run = self.game_run
            if label == "B2" and run is not None and run.spec.b2 and self.state is State.RUNNING:
                run.press(now)
            if label in ("B3", "B4") and self.state is State.RUNNING:
                if self.permission.get(label, 0) >= now:
                    if run is not None and run.spec.pulls:
                        run.pull(now)
                    self.note(f"{label} pull (granted)")
                    return []
                self.note(f"{label} pull (not asked for)")
                return self._burst(self.pulls, *self.cfg.pull_burst, "pull burst")
            return []
        if not self.pressed.get(label):
            return []
        self.pressed[label] = False
        duration = now - self.press_t.get(label, now)
        valid = duration <= self.cfg.valid_press_max_s
        if label == "B2" and self.game_run is not None and self.game_run.spec.b2 and self.state is State.RUNNING:
            self.game_run.release(now)          # a hold game measures how long B2 stayed down
        if self.state is State.RUNNING:
            owned = self._card_owns(label)
            if owned is not None:
                if owned.run is not None:
                    result = owned.run.release(label, now)
                    return self._card_result(owned, result) if result else []
                if owned.ready_until is not None and valid:
                    return self._card_ready("B2")
                return []
            if label == "B2" and self.title is not None:
                return self._title_ready("on B2") if valid else []
            if label == "B2" and self.truth_yesno:
                if valid:
                    self.yesno_presses.append(now)
                else:
                    self.note(f"B2 held {duration:.1f}s: not an answer")
                return []
        if label != "B2":
            return []
        if self.state is State.PAUSED and duration >= self.cfg.pause_hold_s:
            return self._resume_now(f"B2 held {duration:.1f} s")
        if self.state is State.PAUSED and self.checkin_until is None and valid:
            return self._checkin_answered(duration)        # B2 "I'm okay" after a pause, whenever it comes
        if self.checkin_until is not None and self.state in (State.RUNNING, State.PAUSED):
            if not valid:
                self.note(f"B2 held {duration:.1f}s: not a check-in answer")
                return []
            return self._checkin_answered(duration)
        if self.state is State.RUNNING and valid:
            if now < self.game_window_until:
                self.log.write("game_press", duration=round(duration, 2))
                return []
            self.note(f"B2 press {duration:.2f}s outside any game")
            if now < self.grace_until:
                return []                   # the last presses of a game that just ended: not a burst
            return self._burst(self.b2_off, *self.cfg.b2_burst, "B2 burst")
        return []

    def _burst(self, times: deque, count: int, window: float, reason: str) -> list:
        if count <= 0:
            return []                       # this burst is switched off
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
        if self.state is State.PAUSED:
            # Not a check-in (there are none during play): a B2 press on the way out of a pause. Before, every
            # such press reached the Master as "check-in answered" on the truth line.
            self.note("B2 pressed during the pause")
            self.pause_checkin_ok = True
            said = getattr(self, "pause_continue_at", None)
            if said is not None and self.now() - said <= self.cfg.pause_voice_window_s:
                return self._resume_now('"continue" said, then B2')
            return [Post(f"[bridge] B2 pressed. To go on: say \"{self.cfg.continue_word}\", hold B2 for "
                         f"{self.cfg.pause_hold_s:g} s, or type a sentence with \"{self.cfg.continue_word}\".")]
        self.truth(f"check-in answered in {took:.1f}s")
        self._schedule_checkin()
        return self._beacon("green" if self.game_run else "off") + self.ask("checkin_answered", "DECIDE tone")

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
            self.link_down.discard(label)
            return []
        self.link_down.add(label)
        # Diara, 2026-12-20: a quick B1 drop pauses, like B2. A stop broke every game for a blip. Everything is
        # off either way, and nothing resumes until B1 is back (_resume_now).
        return self.pause(f"{label} disconnected")

    def _on_bridge(self, data: dict) -> list:
        if data.get("connected"):
            self.log.write("bridge", connected=True)
            return []
        return self.stop(data.get("reason") or "bridge loop failure")

    def _on_civet(self, data: dict) -> list:
        if data.get("edge") != "squeeze" or self.state is not State.RUNNING or not self.cfg.civet_cut:
            return []
        actions = [SetLevel(o, 0) for o, lvl in self.levels.items() if lvl > 0]
        self._zero_levels()
        self.cuts += 1
        if self.game_run is not None:
            self.game_run.cut(self.now())
        self.note(f"civet edge: cut #{self.cuts}")
        return actions

    def _on_ledger_reset(self, data: dict) -> list:
        """The Session page's debug button: debt and points back to 0."""
        self.ledger.reset()
        self.round = None if self.round == "punishment" else self.round
        self.praise_pending = False
        self.note("Diara reset the debt and the points to 0")
        return []

    def _on_hotkey(self, data: dict) -> list:
        name = data.get("name")
        if name == "stop":
            return self.stop("stopped on the Session page")
        if name == "open":
            return self.open("Session page")
        if name == "end":
            return self.end("ended on the Session page")
        return []

    def _on_chat_user(self, data: dict) -> list:
        text = str(data.get("text", "")).strip()
        if not text:
            return []
        if text.startswith("[bridge]"):
            # The bridge's own line coming back from the chat. The participant never writes this, and it must
            # never count as typed: it can hold "STOP" or the word "continue".
            self.log.write("chat_echo", text=text[:200])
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
        if self.state is State.RUNNING and self.truth_until is not None:
            if self.truth_wish is not None:
                pick = self._wish_pick(text)
                if pick is not None:
                    return self._wish_answer(pick, "typed")
                self.note(f"participant typed: {text[:120]}")
                return []
            if self.truth_yesno:
                answer = self._yes_or_no(text)
                if answer is not None:
                    return self._yesno_answer(answer, "typed")
                self.note(f"participant typed: {text[:120]}")
                return []
            return self._truth_answer(text, "typed")
        if self.state is State.RUNNING:
            self.note(f"participant typed: {text[:120]}")
        return []

    # ------------------------------------------------------------ microphone (bridge hear.*)
    def _on_heard(self, data: dict) -> list:
        """Dictation (hear.text). The spoken safeword stops at once, in every state, without the Master.
        Anything else is information only, routed by state: dropped while paused or stopped, only the
        game's words during a game, everything otherwise. Speech never opens, resumes or escalates."""
        text = str(data.get("text", "")).strip()
        if not text:
            return []
        confidence = data.get("confidence")
        self.log.write("heard", text=text[:500], confidence=confidence)
        self.mic_level_at = max(self.mic_level_at, self.now())
        heard = self.heard_last = {"text": text[:200], "at": self.now(), "how": ""}
        if self._has_stop_word(text, self.cfg.spoken_stop_words):
            heard["how"] = "safeword: stop"
            return self.stop("safeword spoken")     # whatever the confidence: a false stop is the safe mistake
        if confidence is not None and float(confidence) < self.cfg.min_confidence:
            heard["how"] = "too unsure: not used"
            self.log.write("heard_unsure", text=text[:200], confidence=confidence)
            return []                               # too unsure to act on (noise, mumbling)
        spoken: list = []
        if not self.mic_confirmed and self.state is not State.ENDED:
            self.mic_confirmed = True
            self.note(f'microphone confirmed (heard "{text[:40]}")')
            if self.state is State.SETUP:
                spoken = [Say(self.cfg.mic_ok_line, "neutral", ooc=True)]   # said only when it really is
        if self.state is State.RUNNING and self.truth_until is not None:
            if self.truth_wish is not None:
                pick = self._wish_pick(text)
                if pick is None:
                    heard["how"] = "not a wish number: press B2 that many times"
                    return []
                heard["how"] = f"wish {pick}"
                return self._wish_answer(pick, "spoken")
            if self.truth_yesno:
                answer = self._yes_or_no(text)
                if answer is None:
                    heard["how"] = "not yes or no: answer on B2"
                    return []
                heard["how"] = f"answer: {answer}"
                return self._yesno_answer(answer, "spoken")
            heard["how"] = "your answer"
            return self._truth_answer(text, "spoken")
        if self.state is State.PAUSED and self._has_stop_word(text, [self.cfg.continue_word]):
            if self.pause_checkin_ok:
                heard["how"] = "continue: resuming"
                return self._resume_now('B2, then "continue" said')
            self.pause_continue_at = self.now()
            heard["how"] = "continue: now press B2"
            return [Post("[bridge] Heard \"continue\". Press B2 to go on.")]
        if self.state is not State.RUNNING:
            heard["how"] = "not used (" + ("waiting to open" if self.state is State.SETUP
                                           else self.state.value.lower()) + ")"
            return spoken
        card = self.card
        if card is not None and card.run is not None and card.run.live(self.now()) and \
                card.run.spec.kind in NEEDS_MIC:
            heard["how"] = "the card's check"
            result = card.run.heard(self.now(), text)
            return self._card_result(card, result) if result else []
        if not self.cfg.heard_to_master:
            heard["how"] = "not passed on"
            return []
        if self.game_run is not None and self.game_run.live(self.now()):
            # during a game only its words count, each one in the sentence ("zero zero hold" is three)
            counted = [w for w in re.findall(r"[a-z']+", text.lower()) if self.game_run.word(self.now(), w)]
            for word in counted:
                self.note(f"said {word}")
            heard["how"] = f"game: {len(counted)} word(s) counted"
            return []
        heard["how"] = "to the Master"
        self.note(f'heard: "{text[:self.cfg.heard_max_chars]}"')
        return []

    def _on_heard_word(self, data: dict) -> list:
        word = str(data.get("word", "")).lower()
        if self.state is not State.RUNNING or self.game_run is None:
            return []
        if self.truth_until is not None:
            return []                       # answering a question: the game doesn't grade speech meanwhile
        if self.game_run.word(self.now(), word):
            self.note(f"said {word}")
        return []

    def _on_level(self, data: dict) -> list:
        self.mic_level_at = self.now()
        card = self.card
        if card is not None and card.run is not None and self.state is State.RUNNING:
            result = card.run.level(self.now(), float(data.get("db", -90)), bool(data.get("muted")))
            if result:
                return self._card_result(card, result)
        run = self.game_run
        if (run is not None and run.spec.grade == "quiet" and self.state is State.RUNNING
                and self.truth_until is None):
            run.level(self.now(), float(data.get("db", -90)), bool(data.get("muted")))
        return []

    # ------------------------------------------------------------ the Master's replies
    def _on_conductor_reply(self, data: dict) -> list:
        decision_id = data.get("decision_id")
        text = data.get("text") or ""
        if decision_id is not None:
            if decision_id not in self.decisions:
                self.log.write("reply_late", decision=decision_id, text=text[:500])
                kind = self.expired.pop(decision_id, None)
                if kind is not None:
                    # R5: tell the Master on its next turn that this answer came after the default
                    self.note(f"your reply to {kind} came too late (after {self.cfg.decision_timeout_s:g} s) "
                              f"and was not applied: {text.strip()[:80]}")
                return []
            self.decisions.pop(decision_id)
        self.conductor_misses = 0
        self.last_reply_at = self.now()
        cmd = parse_reply(text)
        self.log.write("reply", decision=decision_id, text=text[:1000], unknown=cmd.unknown)
        return self.apply(cmd, unsolicited=decision_id is None)

    def _spoken_instead(self, cmd: Command) -> None:
        """A reply during play with prepared lines and nothing to say: say one of them now. On 2026-12-21 the
        Master put nearly every line of praise and scolding into prepare:, which makes a line but never says
        it, and Diara heard none of them. The line that fits the reply's tone is taken, else the first."""
        if cmd.text or cmd.card or cmd.ask or cmd.stop or not cmd.prepare:
            return
        fits = [(t, x) for t, x in cmd.prepare if len(x.split()) <= self.cfg.speak_max_words]
        if not fits:
            return
        line = next((p for p in fits if p[0] == (cmd.tone or self.tone)), fits[0])
        cmd.prepare = [p for p in cmd.prepare if p != line]
        cmd.text, cmd.line_tone = line[1], line[0]
        self.note(f'no speak in your reply, so your prepared line was said: "{short(line[1])}" (use speak)')

    def _count_silence(self, cmd: Command) -> None:
        limit = int(self.cfg.silent_replies_note or 0)
        if cmd.text or cmd.card or cmd.ask:
            self.silent_replies = 0
            return
        self.silent_replies += 1
        if limit and self.silent_replies % limit == 0:
            self.note(f"nothing said aloud in your last {self.silent_replies} replies: Diara hears only speak lines")

    def apply(self, cmd: Command, unsolicited: bool = False, silent: bool = False) -> list:
        actions: list = []
        if self.state is State.RUNNING and not silent:
            self._spoken_instead(cmd)
            self._count_silence(cmd)
        # Toward safety: allowed in every state.
        if cmd.stop == "now":
            return self.stop("the Master stopped the session")
        if cmd.device == "cut":
            actions += [SetLevel(o, 0) for o, lvl in self.levels.items() if lvl > 0]
            self._zero_levels()
            self.note("Master: cut")
        if cmd.stop == "confirm":
            return actions + self.pause("the Master asked for a check")
        # Silent and harmless in every state: lines made ahead of time, the voice.
        if cmd.prepare:
            keep = list(cmd.prepare)[:max(0, int(self.cfg.prepare_max))]
            if len(cmd.prepare) > len(keep):
                self.note(f"prepare: only the first {len(keep)} of {len(cmd.prepare)} lines are made")
            if keep:
                actions.append(Prepare(keep))
        if cmd.voice:
            actions.append(Voice(cmd.voice))
        if cmd.prelude is not None:
            self.prelude = cmd.prelude
            self.prelude_from_master = True
            self.note(f'prelude set: "{cmd.prelude}"' if cmd.prelude else "prelude cleared")
            if cmd.prelude:
                actions.append(Prepare([("neutral", cmd.prelude)]))
        # Bookkeeping, in any state: the Master decides what a miss costs and what good earns.
        for kind, delta, reason in cmd.ledger:
            actions += self._ledger(kind, delta, reason)
        if self.state is not State.RUNNING:
            if cmd.patterns or cmd.new_game or cmd.round:
                self.note(f"pattern/game/round refused (state {self.state.value})")
            if cmd.device == "pulse" or (cmd.level and cmd.level != "hold") or cmd.levels or cmd.game \
                    or cmd.metronome or cmd.countdown:
                self.log.write("refused", why=f"state {self.state.value}", device=cmd.device, level=cmd.level)
            if cmd.ask:
                self.note(f"ask refused (state {self.state.value})")
            if cmd.card or cmd.check:
                self.note(f"card refused (state {self.state.value})")
            if cmd.judge:
                self.note(f"judge refused (state {self.state.value})")
            if self.state is State.SETUP and cmd.text and "no grammar" not in cmd.unknown:
                actions += self._speech(cmd)
            elif self.state in (State.STOPPED, State.PAUSED) and cmd.text and "no grammar" not in cmd.unknown:
                # Never spoken while stopped or paused: only the bridge's own out-of-character voice speaks then.
                self.show_line(cmd.text, cmd.tone or self.tone, False,
                               f"shown only: the session is {self.state.value.lower()}")
            return actions
        if cmd.tone:
            self.tone = cmd.tone
        if cmd.device == "pulse":
            actions += self._pulse(cmd.pulse_intensity, cmd.pulse_seconds, cmd.pulse_target)
        if cmd.patterns:
            actions += self._patterns(cmd.patterns)
        if cmd.round:
            actions += self._round(cmd.round)
        if cmd.new_game:
            spec, why = custom_spec(cmd.new_game)
            if spec is None:
                self.note(f"game:new refused: {why}")
            elif self.template is not None and self.template.game(spec.name) is not None:
                self.note(f"game:new refused: {spec.name} is already a game in the library")
            else:
                self.custom[spec.name] = spec
                if spec.save == "yes":
                    replaced = self.saved.save(spec.name, spec.fields)
                    self.note(f"game {spec.name} kept for later sessions" + (" (replaced the old one)"
                                                                             if replaced else ""))
                if len(spec.describe.split()) > 30:
                    self.note(f"game {spec.name}: rules over 30 words are shown on the title card, not read out")
                cmd.game = spec.name
        if cmd.level:
            actions += self._level({None: cmd.level})
        if cmd.levels:
            actions += self._level(cmd.levels)
        if cmd.game:
            busy = self._game_in_hand()
            if busy is not None:
                self._game_waits(cmd, busy)
            else:
                self.next_game = None       # the Master chose now: an earlier waiting game is dropped
        if cmd.next_game:
            self.next_game = cmd.next_game
        if cmd.hint:
            self.hint = cmd.hint
        if cmd.escalate:
            self.escalation.append(cmd.escalate)
        if cmd.phase:
            self.phase = cmd.phase
            self.note(f"phase -> {cmd.phase}")
        if cmd.metronome:
            actions += self._metronome(0 if cmd.metronome == "off" else float(cmd.metronome))
        if cmd.countdown:
            actions.append(Countdown(cmd.countdown))
        speaks = bool(cmd.text and "no grammar" not in cmd.unknown
                      and (cmd.force_tts or len(cmd.text.split()) <= self.cfg.speak_max_words))
        line_words = len(cmd.text.split()) if speaks else 0
        game_card = bool(cmd.game and cmd.card and self._game_spec(cmd.game))
        if cmd.game and cmd.check:
            self.note("check ignored: a game was started in the same reply (the game's grade is the result)")
        if cmd.game:
            words = line_words + (self._card_words(cmd.card) if game_card else 0)
            if words:
                # The line and the game's countdown share one voice: start the game once the line has had time
                # to play, so the count and the clock line up (a test session had Zero 4.7 s off).
                at = self.now() + self.cfg.line_lead_s + self.cfg.line_seconds_per_word * words
                self.pending_game = (cmd.game, at)
                self.rest_until = max(self.rest_until, at)
                self.note(f"game {cmd.game} starts after your line")
            else:
                actions += self.start_game(cmd.game, "Master")
        if cmd.text and "no grammar" not in cmd.unknown:
            actions += self._speech(cmd)
        if game_card:
            actions += self._game_card(cmd.card, cmd.game)
        elif cmd.card or (cmd.check and not cmd.game):
            actions += self._new_card(cmd.card or "", cmd.check, line_words)
        if cmd.judge:
            self._judge(*cmd.judge)
        if cmd.ask:
            actions += self._ask_truth(cmd.ask, cmd.ask_yesno)
        return actions

    def _game_in_hand(self) -> str | None:
        """The game that is running, on its title card, or about to be shown."""
        if self.game_run is not None:
            return self.game_run.spec.name
        if self.title is not None:
            return self.title["name"]
        return self.pending_game[0] if self.pending_game is not None else None

    def _game_waits(self, cmd: Command, busy: str) -> None:
        """Diara, 2026-12-22: a game always finishes. Another one asked for meanwhile waits and starts after the
        result and the Master's answer to it; the latest one asked for counts."""
        spec = self._game_spec(cmd.game)
        if spec is None:
            self.note(f"unknown game {cmd.game!r} (Master)")
        elif spec.name == busy:
            self.note(f"game {spec.name} is already on")
        else:
            self.next_game = spec.name
            self.note(f"game {spec.name} waits: {busy} finishes first")
        if cmd.card or cmd.check:
            self.note("card not shown: it came with a game that isn't starting now")
        cmd.game = cmd.card = cmd.check = None

    def _metronome(self, bpm: float) -> list:
        """metronome:N. During a rhythm game it replaces the game's ticks (there is only ever one metronome) and
        ends with the game; the grade stays on the game's own tempo. The game's own tempo again would only
        restart the ticks out of step with the grade (2026-12-21), so that is left out."""
        run = self.game_run
        own = run.spec.metronome_bpm if run is not None else 0
        if self.title is not None or self.pending_game is not None:
            name = self.title["name"] if self.title is not None else self.pending_game[0]
            spec = self._game_spec(name)
            if bpm and spec is not None and spec.metronome_bpm:
                self.note(f"metronome ignored: {spec.name} starts its own when it begins")
                return []
        if own and bpm == own:
            self.note(f"metronome ignored: {run.spec.name} is already ticking at {own:g}")
            return []
        self.note(f"metronome {bpm:g}" + (f" (heard only: {run.spec.name} is still graded at {own:g})" if own and bpm
                                          else "") if bpm else "metronome off")
        seconds = 120.0 if bpm else 0
        if own and bpm:
            seconds = max(1.0, run.ends_at - self.now())
        return [Metronome(bpm, seconds)]

    # ------------------------------------------------------------ cards
    def _card_words(self, text: str | None) -> int:
        n = len((text or "").split())
        return n if n <= self.cfg.card_max_words else 0

    def _card_owns(self, label: str) -> Card | None:
        """The card whose button this is right now: waiting for B2 "ready", or its check about to run or
        running on that button."""
        card = self.card
        if card is None or card.ended:
            return None
        if card.ready_until is not None:
            return card if label == "B2" else None
        if card.run is not None and card.run.result is None and card.run.spec.label == label:
            return card
        return None

    def _card_busy(self) -> bool:
        """Waiting for "ready" or measuring: check-ins and questions wait, B2 belongs to it."""
        card = self.card
        return card is not None and not card.ended and (
            card.ready_until is not None or (card.run is not None and card.run.result is None))

    def _card_standing(self) -> bool:
        card = self.card
        return card is not None and not card.ended and card.result is None

    def _card_says(self, card: Card, extra_words: int, rule: bool) -> list:
        """The card's text (in the Master's tone, if short enough), then the bridge's own fixed lines."""
        lines: list = []
        words = extra_words
        if card.text:
            if len(card.text.split()) <= self.cfg.card_max_words:
                lines.append(Say(card.text, self.tone))
                words += len(card.text.split())
            else:
                self.note(f"card too long to speak ({len(card.text.split())} words, at most "
                          f"{self.cfg.card_max_words}): shown only")
        if rule and card.check is not None:
            lines.append(Say(card.check.rule(), "neutral", ooc=True))
            words += len(card.check.rule().split())
        if rule and card.text:
            lines.append(Say(self.cfg.card_ready_line, "neutral", ooc=True))
            words += len(self.cfg.card_ready_line.split())
        card.speech_until = self.now() + (self.cfg.line_lead_s + self.cfg.line_seconds_per_word * words
                                          if words else 0)
        return lines

    def _game_card(self, text: str, game: str) -> list:
        """card: with game: in one reply - the card goes with the game's rules, and the game grades it."""
        if self._card_standing():
            self._withdraw_card("replaced")
        card = Card(text, self.phase_id, self.now(), game=self._game_spec(game).name)
        self.card = card
        self.note(f'card "{card.short()}" shown with game {card.game}')
        return self._card_says(card, 0, rule=False) + [Post(f"[bridge] Card ({card.game}): {text}")]

    def _new_card(self, text: str, check_text: str | None, line_words: int) -> list:
        check = parse_check(check_text) if check_text else None
        if check_text and check is None:
            self.note(f"check refused: {check_text!r} is not a valid check")
            if not text:
                return []
        if check is not None and check.kind in NEEDS_MIC and not self.mic_confirmed:
            self.note(f"card refused: microphone not confirmed (check:{check.raw})")
            return []
        if check is not None and check.kind not in NEEDS_MIC and not self.cfg.buttons.get(check.label):
            self.note(f"card refused: {check.label} is not set up (check:{check.raw})")
            return []
        if self._card_standing() or self.pending_card is not None:
            self._withdraw_card("replaced")
        card = Card(text, self.phase_id, self.now(), check=check)
        if self.game_run is not None or self.title is not None:
            self.pending_card = card
            name = self.game_run.spec.name if self.game_run is not None else self.title["name"]
            self.note(f'card "{card.short()}" waits for game {name} to end')
            return []
        return self._start_card(card, line_words)

    def _start_card(self, card: Card, extra_words: int = 0) -> list:
        self.card = card
        card.made_at = self.now()
        actions = self._card_says(card, extra_words, rule=True)
        if card.text:
            card.ready_until = max(card.speech_until, self.now()) + self.cfg.card_ready_s
        elif card.check is not None:
            card.run = CheckRun(card.check, max(card.speech_until, self.now()),
                                held=bool(self.held.get(card.check.label)))
        what = (f"check {card.check.raw}" if card.check else "not measured: judge it")
        self.note(f'card "{card.short()}" shown ({what})' + ("; waiting for B2 ready" if card.text else ""))
        post = " ".join(x for x in (card.text, card.check.rule() if card.check else "",
                                    "Press B2 when ready." if card.text else "") if x)
        return actions + [Post(f"[bridge] Card: {post}")]

    def _card_ready(self, how: str) -> list:
        card = self.card
        if card is None or card.ready_until is None:
            return []
        card.ready_until = None
        card.made_at = self.now()            # an unmeasured card stands from here
        if card.check is not None:
            card.run = CheckRun(card.check, max(card.speech_until, self.now()),
                                held=bool(self.held.get(card.check.label)))
        self.note(f"card ready ({how})")
        return self.ask("update", "INFO")

    def _card_result(self, card: Card, result: dict) -> list:
        card.result = {"what": "card", "card": card.short(), "by": "measured", **result}
        card.ended, card.ended_at = True, self.now()
        self.results.append(dict(card.result))
        self.note(f'card "{card.short()}": {result["result"]} - check {result["check"]}: {result["why"]}')
        self.rest_until = self.now() + (self.template.rest_s if self.template else 0)
        return self.ask("card_done", "DECIDE next")

    def _judge(self, verdict: str, reason: str) -> None:
        """judge:pass|miss "reason": the running card, else the last card of THIS phase, else the latest answer
        in this phase. A measured result stands; nothing from an earlier phase is ever scored again."""
        now = self.now()
        game = self.judge_game
        if game is not None and game.get("phase") == self.phase_id:
            self.judge_game = None
            game["grade"] = verdict
            game["why"] = reason
            self.note(f'judged {verdict}: game {game["game"]}' + (f' "{reason}"' if reason else ""))
            return
        card = self.card if (self.card is not None and self.card.phase == self.phase_id) else None
        answer = self.last_answer if (self.last_answer is not None and self.last_answer["phase"] == self.phase_id
                                      and not self.last_answer.get("judged")) else None
        why = f' "{reason}"' if reason else ""
        if card is not None and card.ready_until is None and not card.measured and card.result is None:
            from_answer = answer is not None and answer["at"] >= card.made_at - 0.001
            basis = "from Diara's answer" if from_answer else "the Master's own judgement"
            card.result = {"what": "card", "card": card.short(), "result": verdict, "why": reason,
                           "by": "Master", "basis": basis}
            card.ended, card.ended_at = True, now
            if from_answer:
                answer["judged"] = True
            self.results.append(dict(card.result))
            self.rest_until = now + (self.template.rest_s if self.template else 0)
            self.note(f'judged {verdict}: card "{card.short()}"{why} ({basis})')
            return
        if answer is not None and (card is None or answer["at"] >= card.made_at):
            answer["judged"] = True
            result = {"what": "answer", "question": short(answer["question"]), "answer": answer["answer"],
                      "result": verdict, "why": reason, "by": "Master", "basis": "from Diara's answer"}
            self.results.append(result)
            self.note(f'judged {verdict}: answer {answer["answer"]!r} to "{short(answer["question"])}"{why} '
                      "(from Diara's answer)")
            return
        if card is not None and card.ready_until is not None:
            self.note("judge refused: the card is still waiting for B2 ready")
        elif card is not None and card.measured:
            measured = card.result.get("result") if card.result else "still running"
            self.note(f'judge refused: measured result stands (card "{card.short()}": {measured})')
        elif card is not None:
            self.note(f'judge refused: card "{card.short()}" is already scored')
        else:
            self.note("judge ignored: nothing to judge in this phase")

    # ------------------------------------------------------------ the truth channel
    def _ask_truth(self, question: str, yesno: bool = False) -> list:
        """ask: a marked question. The command is the marker; the prelude is only what it sounds like.
        ask:yesno is answered on B2 (once yes, twice no) or a spoken or typed yes/no."""
        if not yesno and not self.mic_confirmed:
            self.note("ask refused: microphone not confirmed (use ask:yesno)")
            return []
        if self._card_busy():
            self.note("ask refused (a card is waiting for ready or its check is running)")
            return []
        if self.title is not None:
            self.note(f'ask refused (game {self.title["name"]} is waiting for B2 ready)')
            return []
        if self.truth_until is not None:
            self.note("ask refused (a question is already open)")
            return []
        if self.checkin_until is not None:
            self.note("ask refused (a check-in is open)")
            return []
        now = self.now()
        self._close_truth()
        self.truth_question = question
        self.truth_opened_at = now
        self.truth_until = now + float(self.cfg.truth_window_s)
        self.truth_yesno = yesno
        self.truth(f'asked{" (yes/no)" if yesno else ""}: "{question}"', question=question)
        spoken = question
        if (self.prelude and self.prelude_from_master
                and not question.lower().startswith(self.prelude.lower())):
            spoken = f"{self.prelude} {question}"
        if yesno:
            return [Say(spoken, "neutral"), Say(self.cfg.yesno_line, "neutral", ooc=True),
                    Post(f"[bridge] Yes/no question (B2 once = yes, twice = no): {question}")]
        return [Say(spoken, "neutral"),
                Post(f"[bridge] Question (answer aloud, or type it here): {question}")]

    def _remember_answer(self, question: str | None, answer: str) -> None:
        self.last_answer = {"question": question or "", "answer": answer, "phase": self.phase_id,
                            "at": self.now(), "judged": False}

    def _truth_answer(self, text: str, how: str) -> list:
        question = self.truth_question
        took = self.now() - (self.truth_opened_at or self.now())
        self._close_truth()
        self.truth(f'answer ({how}, {took:.0f}s) to "{short(question or "")}": "{text[:self.cfg.heard_max_chars]}"',
                   question=question, answer=text[:500], how=how)
        self._remember_answer(question, text[:200])
        return self.ask("truth", "DECIDE truth")

    @staticmethod
    def _yes_or_no(text: str) -> str | None:
        words = set(re.findall(r"[a-z']+", text.lower()))
        yes, no = bool(words & {"yes", "yeah", "yep", "yup"}), bool(words & {"no", "nope"})
        return "yes" if yes and not no else "no" if no and not yes else None

    def _yesno_answer(self, answer: str, how: str) -> list:
        """yes / no / unclear. An answer also counts as a check-in: the participant was clearly there."""
        question = self.truth_question or ""
        keep = self.save_question
        if answer == "unclear" and self.yesno_retries == 0:
            self.yesno_retries = 1
            self.yesno_presses = []
            self.truth_until = self.now() + float(self.cfg.truth_window_s)
            self.truth(f'answer unclear to "{short(question)}": asked again', question=question)
            return [Say(self.cfg.yesno_unclear_line, "neutral", ooc=True),
                    Post("[bridge] Unclear. B2 once = yes, twice = no.")]
        self._close_truth()
        if answer == "unclear":
            self.truth(f'answer unclear to "{short(question)}"', question=question, answer="unclear", how=how)
        else:
            self.truth(f'answer ({how}): {answer} to "{short(question)}"', question=question, answer=answer,
                       how=how)
        self._remember_answer(question, answer)
        self._schedule_checkin()
        if keep is not None and answer in ("yes", "no"):
            spec = self.custom.get(keep)
            if answer == "yes" and spec is not None:
                replaced = self.saved.save(spec.name, spec.fields)
                self.note(f"game {spec.name} kept for later sessions (Diara said yes)"
                          + (" (replaced the old one)" if replaced else ""))
            else:
                self.note(f"game {keep} not kept (Diara said no)")
        return self.ask("truth", "DECIDE truth")

    def _speech(self, cmd: Command) -> list:
        spoken = cmd.force_tts or len(cmd.text.split()) <= self.cfg.speak_max_words
        tone = cmd.line_tone or self.tone
        self.show_line(cmd.text, tone, spoken, "" if spoken else "too long to be spoken: shown here only")
        return [Say(cmd.text, tone)] if spoken else []

    def _pulse(self, strength: int | None, seconds: float | None = None, target: str | None = None) -> list:
        """A zap inside Diara's limits for that output: anything inside is the Master's to choose; more is capped
        and said; too soon is refused with the time left."""
        now = self.now()
        if target:
            outputs = self.cfg.pulse_named(target)
            if not outputs:
                self.note(f"pulse refused (no pulse output called {target!r})")
                return []
        else:
            outputs = [self.cfg.pulse_output] if self.cfg.pulse_output else []
        if not outputs:
            self.log.write("refused", why="no pulse output configured", device="pulse")
            self.note("pulse refused (no pulse output)")
            return []
        actions = []
        for output_id in outputs:
            role = self.cfg.output(output_id)
            name = role.name
            left = float(role.gap_s) - (now - self.pulse_last.get(output_id, -math.inf))
            if left > 0:
                self.log.write("refused", why="pulse gap", device="pulse", output=name)
                self.note(f"pulse refused (too soon): {name} gap {math.ceil(left)} s remaining")
                continue
            want = int(strength if strength is not None else self.cfg.pulse_intensity)
            length = float(seconds if seconds is not None else self.cfg.pulse_seconds)
            capped = []
            intensity = min(want, int(role.ceiling))
            if want > intensity:
                capped.append(f"strength capped to {intensity} % (asked {want} %)")
            length_now = max(0.1, min(length, float(role.max_seconds)))
            if length > length_now:
                capped.append(f"length capped to {length_now:g} s (asked {length:g} s)")
            if intensity <= 0:
                self.log.write("refused", why="intensity 0", device="pulse")
                continue
            self.pulse_last[output_id] = now
            self.pulse_last_at = now
            self.note(f"pulse {name} {intensity}% {length_now:g}s" + (" - " + "; ".join(capped) if capped else ""))
            actions.append(Pulse(output_id, intensity, length_now))
        return actions

    def pulse_wait(self) -> dict[str, int]:
        """Pulse outputs still in their gap: name -> seconds left (the Master's context line)."""
        now, out = self.now(), {}
        for role in self.cfg.pulse_outputs:
            left = float(role.gap_s) - (now - self.pulse_last.get(role.id, -math.inf))
            if left > 0:
                out[role.name] = math.ceil(left)
        return out

    # ------------------------------------------------------------ patterns
    def _patterns(self, wanted: dict) -> list:
        """pattern:estim=Tide - every DG-LAB output matching the name gets the pattern. A name not in the library
        is refused and said, never silently kept."""
        library = self.cfg.patterns or {}
        actions = []
        for name, pattern in wanted.items():
            outputs = [o for o in self.cfg.any_named(name) if self.cfg.kinds.get(o, "coyote") in ("coyote",
                                                                                                  "opossum")]
            if not outputs:
                self.note(f"pattern refused: no e-stim or vibe output called {name!r}")
                continue
            for output_id in outputs:
                label = self.cfg.output_name(output_id)
                current = self.patterns_now.get(output_id, "the saved one")
                if str(pattern).lower() in ("off", "saved", "default", "none"):
                    self.patterns_now.pop(output_id, None)
                    self.note(f"pattern {label}: back to the saved one")
                    actions.append(Pattern(output_id, None, None, "saved"))
                    continue
                family = self.cfg.kinds.get(output_id, "coyote")
                found = find_pattern(library, family, pattern)
                if found is None:
                    self.note(f"pattern refused: {pattern!r} is not in the library for {label} "
                              f"(still {current})")
                    continue
                shown, key, audio = found
                self.patterns_now[output_id] = shown
                self.note(f"pattern {label}: {shown}" + (" (your audio file)" if audio else ""))
                actions.append(Pattern(output_id, key, audio, shown))
        return actions

    # ------------------------------------------------------------ debt, points, rounds
    def _ledger(self, kind: str, delta: int, reason: str) -> list:
        actions: list = []
        if self.state is State.ENDED:
            return []
        if not delta:
            return []
        if not reason:
            reason = "(no reason given)"
            self.note(f"{kind} changed without a reason: give one with every change")
        threshold = int(self.cfg.debt_threshold if kind == "debt" else self.cfg.points_threshold)
        old, new, clamped = self.ledger.change(kind, delta, reason)
        if clamped:
            self.note(f"{kind} can't go below 0: clamped to 0 (asked {delta:+d} from {old})")
        self.note(f'{kind} {new - old:+d} "{reason}": now {new} of {threshold}')
        if kind == "debt":
            if old < threshold <= new:
                text = f"Debt is at {new}. That is the threshold Diara set. Punishment is available."
                self.note(text + " (round:punishment opens it)")
                actions.append(Post(f"[bridge] {text}"))
            if self.round == "punishment" and new == 0:
                self.round = None
                self.note("punishment over: the debt is paid")
                actions.append(Post("[bridge] Punishment over: the debt is paid."))
        elif old < threshold <= new:
            self.praise_pending = True          # opens as soon as nothing else is open (tick)
        return actions

    def _round(self, what: str) -> list:
        if what == "end":
            if self.round is None:
                self.note("round:end ignored: no round is open")
                return []
            ended, self.round = self.round, None
            if self.truth_wish is not None:
                self._withdraw_truth("round ended")
            self.note(f"{ended} round ended (the Master)")
            return [Post(f"[bridge] {ended.capitalize()} round over.")]
        if what == "punishment":
            debt, threshold = self.ledger.debt, int(self.cfg.debt_threshold)
            if debt < threshold:
                self.note(f"punishment refused: debt {debt} is under the threshold {threshold}")
                return []
            self.round = "punishment"
            self.note(f"punishment round open: debt {debt}")
            return [Post(f"[bridge] Punishment round. Debt: {debt}.")]
        return self._open_praise("the Master")

    def wish_items(self) -> list[str]:
        """The wishes Diara can pick, built from what he has and the limits he set: more or less of each level
        output (never past its ceiling), a rest, and always "no wish"."""
        items = []
        for output_id, level in self.levels.items():
            role = self.cfg.output(output_id)
            if role is None or role.ceiling <= 0:
                continue
            if level < role.ceiling:
                items.append(f"more {role.name}")
            if level > 0:
                items.append(f"less {role.name}")
        items = items[:6]
        items += ["a rest: everything off for a minute", "no wish"]
        return items

    def _open_praise(self, source: str) -> list:
        if self.state is not State.RUNNING:
            self.note("praise refused: not running")
            return []
        if self.truth_until is not None or self._card_busy() or self.title is not None or self.game_run is not None:
            self.praise_pending = True          # opens when the game, question, card or title card is done
            self.note("praise round opens when the current game or question is over")
            return []
        self.praise_pending = False
        self.round = "praise"
        items = self.wish_items()
        self._close_truth()
        now = self.now()
        self.truth_question = "Make a wish"
        self.truth_opened_at = now
        self.truth_until = now + 2 * float(self.cfg.truth_window_s)
        self.truth_yesno = True
        self.truth_wish = items
        self.truth(f"praise round ({source}): wish list " + "; ".join(f"{i + 1} {w}" for i, w in enumerate(items)),
                   question="wish")
        listed = ". ".join(f"{self._number_word(i + 1)}: {w}" for i, w in enumerate(items))
        return [Say("Praise round. Make a wish.", "praise"),
                Say(listed + ". Press two that many times, or say the number.", "neutral", ooc=True),
                Post("[bridge] Praise round. Make a wish (press B2 that many times, say the number, or type it): "
                     + "; ".join(f"{i + 1} = {w}" for i, w in enumerate(items)))]

    @staticmethod
    def _number_word(n: int) -> str:
        return ("zero one two three four five six seven eight nine ten".split() + [str(n)] * 99)[n] if n <= 10 \
            else str(n)

    def _wish_pick(self, text: str) -> int | None:
        """A wish chosen in words: a number ("3", "three") or the wish itself."""
        items = self.truth_wish or []
        low = text.lower()
        words = re.findall(r"[a-z0-9]+", low)
        names = {self._number_word(i): i for i in range(1, 11)}
        for word in words:
            if word.isdigit() and 1 <= int(word) <= len(items):
                return int(word)
            if word in names and names[word] <= len(items):
                return names[word]
        for index, item in enumerate(items, 1):
            if item in low:
                return index
        return None

    def _wish_answer(self, index: int | None, how: str) -> list:
        items = self.truth_wish or []
        if index is None and self.yesno_retries == 0:
            self.yesno_retries = 1
            self.yesno_presses = []
            self.truth_until = self.now() + float(self.cfg.truth_window_s)
            self.truth("wish unclear: asked again", question="wish")
            return [Say("Unclear. Press two that many times, or say the number.", "neutral", ooc=True)]
        self._close_truth()
        self.round = None
        if index is None:
            self.truth("wish unclear: no wish taken", question="wish", answer="unclear", how=how)
        else:
            wish = items[index - 1]
            self.truth(f'wish ({how}): {index} "{wish}"', question="wish", answer=wish, how=how)
            self._remember_answer("wish", wish)
        return self.ask("truth", "DECIDE wish")

    def _level(self, wanted: dict) -> list:
        """wanted: {None: value} for every level output, or {name or group: value}."""
        targets: dict[str, str] = {}
        for name, value in wanted.items():
            outputs = list(self.levels) if name is None else self.cfg.outputs_named(name)
            if not outputs:
                self.note(f"no level output called {name!r}")
            for output in outputs:
                targets[output] = value
        actions = []
        for output, value in targets.items():
            current = self.levels.get(output, 0)
            if value == "hold":
                continue
            if value == "up":
                target = current + 5
            elif value == "down":
                target = current - 5
            elif value[0] in "+-":
                target = current + int(value)
            else:
                target = int(value)
            ceiling = int(self.cfg.ceilings.get(output, 0))
            target = max(0, min(ceiling, int(round(target / 5) * 5)))
            if target != current:
                self.levels[output] = target
                actions.append(SetLevel(output, target))
        if actions:
            self.note("level " + ", ".join(f"{self.cfg.output_name(a.output)} {a.level}%" for a in actions))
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
                    actions += self.pause(f"{label} readings stopped")   # a blip pauses (Diara, 2026-12-20)
        if self.mic_confirmed and now - self.mic_level_at > self.cfg.mic_silent_s and self.state is not State.ENDED:
            self.mic_confirmed = False
            self.note("microphone not confirmed any more (no readings: off, muted in Windows or disconnected)")
        if self.state is State.RUNNING:
            if self.truth_yesno and self.yesno_presses and now - self.yesno_presses[-1] >= self.cfg.yesno_gap_s:
                n = len(self.yesno_presses)
                if self.truth_wish is not None:
                    actions += self._wish_answer(n if 1 <= n <= len(self.truth_wish) else None, "B2")
                else:
                    actions += self._yesno_answer("yes" if n == 1 else "no" if n == 2 else "unclear", "B2")
            if self.truth_until is not None and now > self.truth_until and not self.yesno_presses \
                    and self.truth_wish is not None:
                self.truth("no wish chosen in time", question="wish")
                self._close_truth()
                self.round = None
                actions += self.ask("truth", "DECIDE wish")
            elif self.truth_until is not None and now > self.truth_until and not self.yesno_presses:
                if self.cfg.scheduled_checkins:
                    self.truth(f'no answer to "{short(self.truth_question or "")}" in '
                               f'{float(self.cfg.truth_window_s):g} s: check-in instead', question=self.truth_question)
                    self._close_truth()
                    actions += self._open_checkin()
                else:
                    self.truth(f'no answer to "{short(self.truth_question or "")}" in '
                               f'{float(self.cfg.truth_window_s):g} s', question=self.truth_question)
                    self._close_truth()
                    actions += self.ask("truth", "DECIDE truth")
            elif (self.checkin_until is None and self.truth_until is None and self.checkin_due is not None
                  and now >= self.checkin_due):
                deferred = ((now < self.game_window_until and now - self.checkin_due < self.cfg.checkin_max_defer_s)
                            or (self._card_busy() and now - self.checkin_due < self.cfg.card_defer_s))
                if not deferred:
                    actions += self._open_checkin()
            card = self.card
            if card is not None and not card.ended and self.state is State.RUNNING:
                if card.ready_until is not None and now > card.ready_until:
                    actions += self._card_ready("timeout")
                elif card.run is not None:
                    result = card.run.tick(now)
                    if result:
                        actions += self._card_result(card, result)
                elif not card.measured and card.ready_until is None and now - card.made_at > self.cfg.card_max_s:
                    card.ended = True
                    self.note(f'card "{card.short()}" ended without a result (after {self.cfg.card_max_s:g} s)')
            for label in ("B3", "B4"):
                if (self.pressed.get(label) and self.permission.get(label, 0) < now
                        and now - self.press_t.get(label, now) > self.cfg.sustained_tension_s):
                    self.pressed[label] = False
                    return actions + self.pause(f"{label} held without permission")
        if live and self.checkin_until is not None and now > self.checkin_until:
            if self.cfg.scheduled_checkins:
                self.truth("missed check-in")
                return actions + self.stop("missed check-in")
            if self.state is State.PAUSED:
                self.checkin_until = None   # no deadline: B2 and a "continue" sentence resume whenever ready
        for decision_id, (kind, deadline) in list(self.decisions.items()):
            if now > deadline:
                self.decisions.pop(decision_id)
                self.expired[decision_id] = kind
                while len(self.expired) > 50:
                    self.expired.pop(next(iter(self.expired)))
                self.conductor_misses += 1
                self.log.write("conductor_absent", decision=decision_id, decision_kind=kind)
                self.note(f"conductor absent ({kind}): default applied")
                if kind in DEFAULT_TONE_ON_TIMEOUT and self.state is State.RUNNING:
                    self.tone = DEFAULT_TONE_ON_TIMEOUT[kind]
        if self.state is State.RUNNING:
            run = self.game_run
            if run is not None and now >= run.ends_at:
                actions += self._end_game()
            if self.state is State.RUNNING:
                actions += self._phase_tick()
            if (self.state is State.RUNNING and self.pending_card is not None and self.game_run is None
                    and self.pending_game is None and self.title is None and self.checkin_until is None and self.truth_until is None):
                card, self.pending_card = self.pending_card, None
                actions += self._start_card(card)
            if (self.state is State.RUNNING and self.pending_game is not None and now >= self.pending_game[1]
                    and self.checkin_until is None and self.truth_until is None):
                name, self.pending_game = self.pending_game[0], None
                actions += self.start_game(name, "Master")
            if (self.state is State.RUNNING and self.game_run is None and now >= self.rest_until
                    and self.pending_game is None and self.checkin_until is None and self.truth_until is None
                    and self.pending_card is None and not self._card_standing() and self.title is None
                    and not any(kind in ("truth", "card_done") or (kind == "game_done" and self.next_game)
                                for kind, _d in self.decisions.values())):
                # after an answer or a card, the Master's reaction comes first (a "no" was once followed by
                # the next game 2.5 s later)
                default = self._default_game()
                if default:
                    waited = default == self.next_game
                    self.next_game = None if waited else self.next_game   # once, even if it is refused
                    actions += self.start_game(default, "it waited its turn" if waited else "bridge default")
        if (self.state is State.RUNNING and self.praise_pending and self.truth_until is None
                and not self._card_busy() and self.title is None and self.game_run is None):
            # the points reached Diara's threshold: the praise round opens by itself and spends them
            threshold = int(self.cfg.points_threshold)
            if self.ledger.points >= threshold:
                self.ledger.change("points", -threshold, "praise round opened (threshold reached)")
                self.note(f"points reached {threshold}: praise round opens (points -{threshold}, now "
                          f"{self.ledger.points})")
                actions += self._open_praise("points threshold")
            else:
                actions += self._open_praise("the Master")
        if (self.state is State.RUNNING and self.cfg.master_silent_note_s
                and now - self.last_reply_at >= self.cfg.master_silent_note_s
                and now - self.silent_noted_at >= self.cfg.master_silent_note_s):
            self.silent_noted_at = now
            minutes = (now - self.last_reply_at) / 60
            self.note(f"no reply from you for {minutes:.0f} min: the session is waiting for you (nothing runs "
                      "by itself)")
        if (self.cfg.update_every_s and self.state in (State.RUNNING, State.PAUSED, State.STOPPED)
                and not self.decisions and not self.brief_pending and now - self.last_ask_at >= self.cfg.update_every_s
                and self.log.since(self.marker_t, {"note", "truth"})):
            actions += self.ask("update", "INFO")
        if (self.state is State.STOPPED and self.cfg.alert_url and not self.alerted
                and self.stopped_since is not None and now - self.stopped_since > self.cfg.alert_after_s):
            self.alerted = True
            actions.append(Alert(f"Session stopped {round(now - self.stopped_since)} s ago "
                                 f"({self.stop_reason}) and not confirmed since."))
        return actions

    # ------------------------------------------------------------ manual windows (kept for scripted games)
    def open_game_window(self, seconds: float) -> None:
        self.game_window_until = max(self.game_window_until, self.now() + min(seconds, 30.0))

    def grant(self, label: str, seconds: float) -> None:
        if label in ("B3", "B4") and self.state is State.RUNNING:
            self.permission[label] = self.now() + min(seconds, 30.0)
