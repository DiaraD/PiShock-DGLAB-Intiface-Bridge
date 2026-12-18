"""Open WebUI conductor: the session chat is the participant's screen.

The bridge creates one chat per session, bound to the Master model, in a
"sessions" folder and named with the start date ("2026-12-17 19:30"). It
writes its turns into that chat, triggers the Master's reply and reads it
back from the saved chat. It also notices what the participant types into the
chat in the web UI, and the replies the web UI itself triggers for those.

Two ways of writing into a chat exist, depending on the Open WebUI version
(docs.openwebui.com, "Chats" and "Backend-Controlled API Flow"):

* ``server``: /api/chat/completions with ``chat_id``, ``parent_id``,
  ``user_message``, ``id`` and ``session_id``; the server inserts the user
  message and the reply placeholder itself.
* ``tree``: the bridge inserts the user message and the placeholder into the
  chat's message tree (POST /api/v1/chats/{id}), then calls
  /api/chat/completions with ``chat_id``, ``id`` and the full ``messages``.

``mode="auto"`` tries ``server`` once, checks that the message landed, and
otherwise uses ``tree`` for the rest of the session. *Test* on the Settings
page reports which one your server needs.

Limits (so the Master never hogs the graphics card): every request carries
``max_tokens`` (Open WebUI passes it to Ollama as ``num_predict``), and when
the bridge stops waiting for a reply (``reply_wait_s``, a cancelled decision,
the end of the session) it stops the generation on the server:
``POST /api/v1/chats/{id}/runs/cancel`` (current Open WebUI), else
``POST /api/tasks/stop/{task_id}`` for the task ids older versions return or
list under ``GET /api/tasks/chat/{id}``. That stops every reply still running
in the session chat, which is what is wanted: a late one is no use any more.
"""
from __future__ import annotations

import asyncio
import re
import json
import time
import urllib.error
import urllib.request
import uuid

from .config import SessionConfig


class ChatError(RuntimeError):
    pass


REASONING = re.compile(r"<details\b[^>]*type=[\"']reasoning[\"'][^>]*>.*?</details>\s*", re.S | re.I)


def strip_reasoning(text: str) -> str:
    """Open WebUI keeps a model's thinking inside the reply as <details type="reasoning">; it is not an answer."""
    from ..model_call import strip_thinking
    return strip_thinking(REASONING.sub("", text or "")).strip()


