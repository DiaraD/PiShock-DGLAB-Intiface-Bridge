"""Open WebUI conductor against a small fake Open WebUI (both write modes, the sessions folder)."""
import json
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from pishock_bridge.session.chat import ChatError, OpenWebUIConductor
from pishock_bridge.session.commands import parse_reply
from pishock_bridge.session.config import SessionConfig

REPLY = 'tone:praise | device:none | speak "Good."'


class FakeOpenWebUI:
    """In-memory chats. ``server_mode`` = the server inserts ``user_message`` itself."""
    def __init__(self, server_mode: bool, reply=REPLY, reply_delay=0.05, key="sk-test", folders=True,
                 folder_id_on_create=True):
        self.server_mode, self.reply, self.reply_delay, self.key = server_mode, reply, reply_delay, key
        self.folders_enabled, self.folder_id_on_create = folders, folder_id_on_create
        self.chats: dict[str, dict] = {}
        self.folders: dict[str, dict] = {}
        self.chat_folder: dict[str, str] = {}
        self.completions: list[dict] = []
        self.lock = threading.Lock()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body):
                raw = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _auth(self):
                if self.headers.get("Authorization") != f"Bearer {owner.key}":
                    self._send(401, {"detail": "Not authenticated"})
                    return False
                return True

            def do_GET(self):
                if not self._auth():
                    return
                if self.path == "/api/v1/folders/":
                    if not owner.folders_enabled:
                        return self._send(403, {"detail": "folders are off"})
                    return self._send(200, [{"id": k, **v} for k, v in owner.folders.items()])
                chat_id = self.path.rsplit("/", 1)[-1]
                with owner.lock:
                    chat = owner.chats.get(chat_id)
                    body = None if chat is None else {"id": chat_id, "chat": json.loads(json.dumps(chat)),
                                                      "updated_at": int(time.time())}
                self._send(200, body) if body else self._send(404, {"detail": "not found"})

            def do_POST(self):
                if not self._auth():
                    return
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                if self.path == "/api/v1/folders/":
                    if not owner.folders_enabled:
                        return self._send(403, {"detail": "folders are off"})
                    if any(f["name"] == body["name"] for f in owner.folders.values()):
                        return self._send(400, {"detail": "Folder already exists"})
                    folder_id = str(uuid.uuid4())
                    owner.folders[folder_id] = {"name": body["name"], "parent_id": None}
                    return self._send(200, {"id": folder_id, "name": body["name"]})
                if self.path == "/api/v1/chats/new":
                    if "folder_id" in body and not owner.folder_id_on_create:
                        return self._send(422, {"detail": "extra field"})
                    chat_id = str(uuid.uuid4())
                    with owner.lock:
                        owner.chats[chat_id] = body["chat"]
                        if body.get("folder_id"):
                            owner.chat_folder[chat_id] = body["folder_id"]
                    return self._send(200, {"id": chat_id, "chat": body["chat"], "folder_id": body.get("folder_id")})
                if self.path.endswith("/folder") and self.path.startswith("/api/v1/chats/"):
                    owner.chat_folder[self.path.split("/")[4]] = body["folder_id"]
                    return self._send(200, {"id": self.path.split("/")[4]})
                if self.path.startswith("/api/v1/chats/"):
                    chat_id = self.path.rsplit("/", 1)[-1]
                    with owner.lock:
                        owner.chats[chat_id] = body["chat"]
                    return self._send(200, {"id": chat_id})
                if self.path == "/api/chat/completions":
                    owner.completions.append(body)
                    owner._complete(body)
                    return self._send(200, {"status": True, "run_ids": ["r1"], "chat_id": body.get("chat_id")})
                self._send(404, {"detail": "no route"})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def _complete(self, body):
        chat_id, assistant_id = body["chat_id"], body["id"]
        with self.lock:
            history = self.chats[chat_id]["history"]
            if self.server_mode and body.get("user_message"):
                user = dict(body["user_message"], childrenIds=[assistant_id])
                parent = user.get("parentId")
                if parent in history["messages"]:
                    history["messages"][parent].setdefault("childrenIds", []).append(user["id"])
                history["messages"][user["id"]] = user
                history["messages"][assistant_id] = {"id": assistant_id, "parentId": user["id"], "childrenIds": [],
                                                     "role": "assistant", "content": "", "done": False,
                                                     "timestamp": int(time.time())}
                history["currentId"] = assistant_id
            elif assistant_id not in history["messages"]:
                return                                         # legacy servers need the placeholder
        reply = self.reply(body) if callable(self.reply) else self.reply

        def finish():
            with self.lock:
                message = self.chats[chat_id]["history"]["messages"].get(assistant_id)
                if message is not None and reply is not None:
                    message.update(content=reply, done=True)
        threading.Timer(self.reply_delay, finish).start()

    def ui_types(self, chat_id, text, reply="tone:cold"):
        """The participant types in the web UI; the UI asks the model too."""
        with self.lock:
            history = self.chats[chat_id]["history"]
            leaf = history.get("currentId")
            uid, aid = str(uuid.uuid4()), str(uuid.uuid4())
            history["messages"][uid] = {"id": uid, "parentId": leaf, "childrenIds": [aid], "role": "user",
                                        "content": text, "timestamp": int(time.time())}
            history["messages"][aid] = {"id": aid, "parentId": uid, "childrenIds": [], "role": "assistant",
                                        "content": reply, "done": True, "timestamp": int(time.time())}
            history["currentId"] = aid

    def close(self):
        self.httpd.shutdown()


