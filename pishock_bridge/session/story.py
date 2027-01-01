"""Stories: pre-written, branching scenes that the bridge plays (docs/STORIES.md is the guide for writers).

This file reads a story and checks it before anyone plays it: every scene, every way through it. The checker
looks for what would break play - a scene nobody can reach or leave, a circle without an end, a movement used
before there is a position, a question or a wait for something Diara was never told to do, a toy that isn't
there - and never judges what a story says.
"""
from __future__ import annotations

import random
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

from ..play.config import TONES
from .. import models
from . import toys as toybox
from .live import load_json
from .ready import POSITIONS, results_path

EVENTS = {  # what a story can wait for -> positions it needs (None: always there)
    "press": None, "tug": None, "loud": None, "legs": None, "said": None,
    "left": ("hands-up",), "right": ("hands-up",), "moved": tuple(POSITIONS), "fidget": ("hands-up", "kneel", "flat"),
}
MOVES = {"left", "right", "moved", "fidget"}       # seen in a button's angle or movement
HEADERS = ("title", "about", "needs", "refusal", "refused", "minutes", "came", "close")
SAID = {"said": r"\b(say|beg|tell)", "legs": r"\b(leg|thigh|knee)", "left": r"\bleft\b", "right": r"\bright\b", "tug": r"\b(pull|tug)", "press": r"\bpress"}   # what a task must name
WORDS_S = 0.42              # seconds a spoken word takes, for the estimated length
MAX_CHARS = 340
ZAP_MARK = re.compile(r"\{\s*zap(?:\s+(\d+))?\s*\}", re.I)
NAME = r"[a-z0-9][a-z0-9 _\-]*"


@dataclass
class Step:
    line: int
    verb: str
    text: str = ""
    name: str = ""                      # output, position, event ...
    number: float = 0
    number2: float = 0
    tone: str = ""
    targets: dict = field(default_factory=dict)    # event or answer -> scene
    more: dict = field(default_factory=dict)       # breath: from, to, zaps, at, squirm, cap
    ways: list = field(default_factory=list)       # "->" with several scenes: one at random


@dataclass
class Scene:
    name: str
    line: int
    steps: list = field(default_factory=list)
    refuse: str = ""                    # where a refusal leads (else the scene's own way out)
    most: int = 0                       # played at most this often ...
    then: str = ""                      # ... then this scene instead
    calls: dict = field(default_factory=dict)      # breath: "taunt" and "hurry" -> [Step]
    words: tuple = ()                   # "listen": the words the event "said" waits for
    idea: str = ""                      # "try:" - an experiment, and what to call it when asking about it

    def way_out(self) -> str:
        """Where a refusal or *Skip* leads: refuse, else how the scene ends when nothing happens."""
        if self.refuse:
            return self.refuse
        last = self.steps[-1] if self.steps else None
        if last is None:
            return ""
        if last.verb in ("go", "mix"):
            return last.ways[0]
        return last.targets.get("time") or last.targets.get("no") or ("end" if last.verb == "end" else "")


