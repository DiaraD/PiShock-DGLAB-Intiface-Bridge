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

    @classmethod
    def from_dict(cls, data: dict) -> "Template":
        games = {name: GameSpec.from_dict(name, spec) for name, spec in data.get("games", {}).items()}
        phases = [Phase(p["id"], float(p["start_min"]), p.get("title", p["id"]), list(p.get("games", [])),
                        bool(p.get("break", False))) for p in data["phases"]]
        template = cls(data["id"], data.get("title", data["id"]), float(data["minutes"]), data.get("summary", ""),
                       phases, games, float(data.get("rest_s", 15)), list(data.get("notes_for_master", [])))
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


GRAMMAR = """Reply with commands, one or more lines, segments separated by "|":
  tone:praise|scold|tease|command|cold|neutral     the tone of your spoken line
  speak "short line"                               spoken in the voice if 12 words or fewer (always shown here)
  level:30 | level:up | level:-5 | level:hold      all level outputs (5 % steps, clamped to each ceiling)
  level:estim=30,vibe=+10                          per output or group name
  device:pulse | device:pulse:40 | device:cut      pulse output (0.3 s, at most every 10 s) / everything to zero
  game:Name (start now) | next:Name (after this one) | phase:Name | hint:text | escalate:text
  metronome:90 | metronome:off | countdown:5
  prepare:scold "line"                             make a line now so it plays instantly later (silent)
  voice:name                                       switch voice
  stop:confirm (pause and check on the participant) | stop:now (stop everything)
Unknown parts are ignored. A reply without commands is only shown on screen."""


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
    return f"""[bridge] SESSION BRIEF: {template.title} ({template.minutes:g} min)
{template.summary}

You are the conductor. The bridge runs everything in real time and never waits for you: it sends you what
happened since your last turn whenever there is a decision to make (and at least every {cfg.update_every_s:g} s
while things happen), you answer with commands and one short line. If you are silent, the bridge applies
its default and carries on.

Outputs (the bridge clamps everything to these ceilings):
{outputs}
Buttons: {buttons}. B1 is the participant's stop: it always stops everything, at once, without you.
Safety is not yours to run and never part of a game: B1, the spoken safeword, a stop word typed here,
a missed check-in or a lost button stop everything; bursts pause. You can stop or pause; you can never
resume. Only the participant resumes, in his own words.

Schedule:
{phases}

Games:
{games}

Rules for you:
{notes}
{voice_line}
{GRAMMAR}

Now: send prepare: lines for the opening and phase 1 (up to 20), then wait. The session opens when the
participant presses B2 or types here."""
