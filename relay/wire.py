"""The relay's context line to the Master: one compact line per decision.

    [relay] t=00:04:12 state=RUNNING phase=P2 cycle=2 game=DoublesOnly level=38% cut=2 request=DECIDE next_game
    log: 03:58 B2 press 0.21s (game) | 04:05 check-in answered in 3.2s
"""
from __future__ import annotations

MAX_LOG_ITEMS = 10


def _clock(seconds: float) -> str:
    seconds = max(0, int(seconds))
    return f"{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"


def context_line(core, kind: str, request: str | None) -> str:
    level = max(core.levels.values(), default=0)
    parts = [f"t={_clock(core.session_time())}", f"state={core.state.value}", f"phase={core.phase}",
             f"cycle={core.cycle}", f"game={core.game or '-'}", f"level={level}%", f"cut={core.cuts}",
             f"request={request or 'INFO'} {kind}"]
    notes = [e for e in core.log.since(core.marker_t, {"note"})][-MAX_LOG_ITEMS:]
    lines = ["[relay] " + " ".join(parts)]
    if notes:
        lines.append("log: " + " | ".join(f"{_clock(e.get('st', 0))[3:]} {e['text']}" for e in notes))
    return "\n".join(lines)