@dataclass
class Story:
    title: str = ""
    headers: dict = field(default_factory=dict)
    scenes: dict = field(default_factory=dict)
    problems: list = field(default_factory=list)   # (line, text): the story can't be played
    text: str = ""

    @property
    def needs(self) -> list[str]:
        return [n.strip().lower() for n in self.headers.get("needs", "").split(",") if n.strip()]

    @property
    def came(self) -> str:
        """Where it goes on when Diara finishes early (three presses, or saying it): `came:`, else a scene [down]."""
        return self.headers.get("came", "").lower() or ("down" if "down" in self.scenes else "")

    @property
    def first(self) -> str:
        return next(iter(self.scenes), "")

    @property
    def refusal(self) -> int:
        try:
            return max(0, min(100, int(self.headers.get("refusal", 1))))
        except ValueError:
            return 1

    def positions(self) -> list[str]:
        out = []
        for scene in self.scenes.values():
            out += [s.name for s in scene.steps if s.verb == "ready" and s.name not in out]
        return out

    def uses_legs(self) -> bool:
        return any("legs" in step.targets or step.more.get("squirm") for s in self.scenes.values() for step in s.steps)

    # -------------------------------------------- which buttons a scene reads movement from (the rest stay quiet)
    def reads(self, name: str, position: str = "") -> set[str]:
        """The buttons that must be in movement mode in this scene, entered in this position. A pull, a press and
        the hook are presses: they never need it. Held breath keeps B2 there, so a dead link is noticed at once."""
        need: set[str] = set()
        scene = self.scenes.get(name)
        for step in scene.steps if scene else ():
            if step.verb == "ready":
                position = "" if step.name == "press" else step.name
                need |= _turning(position)
            if MOVES & set(step.targets):
                need |= _turning(position)
            if "legs" in step.targets or step.more.get("squirm"):
                need.add("B4")
            if step.verb == "breath":
                need.add("B2")
        return need

    def ways(self, name: str) -> tuple[set[str], bool]:
        """(scenes that can follow while the position taken before still counts, whether this scene uses it)"""
        scene = self.scenes.get(name)
        if scene is None:
            return set(), False
        out = {scene.refuse, scene.then, self.came}
        for step in scene.steps:
            if step.verb == "ready":
                return out, False
            if MOVES & set(step.targets):
                return out, True
            out |= {t for t in (*step.targets.values(), *step.ways) if isinstance(t, str)}
            if step.verb == "mix":
                out |= set(self.ideas())
        return out, False

    def still_counts(self, name: str) -> bool:
        """Can this scene, or one that follows before the next "ready", still use the position taken before?"""
        seen, left = set(), [name]
        while left:
            here = left.pop()
            if here in seen or here not in self.scenes:
                continue
            seen.add(here)
            following, used = self.ways(here)
            if used:
                return True
            left += following
        return False

    def ideas(self) -> dict[str, str]:
        """scene -> what the experiment is called"""
        return {s.name: s.idea for s in self.scenes.values() if s.idea}

    def side_lines(self) -> list[tuple[str, str]]:
        """What is only said when Diara refuses or is too close: the story plays without them, too."""
        return ([(self.headers["refused"], "scold")] if self.headers.get("refused") else []) + [
            (v, "tease") for v in (versions(self.headers["close"]) if self.headers.get("close") else [])]

    def lines(self) -> list[tuple[str, str]]:
        """Every line the voice will need: (text, tone), without the zap marks, each once, every version of it."""
        out = []
        for scene in self.scenes.values():
            for step in (*scene.steps, *(c for calls in scene.calls.values() for c in calls)):
                if step.verb in ("say", "task", "voice", "ask", "taunt", "hurry"):
                    for version in versions(step.text):
                        item = (spoken(step, version), step.tone)
                        if item not in out:
                            out.append(item)
        return out


def _turning(position: str) -> set[str]:
    """The buttons whose angle tells whether this position is kept. The hook is a steady press of B3."""
    return set(POSITIONS[position][1]) if position and position != "hook" else set()


def clean(text: str) -> str:
    text = text.strip()
    if len(text) > 1 and text[0] in "\"“" and text[-1] in "\"”":
        text = text[1:-1]
    return text.strip()


def versions(text: str) -> list[str]:
    """"One line || another" is two versions: each time one of them is said."""
    return [part.strip() for part in text.split("||") if part.strip()] or [text]


def spoken(step: Step, text: str | None = None) -> str:
    text = re.sub(r"\s{2,}", " ", ZAP_MARK.sub(" ", versions(step.text)[0] if text is None else text)).strip()
    return text + " One press for yes, two presses for no." if step.verb == "ask" else text


def zap_marks(text: str) -> list[tuple[float, float]]:
    """[(how far into the line 0..1, strength)] of every {zap}."""
    out, total = [], max(1, len(ZAP_MARK.sub("", text)))
    before = 0
    for match in ZAP_MARK.finditer(text):
        out.append((min(1.0, (match.start() - before) / total), float(match.group(1) or 30)))
        before += len(match.group(0))
    return out


def plain(text: str) -> str:
    return re.sub(r"[^a-z0-9']+", " ", text.lower()).strip()


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "story"


