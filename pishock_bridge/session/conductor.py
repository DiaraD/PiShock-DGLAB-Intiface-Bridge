"""The Master's side: something that answers a context line with a reply.

``FakeConductor`` answers from a script (canned replies, a delay, or silence)
so every rule and default can be tested without a model. The Open WebUI
conductor is in chat.py.
"""
from __future__ import annotations

import asyncio
from typing import Callable, Protocol


class Conductor(Protocol):
    async def start(self) -> None: ...
    async def decide(self, line: str) -> str | None: ...
    async def poll(self) -> list[tuple[str, str]]: ...     # [("user"|"assistant", text)] new since last poll
    async def post(self, text: str) -> None: ...            # a bridge line in the chat, no model reply
    async def close(self) -> None: ...


class FakeConductor:
    """Canned replies. ``replies`` maps a decision kind (or "*") to a reply,
    or is a callable(line) -> reply. ``delay`` simulates model latency;
    ``None`` as a reply simulates silence."""
    def __init__(self, replies: dict[str, str | None] | Callable[[str], str | None] | None = None,
                 delay: float = 0.0):
        self.replies = replies or {}
        self.delay = delay
        self.lines: list[str] = []
        self.typed: list[str] = []          # what the participant "types" into the chat
        self.posts: list[str] = []

    async def start(self) -> None:
        return None

    def url(self) -> str | None:
        return None

    async def decide(self, line: str) -> str | None:
        self.lines.append(line)
        if self.delay:
            await asyncio.sleep(self.delay)
        if callable(self.replies):
            return self.replies(line)
        first = line.splitlines()[0] if line else ""
        kind = first.split("request=", 1)[1].split()[-1] if "request=" in first else "*"
        return self.replies.get(kind, self.replies.get("*"))

    async def poll(self) -> list[tuple[str, str]]:
        typed, self.typed = self.typed, []
        return [("user", t) for t in typed]

    async def post(self, text: str) -> None:
        self.posts.append(text)

    async def close(self) -> None:
        return None


# ------------------------------------------------------------------ dry run: a scripted Master
DRY_RUN_SCRIPT = {
    "brief": ['prelude:"Truth now."\nprepare:command "Begin."\nprepare:praise "Good. That\'s the one."\nprepare:scold "That\'s a miss."\n'
              'prepare:tease "Almost."'],
    # The Master hosts every game: each reply that ends something starts the next one. The newest parts come
    # first, so a dry run reaches them within a few minutes: a yes/no question at the opening, a "still" card
    # after the first game, a "hold" card after the third, a question after the fifth, then a game of the
    # Master's own (kept if Diara says yes). A pass earns points, a miss earns debt and a zap.
    "phase": ['tone:command | level:estim=10 | speak "Welcome. First a question." | ask:yesno "Are you ready to begin?"',
              'tone:command | speak "Every game shows its rules first."'],
    "game_done_special": {
        0: 'tone:command | card:"Hands flat on your thighs. Stay still." | check:still=B2,20',
        2: 'tone:command | card:"Hold the button down for me." | check:hold=B2,10',
        4: 'tone:neutral | ask:yesno "Are you having fun?"',
        5: 'tone:command | pattern:estim=Tide | speak "One of mine." | game:new name="Hold Ten" '
           'rules="Hold B2 down for 10 seconds without letting go." measure=hold target=10 seconds=30 save=ask'},
    "game_done_pass": ['tone:praise | points:+2 "clean pass" | level:vibe=+5 | speak "Good. That\'s the one." | game:Zero',
                       'tone:tease | points:+1 "pass" | speak "Clean. Let\'s see you do it again." | game:KeepAlive'],
    "game_done_miss": ['tone:scold | debt:+1 "missed it" | device:pulse:30:1 | level:estim=+5 | '
                       'speak "That\'s a miss. Feel it." | game:Metronome',
                       'tone:scold | debt:+1 "missed again" | device:pulse | speak "Missed. That costs you." | game:Count'],
    "game_done": ['tone:neutral | speak "Next one." | game:Count'],
    "card_done_pass": ['tone:praise | points:+1 "held the card" | speak "Good. You held the card." | game:Count'],
    "card_done_miss": ['tone:scold | debt:+1 "broke the card" | device:pulse | speak "You broke the card. That costs." '
                       '| game:Count'],
    "card_done": ['tone:neutral | level:hold | speak "That card is over." | game:Count'],
    "truth": ['judge:pass "You said so." | tone:praise | speak "Thank you for telling me." | game:Count',
              'tone:praise | speak "Good." | game:Metronome'],
    "truth_no": ['tone:neutral | stop:confirm | speak "Okay. Everything stops. Tell me what you need."'],
    "checkin_answered": ['tone:neutral | speak "Thank you. Carry on."'],
    "stop": ['tone:neutral | speak "I am here. Take your time."'],
    "resume": ['tone:command | level:hold | speak "From zero. Slowly."'],
    "update": ["", 'tone:tease | speak "I am watching."', ""],
}


