"""The bridge's message to the Master at each turn: where things stand, and everything since the last turn.

    [bridge] t=00:04:12 state=RUNNING phase=P1 game=Metronome levels=estim-a 30, vibe-a 20 cuts=1 mic=confirmed next_checkin=48s request=DECIDE next game_done
    truth: 04:01 check-in | 04:03 check-in answered in 2.1s
    log: 03:58 game Metronome started (Master) | 04:05 result: Metronome PASS (beats 60, on_beat 47, ...) | ...

The results of the Master's previous commands (levels set, pulses given or refused, games started) are
notes in that log, so the Master sees them on its next turn without the bridge ever waiting for it.
"""
from __future__ import annotations

MAX_LOG_ITEMS = 40


def _clock(seconds: float) -> str:
    seconds = max(0, int(seconds))
    return f"{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"


def context_line(core, kind: str, request: str | None) -> str:
    levels = ", ".join(f"{core.cfg.output_name(o)} {lvl}" for o, lvl in core.levels.items()) or "-"
    parts = [f"t={_clock(core.session_time())}", f"state={core.state.value}", f"phase={core.phase}",
             f"game={core.game or '-'}", f"levels={levels}", f"cuts={core.cuts}",
             f"mic={'confirmed' if getattr(core, 'mic_confirmed', False) else 'unconfirmed'}"]
    title = getattr(core, "title", None)
    if title is not None:
        parts.append(f"waiting_for_ready={title['name']}")
    card = getattr(core, "card", None)
    if card is not None and not card.ended:
        if card.ready_until is not None:
            parts.append("card=waiting-for-ready")
        elif card.run is not None:
            parts.append(f"card=checking-{card.run.spec.raw}-{max(0, round(card.run.ends_at - core.now()))}s")
        elif card.game:
            parts.append(f"card=with-{card.game}")
        else:
            parts.append("card=not-measured")
    if core.checkin_due is not None and core.state.value == "RUNNING" and core.checkin_until is None:
        parts.append(f"next_checkin={max(0, round(core.checkin_due - core.now()))}s")
    if core.next_game:
        parts.append(f"next={core.next_game}")
    ledger = getattr(core, "ledger", None)
    if ledger is not None:
        parts.append(f"debt={ledger.debt}/{core.cfg.debt_threshold} points={ledger.points}/{core.cfg.points_threshold}")
    if getattr(core, "round", None):
        parts.append(f"round={core.round}")
    waits = core.pulse_wait() if hasattr(core, "pulse_wait") else {}
    if waits:
        parts.append("pulse_wait=" + ",".join(f"{n}:{s}s" for n, s in waits.items()))
    if core.truth_until is not None:
        parts.append(f"question_open={max(0, round(core.truth_until - core.now()))}s"
                     + ("-yesno" if getattr(core, "truth_yesno", False) else ""))
    parts.append(f"request={request or 'INFO'} {kind}")
    truths = core.log.since(core.marker_t, {"truth"})[-MAX_LOG_ITEMS:]
    notes = core.log.since(core.marker_t, {"note"})
    dropped = max(0, len(notes) - MAX_LOG_ITEMS)
    notes = notes[-MAX_LOG_ITEMS:]
    lines = ["[bridge] " + " ".join(parts)]
    if truths:      # check-ins and questions, and their answers: their own line, never mixed with heard:
        lines.append("truth: " + " | ".join(f"{_clock(e.get('st', 0))[3:]} {e['text']}" for e in truths))
    if notes:
        lines.append("log: " + (f"({dropped} earlier) " if dropped else "")
                     + " | ".join(f"{_clock(e.get('st', 0))[3:]} {e['text']}" for e in notes))
    return "\n".join(lines)