# ------------------------------------------------------------------ reading
def parse(text: str) -> Story:
    story = Story(text=text)
    scene = None

    def bad(number, what):
        story.problems.append((number, what))
    for number, raw in enumerate(text.replace("\r", "").replace("→", "->").split("\n"), 1):
        line = raw.strip()
        if not line or line.startswith(("#", "```", "//", "**", "---")):
            continue
        if not story.headers and scene is None and line[0] != "[" and line.partition(":")[0].strip().lower() not in HEADERS:
            continue
        head = re.fullmatch(r"\[\s*(" + NAME + r")\s*\]", line, re.I)
        if head:
            name = head.group(1).strip().lower()
            if name in story.scenes or name == "end":
                bad(number, f"the scene name [{name}] is taken")
            scene = story.scenes[name] = Scene(name, number)
            continue
        if scene is None:
            key, colon, value = line.partition(":")
            if colon and key.strip().lower() in HEADERS:
                story.headers[key.strip().lower()] = clean(value)
            else:
                bad(number, f"not understood before the first [scene]: {line[:50]}")
            continue
        try:
            step = _step(line, number, scene)
        except ValueError as exc:
            bad(number, str(exc))
            continue
        if step is not None:
            scene.steps.append(step)
    story.title = story.headers.get("title", "").strip()
    if not story.title:
        bad(1, "the story has no title: line")
    if not story.scenes:
        bad(1, "the story has no [scene]")
    return story


def _targets(text: str, allowed) -> dict:
    out = {}
    for part in re.split(r"[,|]", text):
        found = re.fullmatch(r"\s*([a-z]+)\s*->\s*(" + NAME + r")\s*", part, re.I)
        if not found or found.group(1).lower() not in allowed:
            raise ValueError(f"expected \"{'|'.join(allowed)} -> scene\", got \"{part.strip()[:40]}\"")
        out[found.group(1).lower()] = found.group(2).strip().lower()
    return out


def _number(text: str, low: float, high: float, what: str) -> float:
    try:
        value = float(text.strip().rstrip("%s "))
    except ValueError:
        raise ValueError(f"{what}: a number was expected, got \"{text.strip()[:20]}\"") from None
    if not low <= value <= high:
        raise ValueError(f"{what} must be {low:g} to {high:g}")
    return value


def _line_text(text: str, verb: str) -> str:
    text = clean(text)
    if not text:
        raise ValueError(f"{verb} has no text")
    if re.search(r"[{}]", ZAP_MARK.sub("", text)):
        raise ValueError("only {zap} or {zap 60} can stand in braces")
    if max(len(part) for part in versions(text)) > MAX_CHARS:
        raise ValueError(f"{verb} is too long to say in one go ({max(map(len, versions(text)))} characters, at most {MAX_CHARS}): "
                         "split it into two lines")
    return text


