"""Parse the Master's reply into actions.

Grammar (one or more lines; a leading ">" is optional):

    tone:scold | device:pulse | tts "line"
    tone:praise | device:none | speak "Good."
    next:DoublesOnly | level:hold | hint:number
    tone:flat | device:cut | stop:confirm "Are you with me?"
    level:estim=30,vibe=+10          per output or group (names from the session brief)
    game:Doubles                     start a game from the template now (next: = after this one)
    metronome:90 | metronome:off     countdown:5
    prepare:scold "There's the pull."   make a line ahead of time (no sound)
    voice:warm                       switch the voice
    ask:"Are you okay?"              a truth-channel question (answered aloud or typed)
    prelude:"Truth now."             the phrase that starts every check-in and question (prelude:off clears)
    ask:yesno "Did you hold it?"     a yes/no question, answered on B2 (once yes, twice no)
    card:"Hands flat. Don't move."   the Master's own task, shown and spoken (see cards.py)
    check:still=B2,30                how the bridge measures it (still/hold/count/quiet/words/motion)
    judge:pass "reason" | judge:miss "reason"   score an unmeasured card or the last answer

Segments are separated by "|". A segment is ``key:value``, ``verb "text"``,
or ``key:value "text"``. Unknown keys and values are kept in ``unknown`` and
logged; they never raise. A reply with no grammar at all is treated as plain
speech text, which the bridge shows but does not act on.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

TONES = {"praise", "scold", "tease", "cold", "flat", "command", "playful", "neutral"}
DEVICE = {"pulse", "cut", "none"}
SPEECH_VERBS = {"tts", "speak", "say"}
TEXT_KEYS = {"ask", "prelude", "card", "judge"}   # key:"text" whose text is their own, not a line to speak
ASK_MAX_CHARS = 300
CARD_MAX_CHARS = 300
_QUOTED = re.compile(r'"([^"]*)"|“([^”]*)”')
_KEYVAL = re.compile(r"^([a-z_]+)\s*:\s*([^\s\"“]*)\s*$", re.I)
_LEVEL = re.compile(r"^(hold|up|down|[+-]?\d{1,3})%?$")


@dataclass
class Command:
    tone: str | None = None
    device: str | None = None            # pulse | cut | none
    pulse_intensity: int | None = None   # device:pulse:40
    level: str | None = None             # hold | up | down | +5 | -5 | 40  (all level outputs)
    levels: dict = field(default_factory=dict)   # per output or group: {"estim": "30", "vibe": "+10"}
    game: str | None = None              # start now
    metronome: str | None = None         # bpm as text, or "off"
    countdown: int | None = None
    prepare: list = field(default_factory=list)  # [(tone, text)]
    voice: str | None = None
    ask: str | None = None               # a truth-channel question
    ask_yesno: bool = False              # ask:yesno "..." - answered on B2
    card: str | None = None              # card:"text"
    check: str | None = None             # check:still=B2,30 (validated by the core)
    judge: tuple | None = None           # ("pass" | "miss", reason)
    prelude: str | None = None           # "" = clear it
    next_game: str | None = None
    hint: str | None = None
    phase: str | None = None
    escalate: str | None = None
    stop: str | None = None              # confirm | now
    text: str | None = None
    force_tts: bool = False              # "tts" verb: speak even if long
    unknown: list[str] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not any((self.tone, self.device, self.level, self.levels, self.next_game, self.hint, self.phase,
                        self.escalate, self.stop, self.text, self.game, self.metronome, self.countdown,
                        self.prepare, self.voice, self.ask, self.prelude is not None, self.card, self.check,
                        self.judge))


def _quoted(segment: str) -> tuple[str, str | None]:
    match = _QUOTED.search(segment)
    if not match:
        return segment.strip(), None
    text = match.group(1) if match.group(1) is not None else match.group(2)
    return (segment[:match.start()] + segment[match.end():]).strip(), text.strip()


def parse_line(line: str, cmd: Command) -> bool:
    """Parse one line into ``cmd``. Returns False if the line has no grammar."""
    body = line.strip()
    if body.startswith(">"):
        body = body[1:].strip()
    if not body:
        return False
    segments = [s.strip() for s in body.split("|")]
    grammar = False
    for segment in segments:
        rest, text = _quoted(segment)
        rest = re.sub(r"\s*([=,])\s*", r"\1", rest)        # "level: estim = 30, vibe=+5"
        lowered = rest.lower()
        if lowered in TEXT_KEYS and text is not None:       # ask "question" works as well as ask:"question"
            rest, lowered = lowered + ":", lowered + ":"
        if lowered in SPEECH_VERBS:
            grammar = True
            if text is not None:          # several speak parts in one reply are said one after the other
                cmd.text = f"{cmd.text} {text}" if cmd.text else text
                cmd.force_tts = cmd.force_tts or lowered == "tts"
            continue
        match = _KEYVAL.match(rest) if rest else None
        if not match:
            if rest:
                cmd.unknown.append(segment)
            elif text is not None and grammar:
                cmd.text = text
            continue
        grammar = True
        key, value = match.group(1).lower(), match.group(2).strip()
        low = value.lower()
        if text is not None and key != "prepare" and key not in TEXT_KEYS:
            cmd.text = text
        if key == "tone":
            if low in TONES:
                cmd.tone = low
            else:
                cmd.unknown.append(segment)
        elif key == "device":
            head, _, amount = low.partition(":")
            if head in DEVICE:
                cmd.device = head
                if head == "pulse" and amount.rstrip("%").isdigit():
                    cmd.pulse_intensity = int(amount.rstrip("%"))
            else:
                cmd.unknown.append(segment)
        elif key == "level":
            if "=" in low:
                parts = [p.partition("=") for p in low.split(",") if p]
                good = {n.strip(): v.strip().rstrip("%") for n, _, v in parts
                        if re.fullmatch(r"[a-z][a-z0-9-]*", n.strip()) and _LEVEL.match(v.strip())}
                if good and len(good) == len(parts):
                    cmd.levels.update(good)
                else:
                    cmd.unknown.append(segment)
            elif _LEVEL.match(low):
                cmd.level = low.rstrip("%")
            else:
                cmd.unknown.append(segment)
        elif key == "game":
            cmd.game = value
        elif key == "metronome":
            if low in ("off", "stop") or (low.isdigit() and 20 <= int(low) <= 300):
                cmd.metronome = "off" if low == "stop" else low
            else:
                cmd.unknown.append(segment)
        elif key == "countdown":
            if low.isdigit() and 1 <= int(low) <= 10:
                cmd.countdown = int(low)
            else:
                cmd.unknown.append(segment)
        elif key == "prepare":
            if low in TONES and text:
                cmd.prepare.append((low, text))
            else:
                cmd.unknown.append(segment)
        elif key == "voice":
            cmd.voice = value
        elif key == "ask":
            if text and (not value or low in ("yesno", "yes/no", "yn")):
                cmd.ask = text[:ASK_MAX_CHARS]
                cmd.ask_yesno = bool(value)
            else:
                cmd.unknown.append(segment)
        elif key == "card":
            if text and not value:
                cmd.card = text[:CARD_MAX_CHARS]
            else:
                cmd.unknown.append(segment)
        elif key == "check":
            if value:
                cmd.check = low
            else:
                cmd.unknown.append(segment)
        elif key == "judge":
            if low in ("pass", "miss"):
                cmd.judge = (low, (text or "")[:200])
            else:
                cmd.unknown.append(segment)
        elif key == "prelude":
            if text is not None and not value:
                cmd.prelude = text[:120]
            elif low in ("off", "none") and text is None:
                cmd.prelude = ""
            else:
                cmd.unknown.append(segment)
        elif key == "next":
            cmd.next_game = value
        elif key == "hint":
            cmd.hint = low
        elif key == "phase":
            cmd.phase = value
        elif key == "escalate":
            cmd.escalate = low
        elif key == "stop":
            if low in ("confirm", "now"):
                cmd.stop = low
            else:
                cmd.unknown.append(segment)
        else:
            cmd.unknown.append(segment)
    return grammar


def parse_reply(reply: str | None) -> Command:
    cmd = Command()
    if not reply:
        return cmd
    plain = []
    for line in reply.splitlines():
        if not parse_line(line, cmd) and line.strip():
            plain.append(line.strip())
    if cmd.empty and plain:
        # No grammar at all: keep the text for the screen; it carries no actions.
        cmd.text = " ".join(plain)
        cmd.unknown.append("no grammar")
    return cmd
