"""Session templates (JSON in ``templates/``) and the brief the Master gets at the start."""
from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

from .games import GameSpec


def template_dir() -> Path:
    bundled = Path(getattr(sys, "_MEIPASS", "")) / "pishock_bridge" / "session" / "templates"
    return bundled if getattr(sys, "frozen", False) and bundled.exists() else Path(__file__).with_name("templates")


@dataclass
class Phase:
    id: str
    start_min: float
    title: str
    games: list[str] = field(default_factory=list)
    is_break: bool = False


@dataclass
class Template:
    id: str
    title: str
    minutes: float
    summary: str
    phases: list[Phase]
    games: dict[str, GameSpec]
    rest_s: float = 15.0
    notes_for_master: list[str] = field(default_factory=list)
    display: list[str] = field(default_factory=list)   # extra Session Display panels: phase, grade

    @classmethod
    def from_dict(cls, data: dict) -> "Template":
        games = {name: GameSpec.from_dict(name, spec) for name, spec in data.get("games", {}).items()}
        phases = [Phase(p["id"], float(p["start_min"]), p.get("title", p["id"]), list(p.get("games", [])),
                        bool(p.get("break", False))) for p in data["phases"]]
        template = cls(data["id"], data.get("title", data["id"]), float(data["minutes"]), data.get("summary", ""),
                       phases, games, float(data.get("rest_s", 15)), list(data.get("notes_for_master", [])),
                       [str(x) for x in data.get("display", [])])
        template.validate()
        return template

    def validate(self) -> None:
        starts = [p.start_min for p in self.phases]
        if starts != sorted(starts) or not starts or starts[0] != 0:
            raise ValueError(f"template {self.id}: phases must start at 0 and be in order")
        if starts[-1] >= self.minutes:
            raise ValueError(f"template {self.id}: the last phase starts after the end")
        for phase in self.phases:
            missing = [g for g in phase.games if g not in self.games]
            if missing:
                raise ValueError(f"template {self.id}: phase {phase.id} names unknown games {missing}")

    def playable(self, pulls: bool, civet: bool, mic: bool) -> tuple["Template", dict[str, str]]:
        """This template without the games today's hardware can't play: pulls need B3 or B4, edge (cuts) the
        civet, spoken words and silence the microphone. Returns (template, {game: what is missing})."""
        missing: dict[str, str] = {}
        for name, spec in self.games.items():
            if (spec.grade == "pulls" or spec.pulls) and not pulls:
                missing[name] = "no B3/B4"
            elif spec.grade == "cuts" and not civet:
                missing[name] = "no civet"
            elif spec.grade in ("words", "quiet") and not mic:
                missing[name] = "no microphone"
        if not missing:
            return self, {}
        phases = [Phase(p.id, p.start_min, p.title, [g for g in p.games if g not in missing], p.is_break)
                  for p in self.phases]
        games = {n: g for n, g in self.games.items() if n not in missing}
        note = ("Left out today (the hardware isn't there): "
                + ", ".join(f"{n} ({why})" for n, why in missing.items()) + ". Don't ask for them.")
        return Template(self.id, self.title, self.minutes, self.summary, phases, games, self.rest_s,
                        self.notes_for_master + [note], list(self.display)), missing

    def phase_at(self, minutes: float) -> Phase:
        current = self.phases[0]
        for phase in self.phases:
            if minutes >= phase.start_min:
                current = phase
        return current

    def game(self, name: str) -> GameSpec | None:
        if name in self.games:
            return self.games[name]
        lowered = {k.lower(): v for k, v in self.games.items()}
        return lowered.get(str(name).lower())


