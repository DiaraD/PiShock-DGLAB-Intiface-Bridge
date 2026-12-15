"""Parse the Master's reply into actions.

Grammar (one or more lines; a leading ">" is optional):

    tone:scold | device:pulse | tts "line"
    tone:praise | device:none | speak "Good."
    next:DoublesOnly | level:hold | hint:number
    tone:flat | device:cut | stop:confirm "Are you with me?"

Segments are separated by "|". A segment is ``key:value``, ``verb "text"``,
or ``key:value "text"``. Unknown keys and values are kept in ``unknown`` and
logged; they never raise. A reply with no grammar at all is treated as plain
speech text, which the relay shows but does not act on.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

TONES = {"praise", "scold", "tease", "cold", "flat", "command", "playful"}
DEVICE = {"pulse", "cut", "none"}
SPEECH_VERBS = {"tts", "speak", "say"}
_QUOTED = re.compile(r'"([^"]*)"|“([^”]*)”')
_KEYVAL = re.compile(r"^([a-z_]+)\s*:\s*([^\s\"“]*)\s*$", re.I)


@dataclass
class Command:
    tone: str | None = None
    device: str | None = None            # pulse | cut | none
    pulse_intensity: int | None = None   # device:pulse:40
    level: str | None = None             # hold | up | down | +5 | -5 | 40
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
        return not any((self.tone, self.device, self.level, self.next_game, self.hint, self.phase,
                        self.escalate, self.stop, self.text))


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
        lowered = rest.lower()
        if lowered in SPEECH_VERBS:
            grammar = True
            if text is not None:
                cmd.text = text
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
        if text is not None:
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
            if low in ("hold", "up", "down") or re.fullmatch(r"[+-]?\d{1,3}%?", low):
                cmd.level = low.rstrip("%")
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