class ScriptedConductor:
    """A canned Master for dry runs: no Open WebUI, replies from a script after a pretend thinking time.

    It answers every decision by its kind, cycling through the script's lines, and exercises the grammar
    (named levels, pulse, countdown, metronome, every tone, tts and speak, prepare). With ``late_every`` = n,
    every n-th answer arrives after the decision timeout, to show the "too late" path. Its screen is the
    Session page: what the bridge posts and what is typed there."""

    def __init__(self, script: dict | None = None, latency_s: float = 3.0, late_every: int = 0,
                 late_s: float = 12.0):
        self.script = {k: (dict(v) if isinstance(v, dict) else list(v)) for k, v in (script or DRY_RUN_SCRIPT).items()}
        self.latency_s = latency_s
        self.late_every = late_every
        self.late_s = late_s
        self.counts: dict[str, int] = {}
        self.answers = 0
        self.posts: list[str] = []
        self.asked: list[str] = []
        self.typed: list[str] = []
        self.last_latency = None
        self.notes: list[str] = []

    @staticmethod
    def kind_of(line: str) -> str:
        if "SESSION BRIEF" in line:
            return "brief"
        first = line.splitlines()[0] if line else ""
        if "request=" not in first:
            return "update"
        return first.split()[-1]          # the context line ends with "request=<what> <kind>"

    async def start(self) -> None:
        return None

    def url(self) -> str | None:
        return None

    async def decide(self, line: str) -> str | None:
        self.asked.append(line)
        kind = self.kind_of(line)
        # React to what happened, like a Master would: praise a pass, scold a miss, take a "no" seriously.
        if kind in ("game_done", "card_done") and kind in self.script:
            n = self.counts.get(kind, 0)
            special = self.script.get(kind + "_special", {}).get(n)
            missed = " MISS" in line or ": miss - " in line
            passed = " PASS" in line or ": pass - " in line
            if special is None and (missed or passed):
                replies = self.script.get(kind + ("_miss" if missed else "_pass")) or self.script[kind]
                reply = replies[n % len(replies)]
                self.counts[kind] = n + 1
                return await self._answer(reply)
            if special is not None:
                self.counts[kind] = n + 1
                return await self._answer(special)
        if kind == "truth" and (": no to " in line or "answer unclear" in line):
            return await self._answer(self.script.get("truth_no", [""])[0])
        replies = self.script.get(kind) or [""]
        reply = replies[self.counts.get(kind, 0) % len(replies)]
        self.counts[kind] = self.counts.get(kind, 0) + 1
        return await self._answer(reply)

    async def _answer(self, reply: str) -> str | None:
        self.answers += 1
        delay = self.late_s if self.late_every and self.answers % self.late_every == 0 else self.latency_s
        await asyncio.sleep(delay)
        self.last_latency = delay
        return reply or None

    async def post(self, text: str) -> None:
        self.posts.append(text)

    async def poll(self) -> list[tuple[str, str]]:
        items = [("user", t) for t in self.typed]
        self.typed.clear()
        return items

    async def close(self) -> None:
        return None