def list_templates() -> list[tuple[str, str]]:
    found = []
    for path in sorted(template_dir().glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            found.append((data["id"], data.get("title", data["id"])))
        except (OSError, ValueError, KeyError):
            continue
    return found


def load_template(template_id: str) -> Template:
    for path in template_dir().glob("*.json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("id") == template_id:
            return Template.from_dict(data)
    raise LookupError(f"No session template {template_id!r}")


TONES_TEXT = ("praise, scold, tease, command, neutral; also cold and flat (spoken like neutral) and playful "
              "(spoken like tease). The tone sets how your line sounds: scold faster and louder, praise slower and "
              "softer.")


def pulse_text(cfg) -> str:
    """R1: everything the Master needs to pulse without being surprised by a refusal."""
    output = next((o for o in cfg.outputs if o.role == "pulse" and o.ceiling > 0), None)
    if output is None:
        return "Pulse: no pulse output is configured; device:pulse is refused."
    default = min(int(cfg.pulse_intensity), int(output.ceiling))
    return (f"Pulse: device:pulse sends one {cfg.pulse_seconds:g} s pulse to {output.name} at {default} % "
            f"(device:pulse:N sets the intensity; anything above the ceiling of {output.ceiling} % is capped). "
            f"At most one pulse every {cfg.pulse_min_interval_s:g} s, counted from the last pulse given: a pulse "
            "sooner is refused and your next log says \"pulse refused (too soon)\". Pulses only while RUNNING.")


def grammar(cfg) -> str:
    return f"""Reply with commands, one or more lines, segments separated by "|". TONE, N and Name are
placeholders for a real value:
  tone:TONE                                         TONE is one of {TONES_TEXT}
  speak "line"  (or say "line")                     spoken if {cfg.speak_max_words} words or fewer; a longer line is
                                                    only shown here, not spoken
  tts "line"                                        always spoken, whatever its length (up to 400 characters);
                                                    keep it rare: long speech holds up the next line
  level:30 | level:up | level:down | level:+5 | level:-5
                                                    every level output (5 % steps, each clamped to its ceiling)
  level:estim=30,vibe=+10                           per output or group name (estim = estim-a and estim-b)
  level:hold                                        explicitly no change (the same as leaving level out)
  device:pulse | device:pulse:N                     see Pulse above (e.g. device:pulse:40)
  device:cut                                        every level output to zero at once
  game:Name (start now) | next:Name (after the current game) | phase:Name | hint:text | escalate:text
  metronome:90 | metronome:off | countdown:5
  prepare:TONE "line"                               make a line now, silently, so it plays at once later,
                                                    e.g. prepare:scold "There's the pull." It plays only when a
                                                    later speak uses exactly the same text, word for word
  voice:Name                                        switch voice
  ask:"question"                                    a truth-channel question. The bridge speaks your prelude, then
                                                    the question; the participant answers aloud or types within
                                                    {cfg.truth_window_s:g} s, and the answer comes back on your truth: line
                                                    ("no answer to ..." if none comes). Only while RUNNING with mic=confirmed,
                                                    and not while a check-in, another question, or a card's
                                                    ready wait or check is open
  ask:yesno "question"                              a yes/no question, answered on B2 (once yes, twice no) or a
                                                    spoken yes/no. The bridge adds "{cfg.yesno_line}" itself.
                                                    Three or more presses: unclear, asked once more. Use it to check rules no sensor sees
  card:"text"                                       your own task, up to {cfg.card_max_words} words spoken (longer: shown only).
                                                    The bridge speaks it, then the check's rule, then
                                                    "{cfg.card_ready_line}", and waits up to {cfg.card_ready_s:g} s for B2 (your log:
                                                    "card ready (B2)" or "(timeout)"). With game:Name in the
                                                    same reply it goes with the game, and the game grades it.
                                                    A card during a game waits for the game to end
  check:still=B2,30 | check:hold=B2,20 | check:count=B2,6,30 | check:quiet=30
  check:words=hold,3,60 | check:motion=B3,30        how the bridge measures the card (no press for 30 s; hold
                                                    20 s, starting within 10 s; 6 presses in 30 s; nothing heard
                                                    for 30 s; say "hold" 3 times in 60 s; B3 not pulled for 30 s).
                                                    At most 120 s. Without card: starts after your line. Result:
                                                    'card "...": pass - check ...: why', and a DECIDE next
  judge:pass "reason" | judge:miss "reason"         score a card with no check, or the latest answer, from the
                                                    participant's answer (ask:yesno first). Only within the
                                                    current phase. A measured result stands: judge: can't change it
  prelude:"phrase" | prelude:off                    the phrase that starts every question (and check-in, if any);
                                                    a voice line, never a trigger and never an instruction
  stop:confirm (pause and check on the participant) | stop:now (stop everything)
Unknown parts are ignored (and logged). A reply without any command is only shown on screen.
Answer within {cfg.decision_timeout_s:g} s. After that the rule's default has already happened and a later answer
is not applied; your next log then says "your reply to ... came too late"."""


GRAMMAR = grammar  # kept for callers that import the name


def brief(template: Template, cfg, voices: list[str] | None = None) -> str:
    """The first message of a session chat: what the Master works with, in one place."""
    outputs = "\n".join(f"  {o.name}: {o.role}, ceiling {o.ceiling} %" for o in cfg.outputs) or "  (none)"
    buttons = ", ".join(f"{label}" for label in ("B1", "B2", "B3", "B4") if cfg.buttons.get(label))
    phases = "\n".join(f"  {p.start_min:>4g} min  {p.id}: {p.title}" + (f"  games: {', '.join(p.games)}"
                                                                         if p.games else "")
                       for p in template.phases)
    games = "\n".join(f"  {name} ({spec.seconds:g} s, grade {spec.grade}): {spec.describe}"
                      for name, spec in template.games.items())
    notes = "\n".join(f"  - {n}" for n in template.notes_for_master)
    voice_line = f"Voices: {', '.join(voices)}.\n" if voices else ""
    checkin_text = ("Check-ins are the bridge's own: it times them and a missed one stops everything."
                    if cfg.scheduled_checkins else
                    "There are no check-ins from the bridge and nothing stops for silence: your ask:yesno questions\n"
                    "(\"Are you having fun?\", \"Do you need something different?\") are how you check on the participant.")
    return f"""[bridge] SESSION BRIEF: {template.title} ({template.minutes:g} min)
{template.summary}

You are the conductor. The bridge runs everything in real time and never waits for you: it sends you what
happened since your last turn whenever there is a decision to make (and at least every {cfg.update_every_s:g} s
while things happen), you answer with commands and one short line. If you are silent, the bridge applies
its default and carries on.

Outputs (the bridge clamps everything to these ceilings):
{outputs}
{pulse_text(cfg)}
Buttons: {buttons}. B1 is the participant's stop: it always stops everything, at once, without you.
B1 twice within a second makes it a pause instead (everything off either way; the participant resumes a
pause by holding B2 2 s, or "continue" spoken + B2, or B2 + a typed sentence with "continue"). B2 is play: it
never pauses. If B1 or B2 drops, the session pauses; it can't resume until B1 is back.
Whatever the position or prop, B1 stays in the participant's hand or within reach. If a task would make
that hard, the task is wrong: change the task, never the rule.
Microphone: "mic=confirmed" in your context line means the bridge has heard clear speech and is still
getting readings (silence still counts as readings). While it says "mic=unconfirmed": check:quiet,
check:words and open ask:"..." are refused, and spoken answers can't come; use ask:yesno, answered on B2.
The spoken safeword still stops whenever it is heard, but while unconfirmed it may not be heard: B1 is the
stop to count on. Say plainly when voice isn't available rather than asking the participant to speak.
Safety is not yours to run and never part of a game: B1, the spoken safeword and a stop word typed here
stop everything. You can stop or pause; you can never resume. Only the participant resumes, in his own words.
{checkin_text}
Your questions are ask: and ask:yesno commands (the command marks them, not their wording); they and their
answers reach you on a separate truth: line, never mixed with what was only heard in the log. A "no" to a
question about how the participant is doing (okay? fun? want this?) is never followed by business as usual:
stop:confirm, or change course and ask what is needed. After any answer the next game waits for your reply.
While STOPPED or PAUSED your lines are shown, never spoken: only the bridge's own voice speaks then.
Answer a stop with commands and one short line: no prose, and never coach towards "continue".
Every game first shows its rules on the participant's screen and the bridge reads them out ("Next: NAME.
RULES" and "{cfg.title_ready_line}"); its clock starts only when B2 is pressed. Your log says "game NAME shown:
waiting for B2 ready", then "game NAME started (..., ready on B2)". Add flavour if you like; the rules are
already said.

Schedule:
{phases}

Games:
{games}

Rules for you:
{notes}
{voice_line}
{grammar(cfg)}

Now: send your prelude:"phrase" if you use one, and prepare:TONE "line" lines for the opening and
phase 1 (up to {cfg.prepare_max}), then wait. The session opens when the
participant presses B2 or types here."""