def _step(line: str, number: int, scene: Scene) -> Step | None:
    if line.startswith("->"):
        ways = [w.strip().lower() for w in line[2:].split("|")]
        if not all(re.fullmatch(NAME, w) for w in ways):
            raise ValueError(f"-> needs a scene name, got \"{line[2:].strip()[:40]}\"")
        return Step(number, "go", ways=ways)
    match = re.match(r"([a-z]+)\b\s*(.*)$", line, re.I)
    if not match:
        raise ValueError(f"not understood: {line[:50]}")
    verb, rest = match.group(1).lower(), match.group(2)
    if verb == "end" and not rest:
        return Step(number, "end")
    if verb in ("say", "task", "taunt", "hurry"):
        found = re.match(r"(?:([a-z]+)\s*:|(" + "|".join(TONES) + r")\b|:)?\s*(.*)$", rest, re.I)
        tone, text = (found.group(1) or found.group(2) or "").lower(), found.group(3)
        tone = tone or ("neutral" if verb == "task" else "tease")
        if tone not in TONES:
            raise ValueError(f"unknown tone \"{tone}\" (use {', '.join(TONES)})")
        step = Step(number, verb, text=_line_text(text, verb), tone=tone)
        if verb in ("taunt", "hurry"):
            scene.calls.setdefault(verb, []).append(step)
            return None
        return step
    if verb == "voice":
        name, colon, text = rest.partition(":")
        if not colon or not name.strip():
            raise ValueError("write it as \"voice vibe: text\"")
        name, _space, tone = name.strip().lower().rpartition(" ")
        if not name or tone not in TONES:
            name, tone = f"{name} {tone}".strip(), "tease"
        return Step(number, "voice", name=name, text=_line_text(text, verb), tone=tone)
    if verb == "ask":
        question, bar, answers = rest.lstrip(": ").partition("|")
        if not bar:
            raise ValueError("write it as \"ask: question | yes -> scene, no -> scene\"")
        targets = _targets(answers, ("yes", "no", "none"))
        if not {"yes", "no"} <= set(targets):
            raise ValueError("ask needs both yes -> and no ->")
        return Step(number, "ask", text=_line_text(question, verb), tone="neutral", targets=targets)
    if verb == "level":
        name, _space, value = rest.replace(":", " ").strip().rpartition(" ")
        if not name:
            raise ValueError("write it as \"level vibe 40\"")
        return Step(number, "level", name=name.strip().lower(), number=_number(value, 0, 100, "level"))
    if verb == "climb":
        found = re.fullmatch(r"(.+?)\s+(?:from\s+)?([\d.]+)\s*%?\s+to\s+([\d.]+)\s*%?\s+"
                             r"(?:in\s+([\d.]+)\s*s?|to\s+the\s+end)", rest.strip(), re.I)
        if not found:
            raise ValueError("write it as \"climb vibe 20 to 70 in 60\" (seconds) or \"climb vibe 20 to 70 to the end\"")
        step = Step(number, "climb", name=found.group(1).lower(), number=_number(found.group(2), 0, 100, "climb"),
                    number2=_number(found.group(3), 0, 100, "climb"))
        step.more = {"in": _number(found.group(4), 1, 3600, "climb seconds") if found.group(4) else 0}
        return step
    if verb == "pattern":
        name, _space, pattern = rest.strip().partition(" ")
        if not pattern.strip():
            raise ValueError("write it as \"pattern estim Tide\"")
        return Step(number, "pattern", name=name.lower(), text=pattern.strip())
    if verb == "zaps":
        found = re.fullmatch(r"(\d+)(?:\s+at\s+(\d+))?\s+(?:in\s+(\d+)|to\s+the\s+end)", rest.strip(), re.I)
        if not found:
            raise ValueError("write it as \"zaps 3 at 40 in 60\" (how many, how strong, within how many seconds), or "
                             "\"zaps 3 at 40 to the end\"")
        return Step(number, "zaps", number=_number(found.group(1), 1, 50, "zaps"), more={
            "at": _number(found.group(2) or "30", 1, 100, "zaps"), "in": _number(found.group(3), 1, 1800, "zaps") if found.group(3) else 0})
    if verb == "zap":
        return Step(number, "zap", number=_number(rest, 1, 100, "zap") if rest else 30)
    if verb == "punish":
        amount, _colon, reason = rest.partition(":")
        return Step(number, "punish", number=_number(amount, 1, 100, "punish") if amount.strip() else 50,
                    text=clean(reason))
    if verb == "debt":
        amount, _colon, reason = rest.partition(":")
        return Step(number, "debt", number=_number(amount, -100, 100, "debt"), text=clean(reason) or "from the story")
    if verb == "ready":
        name = rest.strip().lower().rstrip(":") or "hands-up"
        if name != "press" and name not in POSITIONS:
            raise ValueError(f"unknown position \"{name}\" (use {', '.join(POSITIONS)}, or press)")
        return Step(number, "ready", name=name)
    if verb == "wait":
        seconds, colon, events = rest.partition(":")
        shortest, _to, longest = seconds.lower().partition(" to ")
        step = Step(number, "wait", number=_number(shortest, 0.1, 1800, "wait"))
        if _to:
            step.number2 = _number(longest, step.number, 1800, "wait")
        if colon:
            step.targets = _targets(events, (*EVENTS, "time"))
        return step
    if verb == "on":
        return Step(number, "on", targets=_targets(rest, tuple(EVENTS)))
    if verb == "refuse":
        scene.refuse = _targets("refuse " + rest, ("refuse",))["refuse"]
        return None
    if verb == "max":
        found = re.fullmatch(r"(\d+)\s*->\s*(" + NAME + r")", rest.strip(), re.I)
        if not found or not 1 <= int(found.group(1)) <= 50:
            raise ValueError("write it as \"max 3 -> other scene\" (1 to 50)")
        scene.most, scene.then = int(found.group(1)), found.group(2).strip().lower()
        return None
    if verb == "breath":
        total, _colon, rest = rest.partition(":")
        found = re.fullmatch(r"(\d+)(?:\s+plus\s+(\d+)\s+per\s+debt)?(?:\s+up\s+to\s+(\d+))?", total.strip(), re.I)
        climb = re.search(r"climb\s+([a-z\- ]+?)\s+(\d+)\s+to\s+(\d+)", rest, re.I)
        if not found or not climb:
            raise ValueError("write it as \"breath 90 plus 10 per debt up to 240: climb all 40 to 100, zaps 8 at 50, "
                             "squirm 40\"")
        zaps = re.search(r"zaps\s+(\d+)(?:\s+at\s+(\d+))?", rest, re.I)
        squirm = re.search(r"squirm(?:\s+(\d+))?", rest, re.I)
        return Step(number, "breath", name=climb.group(1).lower(), number=_number(found.group(1), 5, 1800, "breath"),
                    number2=float(found.group(2) or 0), more={
                        "from": _number(climb.group(2), 0, 100, "climb"), "to": _number(climb.group(3), 0, 100, "climb"),
                        "cap": float(found.group(3) or 1800), "zaps": int(zaps.group(1)) if zaps else 0,
                        "at": float((zaps and zaps.group(2)) or 40),
                        "squirm": float(squirm.group(1) or 40) if squirm else 0})
    if verb == "recall":
        found = re.fullmatch(r"(\d+)(?:\s+to\s+(\d+)\s+(?:in\s+(\d+)|to\s+the\s+end))?", rest.strip(), re.I)
        if not found:
            raise ValueError("write it as \"recall 60\" or \"recall 60 to 100 in 40\"")
        low = _number(found.group(1), 0, 100, "recall")
        return Step(number, "recall", number=low, number2=_number(found.group(2) or str(low), 0, 100, "recall"), more={
            "in": _number(found.group(3), 1, 3600, "recall seconds") if found.group(3) else 0,
            "climbs": found.group(2) is not None})
    if verb == "if":
        found = re.fullmatch(r"(kept|clean)\s*->\s*(" + NAME + r")\s*[,|]\s*else\s*->\s*(" + NAME + ")", rest.strip(), re.I)
        if not found:
            raise ValueError("write it as \"if kept -> scene, else -> scene\" (kept or clean)")
        return Step(number, "if", name=found.group(1).lower(), targets={"yes": found.group(2).strip().lower(),
                                                                        "no": found.group(3).strip().lower()})
    if verb == "listen":
        scene.words = tuple(w.strip().lower() for w in re.split(r"[,|]", rest.lstrip(": ")) if w.strip())
        if not scene.words:
            raise ValueError("write it as \"listen please, more\" (the words that count)")
        return None
    if verb == "try":
        scene.idea = _line_text(rest.lstrip(": "), verb)[:120].rstrip(".")
        return None
    if verb == "mix":
        found = re.fullmatch(r"(\d+)\s*->\s*(" + NAME + r")", rest.strip(), re.I)
        if not found or not 1 <= int(found.group(1)) <= 20:
            raise ValueError("write it as \"mix 2 -> next scene\" (1 to 20)")
        return Step(number, "mix", number=int(found.group(1)), ways=[found.group(2).strip().lower()])
    raise ValueError(f"unknown command \"{verb}\"")