class OpenWebUIConductor:
    def __init__(self, cfg: SessionConfig, mode: str = "auto", reply_poll_s: float = 0.25,
                 reply_wait_s: float = 60.0):
        if mode not in ("auto", "server", "tree"):
            raise ValueError("mode must be auto, server or tree")
        self.base = cfg.openwebui_url.rstrip("/")
        self.key = cfg.api_key
        self.model = cfg.master_model_id
        self.title = cfg.chat_title
        self.folder = cfg.folder
        self.folder_id: str | None = None
        self.notes: list[str] = []          # what went wrong but didn't stop the session (e.g. no folder)
        self.mode = mode
        self.reply_poll_s = reply_poll_s
        self.reply_wait_s = reply_wait_s
        self.chat_id: str | None = None
        self.session_id = str(uuid.uuid4())
        self.seen: set[str] = set()       # message ids already handled
        self.own: set[str] = set()        # ids the bridge wrote or whose reply it asked for
        self._lock = asyncio.Lock()       # one writer at a time (tree mode rewrites the chat)
        self.last_latency: float | None = None
        self.max_tokens = int(getattr(cfg, "master_max_tokens", 1500) or 1500)
        # The Master answers within seconds or not at all: a thinking model spends its time and tokens thinking
        # (seen: "Thought..." and no answer, the PC stalled). Ask the server to answer straight away.
        self.no_thinking = {} if getattr(cfg, "master_thinking", False) else {
            "chat_template_kwargs": {"enable_thinking": False},   # llama.cpp / vLLM (Qwen, DeepSeek templates)
            "think": False}                                       # Ollama
        self.task_ids: list[str] = []     # older Open WebUI: ids of running replies, to stop them
        self.stopped: list[str] = []      # what was stopped, and how (for the session log / tests)

    # ------------------------------------------------------------ HTTP
    def _request(self, method: str, path: str, body: dict | None = None, timeout: float = 30):
        data = None if body is None else json.dumps(body).encode("utf-8")
        request = urllib.request.Request(self.base + path, data=data, method=method, headers={
            "Authorization": f"Bearer {self.key}", "Content-Type": "application/json",
            "Accept": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read()[:300].decode("utf-8", "replace")
            raise ChatError(f"{method} {path}: HTTP {exc.code} {detail}") from None
        except urllib.error.URLError as exc:
            raise ChatError(f"{method} {path}: {exc.reason}") from None
        except (TimeoutError, OSError) as exc:
            raise ChatError(f"{method} {path}: {type(exc).__name__}: {exc}") from None
        return json.loads(raw) if raw.strip() else None

    async def _call(self, method: str, path: str, body: dict | None = None, timeout: float = 30):
        return await asyncio.to_thread(self._request, method, path, body, timeout)

    def _remember_task(self, answer) -> None:
        if isinstance(answer, dict) and isinstance(answer.get("task_id"), str):
            self.task_ids.append(answer["task_id"])

    async def stop_generation(self, reason: str) -> str | None:
        """Stop every reply still being generated in the session chat. Returns how, or None."""
        if not self.chat_id:
            return None
        how = None
        try:
            await self._call("POST", f"/api/v1/chats/{self.chat_id}/runs/cancel", {}, timeout=5)
            how = "runs/cancel"
        except ChatError:
            ids = list(dict.fromkeys(self.task_ids))
            if not ids:
                try:
                    listed = await self._call("GET", f"/api/tasks/chat/{self.chat_id}", timeout=5)
                    ids = [t for t in (listed or {}).get("task_ids", []) if isinstance(t, str)]
                except ChatError:
                    ids = []
            for task_id in ids:
                try:
                    await self._call("POST", f"/api/tasks/stop/{task_id}", timeout=5)
                    how = "tasks/stop"
                except ChatError:
                    pass
        self.task_ids.clear()
        self.stopped.append(f"{reason}: {how or 'no stop endpoint answered'}")
        return how

    async def _chat(self) -> dict:
        record = await self._call("GET", f"/api/v1/chats/{self.chat_id}")
        if not isinstance(record, dict) or "chat" not in record:
            raise ChatError("unexpected chat record")
        chat = record["chat"]
        chat.setdefault("history", {"messages": {}, "currentId": None})
        chat["history"].setdefault("messages", {})
        return chat

    # ------------------------------------------------------------ tree helpers
    @staticmethod
    def _path(chat: dict, leaf: str | None) -> list[dict]:
        messages, out = chat["history"]["messages"], []
        while leaf and leaf in messages:
            out.append(messages[leaf])
            leaf = messages[leaf].get("parentId")
        return list(reversed(out))

    def _add(self, chat: dict, message: dict) -> None:
        history = chat["history"]
        parent = message.get("parentId")
        if parent and parent in history["messages"]:
            children = history["messages"][parent].setdefault("childrenIds", [])
            if message["id"] not in children:
                children.append(message["id"])
        message.setdefault("childrenIds", [])
        history["messages"][message["id"]] = message
        chat.setdefault("messages", []).append(message)

    def _user_message(self, text: str, parent: str | None, child: str | None = None) -> dict:
        return {"id": str(uuid.uuid4()), "parentId": parent, "childrenIds": [child] if child else [],
                "role": "user", "content": text, "timestamp": int(time.time()), "models": [self.model]}

    def _placeholder(self, assistant_id: str, parent: str) -> dict:
        return {"id": assistant_id, "parentId": parent, "childrenIds": [], "role": "assistant",
                "content": "", "done": False, "model": self.model, "modelName": self.model,
                "modelIdx": 0, "timestamp": int(time.time())}

    async def _save(self, chat: dict) -> None:
        await self._call("POST", f"/api/v1/chats/{self.chat_id}", {"chat": chat})

    # ------------------------------------------------------------ conductor API
    async def _folder(self) -> str | None:
        """The id of the sessions folder, made if missing. None (and a note) if folders aren't available."""
        if not self.folder:
            return None
        try:
            folders = await self._call("GET", "/api/v1/folders/") or []
            for folder in folders:
                if folder.get("name") == self.folder and not folder.get("parent_id"):
                    return folder.get("id")
            created = await self._call("POST", "/api/v1/folders/", {"name": self.folder})
            return (created or {}).get("id")
        except ChatError as exc:
            self.notes.append(f"chat kept outside a folder ({exc})")
            return None

    async def start(self) -> None:
        now = int(time.time())
        self.folder_id = await self._folder()
        body = {"chat": {"title": self.title, "models": [self.model], "messages": [],
                         "history": {"messages": {}, "currentId": None}, "timestamp": now * 1000}}
        if self.folder_id:
            body["folder_id"] = self.folder_id
        try:
            record = await self._call("POST", "/api/v1/chats/new", body)
        except ChatError:
            if not self.folder_id:
                raise
            body.pop("folder_id")                     # an older server without folder_id: move it after
            record = await self._call("POST", "/api/v1/chats/new", body)
            await self._move_to_folder((record or {}).get("id"))
        self.chat_id = (record or {}).get("id")
        if not self.chat_id:
            raise ChatError("Open WebUI did not return a chat id")
        if self.folder_id and (record or {}).get("folder_id") not in (None, self.folder_id):
            await self._move_to_folder(self.chat_id)

    async def _move_to_folder(self, chat_id: str | None) -> None:
        if not chat_id or not self.folder_id:
            return
        try:
            await self._call("POST", f"/api/v1/chats/{chat_id}/folder", {"folder_id": self.folder_id})
        except ChatError as exc:
            self.notes.append(f"chat not moved into the folder ({exc})")

    def url(self) -> str | None:
        return f"{self.base}/c/{self.chat_id}" if self.chat_id else None

    async def post(self, text: str) -> None:
        """A bridge line in the chat, without asking the Master to reply."""
        async with self._lock:
            chat = await self._chat()
            message = self._user_message(text, chat["history"].get("currentId"))
            self.own.add(message["id"])
            self.seen.add(message["id"])
            self._add(chat, message)
            chat["history"]["currentId"] = message["id"]
            await self._save(chat)
            self.own.add(message["id"])
            self.seen.add(message["id"])

    async def decide(self, line: str) -> str | None:
        """Write the context line, trigger the Master, return its finished reply. If no reply is
        finished within ``reply_wait_s`` (or the wait is cancelled or fails), the generation is
        stopped on the server, so it doesn't keep the graphics card busy."""
        started = time.perf_counter()
        finished = False
        try:
            async with self._lock:
                assistant_id = await self._push(line)
            deadline = time.perf_counter() + self.reply_wait_s
            while time.perf_counter() < deadline:
                await asyncio.sleep(self.reply_poll_s)
                message = (await self._chat())["history"]["messages"].get(assistant_id)
                if message and message.get("done") and (message.get("content") or message.get("error")):
                    finished = True
                    self.seen.add(assistant_id)
                    self.last_latency = time.perf_counter() - started
                    return strip_reasoning(message.get("content") or "") or None
            return None
        finally:
            if not finished and self.chat_id:
                why = f"no reply within {self.reply_wait_s:g} s"
                try:
                    await asyncio.shield(self.stop_generation(why))
                except (asyncio.CancelledError, Exception):
                    pass

    async def _push(self, line: str) -> str:
        chat = await self._chat()
        leaf = chat["history"].get("currentId")
        assistant_id = str(uuid.uuid4())
        if self.mode in ("auto", "server"):
            user = self._user_message(line, leaf, assistant_id)
            # Mark both messages as ours BEFORE the server stores them: poll() may read the chat while this
            # request is under way, and must never take the bridge's own line for the participant's.
            self.own.update((user["id"], assistant_id))
            self.seen.add(user["id"])
            body = {"model": self.model, "chat_id": self.chat_id, "parent_id": leaf, "id": assistant_id,
                    "user_message": {k: user[k] for k in ("id", "role", "content", "parentId", "timestamp")},
                    "messages": [{"role": "user", "content": line}], "session_id": self.session_id,
                    "stream": False, "max_tokens": self.max_tokens, **self.no_thinking}
            self._remember_task(await self._call("POST", "/api/chat/completions", body))
            if user["id"] in (await self._chat())["history"]["messages"]:
                self.mode = "server"
                self.own.update((user["id"], assistant_id))
                self.seen.add(user["id"])
                return assistant_id
            if self.mode == "server":
                raise ChatError("the server did not store the message (try mode 'tree')")
            self.mode = "tree"
            chat = await self._chat()
            leaf = chat["history"].get("currentId")
        user = self._user_message(line, leaf, assistant_id)
        self.own.update((user["id"], assistant_id))
        self.seen.add(user["id"])
        self._add(chat, user)
        self._add(chat, self._placeholder(assistant_id, user["id"]))
        chat["history"]["currentId"] = assistant_id
        await self._save(chat)
        self.own.update((user["id"], assistant_id))
        self.seen.add(user["id"])
        history = [{"role": m["role"], "content": m.get("content", "")}
                   for m in self._path(chat, user["id"]) if m.get("content")]
        body = {"model": self.model, "chat_id": self.chat_id, "id": assistant_id, "messages": history,
                "session_id": self.session_id, "stream": False, "max_tokens": self.max_tokens, **self.no_thinking,
                "background_tasks": {"title_generation": False, "tags_generation": False,
                                     "follow_up_generation": False}}
        self._remember_task(await self._call("POST", "/api/chat/completions", body))
        return assistant_id

    async def poll(self) -> list[tuple[str, str]]:
        """New messages from the web UI: what the participant typed, and finished
        replies the web UI triggered for them."""
        if not self.chat_id:
            return []
        async with self._lock:              # never while the bridge is writing its own message
            messages = (await self._chat())["history"]["messages"].values()
        out = []
        for message in sorted(messages, key=lambda m: m.get("timestamp", 0)):
            mid = message.get("id")
            if not mid or mid in self.seen or mid in self.own:
                continue
            if message.get("role") == "user":
                self.seen.add(mid)
                if str(message.get("content", "")).lstrip().startswith("[bridge]"):
                    continue                # the bridge's own line under an id the server chose: not typed
                out.append(("user", message.get("content", "")))
            elif message.get("role") == "assistant" and message.get("done"):
                self.seen.add(mid)
                if strip_reasoning(message.get("content") or ""):
                    out.append(("assistant", strip_reasoning(message["content"])))
        return out

    async def close(self) -> None:
        """The session is over: nothing of it may keep generating."""
        await self.stop_generation("session ended")