def conductor(server, **kw):
    cfg = SessionConfig(openwebui_url=server.url, api_key="sk-test", master_model_id="master")
    return OpenWebUIConductor(cfg, reply_poll_s=0.02, **kw)


@pytest.mark.asyncio
@pytest.mark.parametrize("server_mode,expected", [(True, "server"), (False, "tree")])
async def test_create_push_read_and_parse(server_mode, expected):
    server = FakeOpenWebUI(server_mode)
    try:
        c = conductor(server)
        await c.start()
        await c.post("[bridge] Session ready.")
        reply = await c.decide("[bridge] t=00:00:01 state=RUNNING request=DECIDE start phase")
        assert c.mode == expected and reply == REPLY
        cmd = parse_reply(reply)
        assert (cmd.tone, cmd.text) == ("praise", "Good.")
        chat = server.chats[c.chat_id]
        current = chat["history"]["messages"][chat["history"]["currentId"]]
        assert current["content"] == REPLY                  # the reply is on the visible branch
        # second turn parents onto the first reply
        await c.decide("[bridge] second")
        if not server_mode:
            assert [m["role"] for m in server.completions[-1]["messages"]] == ["user", "user", "assistant", "user"]
        assert await c.poll() == []                         # nothing the bridge wrote comes back as new
    finally:
        server.close()


@pytest.mark.asyncio
async def test_poll_sees_what_the_participant_typed_and_the_ui_reply():
    server = FakeOpenWebUI(True)
    try:
        c = conductor(server)
        await c.start()
        await c.decide("[bridge] hello")
        server.ui_types(c.chat_id, "stop", reply="tone:flat")
        assert await c.poll() == [("user", "stop"), ("assistant", "tone:flat")]
        assert await c.poll() == []
    finally:
        server.close()


@pytest.mark.asyncio
async def test_silence_and_errors():
    server = FakeOpenWebUI(True, reply=None)
    try:
        c = conductor(server, reply_wait_s=0.3)
        await c.start()
        assert await c.decide("[bridge] anyone?") is None
        bad = conductor(server)
        bad.key = "wrong"
        with pytest.raises(ChatError, match="401"):
            await bad.start()
    finally:
        server.close()


@pytest.mark.asyncio
async def test_every_session_chat_goes_into_the_sessions_folder():
    server = FakeOpenWebUI(server_mode=True)
    try:
        first, second = conductor(server), conductor(server)
        first.title, second.title = "2026-12-17 19:30", "2026-12-17 21:05"
        await first.start()
        await second.start()
        assert len(server.folders) == 1 and list(server.folders.values())[0]["name"] == "sessions"
        folder_id = next(iter(server.folders))
        assert server.chat_folder == {first.chat_id: folder_id, second.chat_id: folder_id}
        assert server.chats[first.chat_id]["title"] == "2026-12-17 19:30"
        assert first.url() == f"{server.url}/c/{first.chat_id}"
    finally:
        server.close()


@pytest.mark.asyncio
async def test_without_folders_the_chat_still_starts_and_an_older_server_gets_it_moved():
    server = FakeOpenWebUI(server_mode=True, folders=False)
    try:
        c = conductor(server)
        await c.start()
        assert c.chat_id and not server.chat_folder and "outside a folder" in c.notes[0]
    finally:
        server.close()
    server = FakeOpenWebUI(server_mode=True, folder_id_on_create=False)
    try:
        c = conductor(server)
        await c.start()
        assert server.chat_folder.get(c.chat_id) == next(iter(server.folders))
    finally:
        server.close()