# ------------------------------------------------------------------ checking
def check(story: Story, cfg=None, toys: dict | None = None, patterns: dict | None = None, rounds: int = 300) -> dict:
    """{"problems": [...], "hints": [...], "summary": str, "ok": bool}. Problems keep a story from starting."""
    problems = [f"line {n}: {t}" for n, t in story.problems]
    hints: list[str] = []
    if story.scenes:
        _names(story, problems)
    if not problems:                     # every scene and name is right: now all mistakes in the ways at once
        _circles(story, problems)
        seen = _walk(story, problems, hints)
        for name in story.scenes:
            if name not in seen:
                hints.append(f"[{name}] is never reached: no way leads there")
    if cfg is not None:
        _gear(story, cfg, toys or {"places": {}, "today": []}, patterns, problems, hints)
    summary = ""
    if not problems:
        times = sorted(_play(story, random.Random(n)) for n in range(rounds))
        summary = (f"{len(story.scenes)} scenes, every way through them checked, and played {rounds} times with random "
                   f"answers: it always ended, after {times[0] / 60:.0f} to {times[-1] / 60:.0f} minutes")
    return {"problems": list(dict.fromkeys(problems)), "hints": list(dict.fromkeys(hints)), "summary": summary,
            "ok": not problems}


def _exits(scene: Scene) -> list[tuple[int, str]]:
    out = [(scene.line, scene.refuse)] if scene.refuse else []
    if scene.then:
        out.append((scene.line, scene.then))
    for step in scene.steps:
        out += [(step.line, w) for w in step.ways]
        out += [(step.line, t) for t in step.targets.values() if isinstance(t, str)]
    return out


