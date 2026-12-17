"""One call to the user's language model through Open WebUI, with hard limits.

Every call has
* a token limit (``max_tokens``; Open WebUI passes it to Ollama as
  ``num_predict``), so the model itself stops;
* a time limit for the whole answer, and an optional ``cancel`` event (a Stop
  button);
* a stop that really stops: the answer is streamed, and when a limit is hit
  the bridge hangs up. Open WebUI then ends the generation on its side. A
  request that is not streamed would keep the model busy until it finished,
  even after the bridge stopped waiting.

Only the standard library is used (``http.client``), so the connection can be
cut from a watchdog thread at any moment.
"""
from __future__ import annotations

import http.client
import json
import re
import socket
import threading
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

THINK = re.compile(r"<(think|thinking|reasoning)>.*?</\1>\s*", re.S | re.I)


class ModelCallError(RuntimeError):
    pass


class ModelStopped(ModelCallError):
    """The bridge ended the answer: ``reason`` is "time", "cancelled" or "silent"."""

    def __init__(self, reason: str, message: str, seconds: float, tokens: int):
        super().__init__(message)
        self.reason, self.seconds, self.tokens = reason, seconds, tokens


@dataclass
class Completion:
    text: str                  # the answer, without any thinking
    finish_reason: str | None  # "stop", "length" (hit max_tokens), ...
    tokens: int                # pieces received (about one token each; thinking included)
    seconds: float
    thinking: bool             # the model sent reasoning first


def strip_thinking(text: str) -> str:
    """Drop <think>…</think> blocks some setups put into the answer itself."""
    text = THINK.sub("", text or "")
    if "</think>" in text:                      # an opening tag lost at the very start
        text = text.split("</think>", 1)[1]
    return text.strip()


def stream_chat(url: str, key: str, model: str, messages: list[dict], *, max_tokens: int, time_limit_s: float,
                cancel: threading.Event | None = None, on_progress=None, silent_s: float = 120.0,
                extra: dict | None = None) -> Completion:
    """POST /api/chat/completions with ``stream: true``; returns the whole answer or raises.

    ``on_progress(seconds, tokens, thinking)`` is called about once a second while pieces arrive.
    """
    parts = urlsplit(url.rstrip("/"))
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ModelCallError(f"Not a web address: {url!r}")
    body = {"model": model, "messages": messages, "stream": True, "max_tokens": int(max_tokens), **(extra or {})}
    raw = json.dumps(body).encode("utf-8")
    started = time.monotonic()
    deadline = started + float(time_limit_s)
    silent_s = max(5.0, min(float(silent_s), float(time_limit_s)))
    kind = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    conn = kind(parts.hostname, parts.port, timeout=silent_s)
    finished = threading.Event()
    why = {"reason": None}
    state = {"tokens": 0, "thinking": False}

    def hang_up(reason: str) -> None:
        # Only shut the socket down: that wakes a blocked read at once and the server sees the hang-up.
        # Closing is left to the reading thread (closing from here races with its read).
        why["reason"] = reason
        try:
            if conn.sock is not None:
                conn.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def watchdog() -> None:
        while not finished.wait(0.2):
            if cancel is not None and cancel.is_set():
                return hang_up("cancelled")
            if time.monotonic() >= deadline:
                return hang_up("time")
    threading.Thread(target=watchdog, daemon=True, name="ModelCallWatchdog").start()

    def stopped(exc: BaseException | None = None) -> ModelStopped:
        seconds = time.monotonic() - started
        reason = why["reason"] or "silent"
        text = {"time": f"stopped after {seconds:.0f} s (time limit {time_limit_s:g} s)",
                "cancelled": f"stopped by you after {seconds:.0f} s",
                "silent": f"the server sent nothing for {silent_s:g} s"}[reason]
        if exc is not None and reason == "silent" and not isinstance(exc, (socket.timeout, TimeoutError)):
            text = f"the connection broke ({type(exc).__name__}: {exc})"
        return ModelStopped(reason, text, seconds, state["tokens"])

    try:
        try:
            conn.request("POST", (parts.path or "") + "/api/chat/completions", body=raw, headers={
                "Authorization": f"Bearer {key}", "Content-Type": "application/json",
                "Accept": "text/event-stream"})
            response = conn.getresponse()
        except (OSError, AttributeError, http.client.HTTPException) as exc:
            if why["reason"]:
                raise stopped(exc) from None
            raise ModelCallError(f"Could not reach Open WebUI at {url}: {exc}") from None
        if response.status >= 400:
            detail = response.read(300).decode("utf-8", "replace")
            raise ModelCallError(f"Open WebUI answered HTTP {response.status}: {detail}")
        content_type = response.getheader("Content-Type", "")
        pieces: list[str] = []
        finish = None
        last_report = started
        try:
            if "text/event-stream" not in content_type:
                # a server that ignored "stream": one JSON answer
                data = json.loads(response.read() or b"{}")
                choice = (data.get("choices") or [{}])[0]
                pieces.append(((choice.get("message") or {}).get("content")) or "")
                finish = choice.get("finish_reason")
                state["tokens"] = int((data.get("usage") or {}).get("completion_tokens") or 0)
            else:
                while True:
                    line = response.readline()
                    if not line:
                        break
                    line = line.strip()
                    if not line.startswith(b"data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == b"[DONE]":
                        break
                    try:
                        data = json.loads(payload)
                    except ValueError:
                        continue
                    if not isinstance(data, dict):
                        continue
                    if data.get("error"):
                        error = data["error"]
                        raise ModelCallError(f"The model reported an error: "
                                             f"{error.get('message') if isinstance(error, dict) else error}")
                    for choice in data.get("choices") or []:
                        delta = choice.get("delta") or {}
                        if delta.get("content"):
                            pieces.append(delta["content"])
                            state["tokens"] += 1
                        if delta.get("reasoning_content") or delta.get("reasoning"):
                            state["thinking"] = True
                            state["tokens"] += 1
                        if choice.get("finish_reason"):
                            finish = choice["finish_reason"]
                    now = time.monotonic()
                    if on_progress is not None and now - last_report >= 1.0:
                        last_report = now
                        try:
                            on_progress(now - started, state["tokens"], state["thinking"])
                        except Exception:
                            pass
        except ModelCallError:
            raise
        except (OSError, ValueError, AttributeError, http.client.HTTPException) as exc:
            raise stopped(exc) from None
        if why["reason"]:
            raise stopped()
        text = "".join(pieces)
        thinking = state["thinking"] or bool(THINK.search(text)) or "</think>" in text
        return Completion(strip_thinking(text), finish, state["tokens"], time.monotonic() - started, thinking)
    finally:
        finished.set()
        try:
            conn.close()
        except Exception:
            pass
