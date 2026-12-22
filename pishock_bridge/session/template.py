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
    hosted: bool = False        # the Master hosts every game; the length is Diara's (0 = no limit)

    @classmethod
    def from_dict(cls, data: dict) -> "Template":
        games = {name: GameSpec.from_dict(name, spec) for name, spec in data.get("games", {}).items()}
        phases = [Phase(p["id"], float(p["start_min"]), p.get("title", p["id"]), list(p.get("games", [])),
                        bool(p.get("break", False))) for p in data["phases"]]
        template = cls(data["id"], data.get("title", data["id"]), float(data["minutes"]), data.get("summary", ""),
                       phases, games, float(data.get("rest_s", 15)), list(data.get("notes_for_master", [])),
                       [str(x) for x in data.get("display", [])], bool(data.get("hosted", False)))
        template.validate()
        return template

    def validate(self) -> None:
        starts = [p.start_min for p in self.phases]
        if starts != sorted(starts) or not starts or starts[0] != 0:
            raise ValueError(f"template {self.id}: phases must start at 0 and be in order")
        if self.minutes and starts[-1] >= self.minutes:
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
                        self.notes_for_master + [note], list(self.display), self.hosted), missing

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


def load_template(template_id: str, folder: Path | None = None) -> Template:
    for path in (folder or template_dir()).glob("*.json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("id") == template_id:
            return Template.from_dict(data)
    if folder is None and template_id != "hosted":
        return load_template("hosted")          # an old choice (the 30-minute template is gone)
    raise LookupError(f"No session template {template_id!r}")


TONES_TEXT = ("praise, scold, tease, command, neutral; also cold and flat (spoken like neutral) and playful "
              "(spoken like tease). The tone sets how your line sounds: scold faster and louder, praise slower and "
              "softer.")


def pulse_text(cfg) -> str:
    """Every pulse output with Diara's limits, so the Master never guesses why a zap did less."""
    outputs = [o for o in cfg.outputs if o.role == "pulse" and o.ceiling > 0]
    if not outputs:
        return "Pulse: no pulse output is configured; device:pulse is refused."
    first = outputs[0]
    default = min(int(cfg.pulse_intensity), int(first.ceiling))
    length = min(float(cfg.pulse_seconds), float(first.max_seconds))
    limits = "; ".join(f"{o.name}: up to {o.ceiling} % and {o.max_seconds:g} s, at least {o.gap_s:g} s between zaps"
                       for o in outputs)
    return (f"Pulse (zaps), Diara's limits: {limits}. Anything inside them is yours to choose.\n"
            "  device:pulse:STRENGTH:SECONDS, e.g. device:pulse:50:3 (50 %, 3 s) to "
            f"{first.name}; device:pulse:NAME:STRENGTH:SECONDS for another pulse output. device:pulse alone gives "
            f"{default} % for {length:g} s.\n"
            "  More than a limit is capped and your log says \"capped to ...\". A zap inside the gap is refused: "
            "\"pulse refused (too soon): NAME gap N s remaining\", and your context line shows pulse_wait=NAME:Ns "
            "while a gap runs. Zaps only while RUNNING.")


def outputs_text(cfg, connected: dict | None = None) -> str:
    """Every output: its name, what it is, its role, its limits, and whether it is connected right now."""
    kinds = {"coyote": "e-stim (DG-LAB Coyote/Powerbox)", "opossum": "vibe (DG-LAB Opossum)",
             "pishock": "PiShock"}
    lines = []
    for o in cfg.outputs:
        kind = kinds.get(cfg.kinds.get(o.id, ""), "")
        if cfg.kinds.get(o.id) == "pishock":
            kind = "PiShock " + ("shock" if o.id.endswith(":shock") else "vibration")
        role = (f"pulse (zaps up to {o.ceiling} %, {o.max_seconds:g} s, gap {o.gap_s:g} s)" if o.role == "pulse"
                else f"level, ceiling {o.ceiling} %")
        state = ""
        if connected is not None:
            state = ", connected" if connected.get(o.id) else ", NOT CONNECTED"
        lines.append(f"  {o.name}: {role}" + (f" - {kind}" if kind else "") + state)
    if not lines:
        return "  (none)"
    groups = sorted({o.name.split("-")[0] for o in cfg.outputs if "-" in o.name})
    lines.append("  Use only these names. A group is the part before the dash"
                 + (f" ({', '.join(f'{g} = every {g}-...' for g in groups)})" if groups else "")
                 + ". Levels go from 0 up to the ceiling; an output is either level or pulse.")
    return "\n".join(lines)


def patterns_text(cfg) -> str:
    library = cfg.patterns or {}
    families = sorted({cfg.kinds.get(o.id) for o in cfg.outputs if cfg.kinds.get(o.id) in ("coyote", "opossum")})
    if not families or not library:
        return ""
    lines = ["Patterns (how e-stim and vibe feel; change them any time, mid-game too):",
             "  pattern:estim=Tide | pattern:estim-a=\"Air Waves\" | pattern:vibe=Sine | pattern:estim=wav:NAME "
             "(Diara's own file) | pattern:estim=off (back to his saved one). Spaces may be written as dashes.",
             "  Your log confirms the pattern that took effect, or says the name isn't in the library (the old "
             "pattern stays)."]
    for family in families:
        names = ", ".join(label for label, _key in library.get(family, []))
        who = "e-stim" if family == "coyote" else "vibe"
        lines.append(f"  For {who}: {names}.")
    audio = library.get("audio") or {}
    lines.append(f"  Diara's own files (folder {library.get('folder', '?')}): "
                 + (", ".join(f"wav:{n}" for n in audio) if audio else "none yet") + ".")
    return "\n".join(lines)


def ledger_text(cfg, ledger) -> str:
    if ledger is None:
        return ""
    lines = [f"Debt {ledger.debt} of {cfg.debt_threshold} (the threshold Diara set), good-boy points "
             f"{ledger.points} of {cfg.points_threshold}. Both carry over between sessions."]
    for kind in ("debt", "points"):
        reasons = ledger.reasons(kind, 6)
        if reasons:
            lines.append(f"  Latest {kind}: " + "; ".join(reasons) + ".")
    lines += [
        "  debt:+N \"reason\" and points:+N \"reason\" (or -N): you decide what a miss costs and what good earns; "
        "always give the reason. Nothing goes below 0 (clamped, and your log says so).",
        f"  At debt {cfg.debt_threshold} the bridge announces that punishment is available; round:punishment "
        "opens it (only at or over the threshold), or you let it go. In a punishment round you repay the debt "
        "with the outputs you judge right, inside Diara's limits, and take off what each repayment is worth "
        "(debt:-N \"paid: ...\"). It ends when the debt is 0 (or round:end).",
        f"  At {cfg.points_threshold} points a praise round opens by itself (it spends those points). "
        "round:praise opens one at your discretion (it spends nothing). In a praise round Diara picks a wish "
        "from a list built from his limits and devices (or \"no wish\"); his pick comes on your truth: line "
        "with a DECIDE wish, and you grant it inside his limits."]
    return "\n".join(lines)


def games_text(template, saved=None) -> str:
    from .games import GRADE_FIELDS, MEASURE_FIELDS
    games = "\n".join(f"  {name} ({spec.seconds:g} s, grade {spec.grade}): {spec.describe}"
                      + (f" Reports: {GRADE_FIELDS[spec.grade]}." if spec.grade in GRADE_FIELDS else "")
                      for name, spec in template.games.items())
    kept = ""
    if saved is not None and saved.games:
        kept = "\nGames you kept from earlier sessions (game:NAME):\n" + "\n".join(
            f"  {name} ({f.get('measure', '?')}, {f.get('seconds', 60)} s): {f.get('rules', '')}"
            for name, f in saved.games.items())
    measures = "\n".join(f"    {m}: {fields}" for m, fields in MEASURE_FIELDS.items())
    return f"""Games (game:Name). Every result is PASS or MISS with the numbers listed; pulls games need B3/B4,
quiet and spoken-word games need mic=confirmed (refused otherwise):
{games}{kept}
Your own games: game:new name="..." rules="..." measure=MEASURE target=N seconds=N save=ask
  in one reply; the game starts at once (title card first). rules is read and shown on the title card
  as you wrote it: say what to do ("12 presses, any pace"); more than 200 characters is refused, over 30
  words is shown but not read. save=ask (default) asks Diara after the game whether to keep it; save=yes
  keeps it now; save=no plays it once. Optional: tolerance=N, countdown=N, word="..." (words).
  measure=judge is not measured: score it with judge:pass|miss after it ends. What each measure reports:
{measures}"""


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
  device:pulse:STRENGTH:SECONDS | device:pulse     a zap, see Pulse above (e.g. device:pulse:50:3)
  device:cut                                        every level output to zero at once
  pattern:estim=Tide                                an e-stim or vibe pattern, see Patterns above
  game:Name (start now) | next:Name (after the current game) | phase:Name (a label only)
                                                    A game always finishes: another game sent meanwhile waits, and
                                                    starts after the result unless you choose a different one then
  game:new name="..." rules="..." measure=... target=N seconds=N save=ask    your own game, see Games
  debt:+N "reason" | points:+N "reason"             bookkeeping, see Debt above (-N takes off)
  round:punishment | round:praise | round:end
  metronome:90 | metronome:off | countdown:5        rhythm games start their own metronome: don't send one for
                                                    them. Sent during one, it changes what is heard, not the grade
  prepare:TONE "line"                               only before the session opens: makes a line, says nothing,
                                                    e.g. prepare:scold "There's the pull." It is heard only when a
                                                    later speak uses exactly the same text, word for word. During
                                                    play use speak: that is the only way Diara hears you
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


def brief(template: Template, cfg, voices: list[str] | None = None, ledger=None, saved=None,
          connected: dict | None = None) -> str:
    """The first message of a session chat: what the Master works with, in one place."""
    buttons = ", ".join(f"{label}" for label in ("B1", "B2", "B3", "B4") if cfg.buttons.get(label))
    phases = "\n".join(f"  {p.start_min:>4g} min  {p.id}: {p.title}" + (f"  games: {', '.join(p.games)}"
                                                                         if p.games else "")
                       for p in template.phases)
    notes = "\n".join(f"  - {n}" for n in template.notes_for_master)
    voice_line = f"Voices: {', '.join(voices)}.\n" if voices else ""
    checkin_text = ("Check-ins are the bridge's own: it times them and a missed one stops everything."
                    if cfg.scheduled_checkins else
                    "There are no check-ins from the bridge and nothing stops for silence: your ask:yesno questions\n"
                    "(\"Are you having fun?\", \"Do you need something different?\") are how you check on the participant.")
    length = (f"{template.minutes:g} min" if template.minutes else "no time limit")
    hosting = ("You host every game: nothing starts by itself, and if you are silent the bridge waits for you\n"
               "(after 5 minutes your log says you missed your turns; nothing else happens)."
               if getattr(template, "hosted", False) else
               "If you are silent, the bridge applies its default and carries on.")
    schedule = "" if getattr(template, "hosted", False) else f"\nSchedule:\n{phases}\n"
    extra = "\n".join(x for x in (patterns_text(cfg), ledger_text(cfg, ledger)) if x)
    return f"""[bridge] SESSION BRIEF: {template.title} ({length})
{template.summary}

You are the conductor. The bridge runs everything in real time and never waits for you: it sends you what
happened since your last turn whenever there is a decision to make (and at least every {cfg.update_every_s:g} s
while things happen), you answer with commands and one short line. {hosting}

Outputs (trust this list, not memory; the bridge clamps everything to Diara's limits, and he may change them
during the session: your log then says so):
{outputs_text(cfg, connected)}
{pulse_text(cfg)}
{extra}
Buttons: {buttons}. B1 is the participant's stop: it always stops everything, at once, without you.
B1 twice within a second makes it a pause instead (everything off either way). The participant resumes a
pause by holding B2 2 s, or "continue" spoken + B2, or B2 + a typed sentence with "continue". After a stop his
typed sentence leads into a pause first, so he can get back into position. B2 is play: it never pauses. If B1
or B2 drops, the session pauses; it can't resume until B1 is back. A stop or pause restarts the game it broke
off (title card, fresh clock); the interrupted attempt doesn't count.
Whatever the position or prop, B1 stays in the participant's hand or within reach. If a task would make
that hard, the task is wrong: change the task, never the rule.
Microphone: "mic=confirmed" in your context line means the bridge has heard clear speech and is still
getting readings (silence still counts as readings). While it says "mic=unconfirmed": check:quiet,
check:words, quiet/words games and open ask:"..." are refused, and spoken answers can't come; use ask:yesno,
answered on B2. The spoken safeword still stops whenever it is heard, but while unconfirmed it may not be
heard: B1 is the stop to count on. Say plainly when voice isn't available rather than asking the participant
to speak.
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
already said. After a result, say one line with speak: praise a pass, answer a miss. A line you send during a
count-in is said right after it. If a line of yours wasn't heard, your log says so.
{schedule}
{games_text(template, saved)}

Rules for you:
{notes}
{voice_line}
{grammar(cfg)}

Now: send your prelude:"phrase" if you use one, and prepare:TONE "line" lines for the opening
(up to {cfg.prepare_max}), then wait. The session opens when the participant presses B2 or types here."""