def _names(story: Story, problems: list) -> None:
    for text, _tone in story.side_lines():
        if len(text) > MAX_CHARS:
            problems.append(f"line 1: refused/close: too long ({len(text)} characters, at most {MAX_CHARS})")
    if story.came and story.came not in story.scenes:
        problems.append(f"line 1: came: there is no scene [{story.came}]")
    for scene in story.scenes.values():
        for line, target in _exits(scene):
            if target != "end" and target not in story.scenes:
                problems.append(f"line {line}: there is no scene [{target}]")
        if not scene.steps:
            problems.append(f"line {scene.line}: [{scene.name}] is empty")
            continue
        for step in scene.steps[:-1]:
            if step.verb in ("go", "end", "ask", "mix", "if") or (step.verb == "wait" and "time" in step.targets):
                problems.append(f"line {step.line}: nothing after this line in [{scene.name}] can ever play")
        last = scene.steps[-1]
        if last.verb == "mix" and not story.ideas():
            problems.append(f"line {last.line}: nothing to mix in: no scene has a try: line")
        if not (last.verb in ("go", "end", "ask", "mix", "if") or (last.verb == "wait" and "time" in last.targets)):
            problems.append(f"line {last.line}: [{scene.name}] has no way out: finish it with \"-> scene\" or \"end\"")


def _next(scene: Scene) -> set:
    return {t for _l, t in _exits(scene) if t != "end"}


def _circles(story: Story, problems: list) -> None:
    """Every circle needs a scene with ``max``, else a story might never end."""
    free = {n: {t for t in _next(s) if not story.scenes[t].most} for n, s in story.scenes.items() if not s.most}
    state: dict[str, int] = {}

    def visit(name, trail):
        state[name] = 1
        for target in sorted(free[name]):
            if state.get(target) == 1:
                ring = trail[trail.index(target):] if target in trail else [target]
                problems.append(f"[{'] -> ['.join(ring + [target])}] can go round forever: give one of them "
                                "\"max 3 -> another scene\"")
            elif target not in state:
                visit(target, trail + [target])
        state[name] = 2
    for name in free:
        if name not in state:
            visit(name, [name])
    # and "max" itself must lead somewhere: a circle of scenes that are all used up would never end either
    for scene in story.scenes.values():
        hop, seen = scene.then, set()
        while hop and hop != "end" and story.scenes[hop].then:
            if hop in seen:
                problems.append(f"line {scene.line}: the \"max\" ways of [{scene.name}] lead round in a circle")
                break
            seen.add(hop)
            hop = story.scenes[hop].then


def _walk(story: Story, problems: list, hints: list) -> set:
    """Every way through the story, with what is true on the way: the position taken and which outputs are on."""
    begin = (story.first, "", frozenset())
    todo, done = [begin], {begin}

    def go(target, position, live):
        for name in (target, *([story.scenes[target].then] if target != "end" and story.scenes[target].then else [])):
            state = (name, position, live)
            if name != "end" and state not in done:
                done.add(state)
                todo.append(state)
    while todo:
        name, position, live = todo.pop()
        scene = story.scenes[name]
        told, armed = False, {}
        tasks = " ".join(s.text for s in scene.steps if s.verb == "task").lower()
        tasked = bool(tasks)

        def leave(event, target, pos, on):
            go(target, "" if event in ("moved", "left", "right") else pos, on)
        if scene.refuse:
            go(scene.refuse, position, live)
        if story.came:
            go(story.came, position, frozenset())
        for step in scene.steps:
            where = f"line {step.line}: [{name}]"
            events = {e: t for e, t in step.targets.items() if e in EVENTS} if step.verb in ("wait", "on") else {}
            if step.verb == "task":
                told = True
            elif step.verb == "ready":
                if not told:
                    problems.append(f"{where} waits for button two, but no task: line before it says what to do")
                elif not re.search(SAID["press"], tasks):
                    problems.append(f"{where} waits for button two, but the task: line doesn't say to press it")
                position = position if step.name == "press" else step.name
            elif step.verb == "breath":
                if not re.search(r"\bhold(ing)?\b[^.]*\bbutton", tasks):
                    problems.append(f"{where} waits for held breath, but the task: line doesn't say to hold button two")
                live = live | {step.name}
            elif step.verb == "recall":
                live = live | {"all"}
            elif step.verb in ("level", "climb"):
                on = step.number if step.verb == "level" else max(step.number, step.number2)
                live = (live | {step.name}) if on else (frozenset() if step.name == "all" else live - {step.name})
            elif step.verb == "voice" and not live:
                hints.append(f"{where} the voice as vibration starts from zero: it will use 40")
            if "said" in events and not scene.words:
                problems.append(f"{where} waits for \"said\", but no \"listen word, word\" says which words count")
            for event, target in events.items():
                if not (told or (step.verb == "on" and tasked)):
                    problems.append(f"{where} waits for \"{event}\", but no task: line before it says what to do")
                elif event in SAID and not re.search(SAID[event], tasks):
                    problems.append(f"{where} waits for \"{event}\", but the task: line doesn't tell him to "
                                    f"{ {'tug': 'pull', 'legs': 'do anything with his legs', 'said': 'say something', 'press': 'press button two'}.get(event, f'lower his {event} hand') }")
                needs = EVENTS[event]
                if needs and position not in needs:
                    problems.append(f"{where} uses \"{event}\", but on one way here Diara isn't in position "
                                    f"({' or '.join(needs)}): add a task: and \"ready {needs[0]}\" first")
                if step.verb == "on":
                    armed[event] = target
                else:
                    leave(event, target, position, live)
            for event, target in armed.items():
                leave(event, target, position, live)
            for key in ("time", "yes", "no", "none"):
                if key in step.targets:
                    go(step.targets[key], position, live)
            for way in (*step.ways, *(story.ideas() if step.verb == "mix" else ())):
                go(way, position, live)
    return {name for name, _p, _l in done}


def _gear(story: Story, cfg, toys: dict, patterns, problems: list, hints: list) -> None:
    known = toybox.known_names(cfg)
    for scene in story.scenes.values():
        for step in scene.steps:
            if step.verb in ("level", "climb", "pattern", "voice", "breath"):
                if step.name not in known:
                    problems.append(f"line {step.line}: there is no output or place called \"{step.name}\"")
                elif step.name != "all" and not toybox.outputs_at(toys, cfg, step.name):
                    problems.append(f"line {step.line}: nothing is set up at \"{step.name}\" (see Toys)")
            if step.verb == "pattern" and patterns:
                families = {cfg.kinds.get(o.id) for o in toybox.outputs_at(toys, cfg, step.name)}
                if families and not any(toybox.pattern_for(patterns, f, step.text) for f in families):
                    hints.append(f"line {step.line}: there is no pattern called \"{step.text}\": the one before goes on")
    verbs = {s.verb for scene in story.scenes.values() for s in scene.steps}
    marked = any(ZAP_MARK.search(s.text) for scene in story.scenes.values() for s in scene.steps)
    if (verbs & {"zap", "zaps", "punish"} or marked) and not toybox.outputs_at(toys, cfg, "all", "pulse"):
        problems.append("it zaps, but no output is set to Pulse on the Session page")
    if any(s.verb == "breath" for scene in story.scenes.values() for s in scene.steps) and "zap" not in verbs:
        verbs.add("zap")
    ready = load_json(results_path())
    zaps = ready.get("zaps", {}).get("numbers", {})
    if ("zap" in verbs or "zaps" in verbs or "punish" in verbs) and not (zaps.get("real") and zaps.get("sting")):
        hints.append("\"Zaps that sting\" must be measured (again): until then every zap has your default strength")
    if story.uses_legs():
        if not cfg.buttons.get("B4"):
            problems.append("it notices his legs, but B4 is not set up")
        elif ready.get("legs", {}).get("state") != "pass":
            hints.append("\"Legs\" isn't measured yet (Get ready): it uses a rough limit")
    for position in story.positions():
        if position == "press":
            continue
        labels = POSITIONS[position][1]
        missing = [b for b in labels if not cfg.buttons.get(b)]
        if missing:
            problems.append(f"it uses \"{position}\", but {' and '.join(missing)} is not set up")
        elif ready.get(position, {}).get("state") != "pass":
            hints.append(f"\"{position}\" isn't measured yet (Get ready): it uses rough limits")
    if {"kneel", "flat"} <= set(story.positions()):
        problems.append("it uses both \"kneel\" (B4 on the shin) and \"flat\" (B4 on the thigh): B4 can't be on both")
    for need in story.needs:
        if need in toybox.HAND_TOYS and need not in toys["today"]:
            hints.append(f"it needs your {need}: tick it under Toys when it is there")
        elif need not in toybox.HAND_TOYS and need not in known and need not in ("zap", "microphone"):
            hints.append(f"it needs \"{need}\", which the bridge doesn't know")
    if "hands-up" in story.positions():
        busy = [n for n in story.needs if n in ("magic wand", "onahole", "dildo", "handy")]
        if busy:
            hints.append(f"your hands are up with the buttons in it, so tell yourself when to pick up: {', '.join(busy)}")
    hints += toybox.clashes(toys, cfg)


def _play(story: Story, dice: random.Random) -> float:
    """One pretend run with random answers. Returns its length in seconds."""
    name, seconds, visits = story.first, 0.0, {}
    mixed: set = set()
    while name != "end":
        scene = story.scenes[name]
        visits[name] = visits.get(name, 0) + 1
        if scene.most and visits[name] > scene.most:
            name = scene.then
            continue
        armed, following = {}, ""
        for step in scene.steps:
            took = len(spoken(step).split()) * WORDS_S + 0.6 if step.verb in ("say", "task", "voice", "ask") else 0
            took += {"ready": 6, "ask": 3, "punish": 4, "wait": max(step.number, step.number2),
                     "breath": min(step.more.get("cap", 0), step.number + 4 * step.number2) * 1.7}.get(step.verb, 0)
            here = dict(armed)
            if step.verb == "on":
                armed.update(step.targets)
                continue
            if step.verb == "wait":
                here.update({k: v for k, v in step.targets.items() if k != "time"})
            if here and took and dice.random() < min(0.6, took / 60):
                seconds += took * dice.random()
                following = dice.choice(sorted(here.values()))
                break
            seconds += took
            if step.verb in ("ask", "if"):
                following = step.targets[dice.choice(("yes", "no"))]
            elif step.verb == "mix":
                fresh = sorted(set(story.ideas()) - mixed)
                following = dice.choice(fresh) if fresh and len(mixed) < step.number else step.ways[0]
                mixed.add(following)
            elif step.verb == "go":
                following = dice.choice(step.ways)
            elif step.verb == "end":
                following = "end"
            elif "time" in step.targets:
                following = step.targets["time"]
            if following:
                break
        name = following
    return seconds


# ------------------------------------------------------------------ the shelf
def folder():
    return models.config_directory() / "stories"


def _own() -> Path:
    bundled = Path(getattr(sys, "_MEIPASS", "")) / "pishock_bridge" / "session" / "stories"
    return bundled if getattr(sys, "frozen", False) and bundled.exists() else Path(__file__).with_name("stories")


def shelf() -> dict:
    """title -> path of every story: the bridge's own first, then the files in Diara's folder (same title: his)."""
    out = {}
    for place in (_own(), folder()):
        try:
            files = sorted(p for p in place.iterdir() if p.suffix == ".txt")
        except OSError:
            continue
        for path in files:
            try:
                out[parse(path.read_text(encoding="utf-8")).title or path.stem] = path
            except (OSError, ValueError):
                continue
    return out


def load(title: str) -> Story:
    path = shelf().get(title)
    if path is None:
        raise LookupError(f"there is no story called \"{title}\"")
    return parse(path.read_text(encoding="utf-8"))


def keep(text: str) -> Story:
    """Save a story someone pasted into Diara's folder, under its title. Also with mistakes: the check names them."""
    story = parse(text)
    if not story.title or not story.scenes:
        raise ValueError("this doesn't look like a story: it needs a \"title:\" line and at least one [scene]")
    folder().mkdir(parents=True, exist_ok=True)
    (folder() / f"{slug(story.title)}.txt").write_text(text, encoding="utf-8")
    return story
