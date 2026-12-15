"""Open WebUI conductor against a small fake Open WebUI (both write modes)."""
import asyncio
import json
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from relay.chat import ChatError, OpenWebUIConductor
from relay.commands import parse_reply
from relay.config import RelayConfig

REPLY = 'tone:praise | device:none | speak "Good."'


class FakeOpenWebUI:
    """In-memory chats. ``server_mode`` = the server inserts ``user_message`` itself."""
    def __init__(self, server_mode: bool, reply=REPLY, reply_delay=0.05, key="sk-test"):
        self.server_mode, self.reply, self.reply_delay, self.key = server_mode, reply, reply_delay, key
        self.chats: dict[str, dict] = {}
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
                if self.path == "/api/v1/chats/new":
                    chat_id = str(uuid.uuid4())
                    with owner.lock:
                        owner.chats[chat_id] = body["chat"]
                    return self._send(200, {"id": chat_id, "chat": body["chat"]})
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
    cfg = RelayConfig(openwebui_url=server.url, api_key="sk-test", master_model_id="master")
    return OpenWebUIConductor(cfg, reply_poll_s=0.02, **kw)


@pytest.mark.asyncio
@pytest.mark.parametrize("server_mode,expected", [(True, "server"), (False, "tree")])
async def test_create_push_read_and_parse(server_mode, expected):
    server = FakeOpenWebUI(server_mode)
    try:
        c = conductor(server)
        await c.start()
        await c.post("[relay] Session ready.")
        reply = await c.decide("[relay] t=00:00:01 state=RUNNING request=DECIDE start phase")
        assert c.mode == expected and reply == REPLY
        cmd = parse_reply(reply)
        assert (cmd.tone, cmd.text) == ("praise", "Good.")
        chat = server.chats[c.chat_id]
        current = chat["history"]["messages"][chat["history"]["currentId"]]
        assert current["content"] == REPLY                  # the reply is on the visible branch
        # second turn parents onto the first reply
        await c.decide("[relay] second")
        if not server_mode:
            assert [m["role"] for m in server.completions[-1]["messages"]] == ["user", "user", "assistant", "user"]
        assert await c.poll() == []                         # nothing the relay wrote comes back as new
    finally:
        server.close()


@pytest.mark.asyncio
async def test_poll_sees_what_the_participant_typed_and_the_ui_reply():
    server = FakeOpenWebUI(True)
    try:
        c = conductor(server)
        await c.start()
        await c.decide("[relay] hello")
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
        assert await c.decide("[relay] anyone?") is None
        bad = conductor(server)
        bad.key = "wrong"
        with pytest.raises(ChatError, match="401"):
            await bad.start()
    finally:
        server.close()


@pytest.mark.asyncio
async def test_relay_runs_against_the_chat(tmp_path):
    from relay.bridge import MockBridge
    from relay.core import State
    from relay.runtime import Relay
    from relay.sessionlog import SessionLog
    server = FakeOpenWebUI(True, reply='tone:tease | level:20 | speak "Closer."')
    try:
        cfg = RelayConfig(openwebui_url=server.url, api_key="sk-test", master_model_id="master",
                          buttons={"B1": "pawprint:1", "B2": "pawprint:2"}, level_outputs=["dglab:x:A"],
                          ceilings={"dglab:x:A": 30}, require_frames=False, chat_poll_s=0.05).validate()
        bridge = MockBridge()
        relay = Relay(cfg, bridge, OpenWebUIConductor(cfg, reply_poll_s=0.02), log=SessionLog(tmp_path / "s.jsonl"))
        run = asyncio.create_task(relay.run(duration=3))
        for _ in range(100):
            if relay.conductor.chat_id:
                break
            await asyncio.sleep(0.02)
        server.ui_types(relay.conductor.chat_id, "I'm ready", reply="tone:flat")
        for _ in range(100):
            if ("set_level", "dglab:x:A", 20) in bridge.commands:
                break
            await asyncio.sleep(0.03)
        assert relay.core.state is State.RUNNING and ("set_level", "dglab:x:A", 20) in bridge.commands
        server.ui_types(relay.conductor.chat_id, "red", reply="tone:flat")
        for _ in range(100):
            if relay.core.state is State.STOPPED:
                break
            await asyncio.sleep(0.03)
        assert relay.core.state is State.STOPPED and bridge.commands[-1][0] in ("stop_all", "light")
        relay.request_stop()
        await run
        texts = [m["content"] for m in server.chats[relay.conductor.chat_id]["history"]["messages"].values()]
        assert any("OUT OF CHARACTER" in t for t in texts)
    finally:
        server.close()


def test_check_chat_command_and_example_config(tmp_path):
    from pathlib import Path
    from relay.__main__ import check_chat
    from relay.config import load_config
    example = load_config(Path(__file__).resolve().parents[1] / "relay.example.toml")
    assert example.buttons["B1"] and example.ceilings[example.pulse_output] == 15
    server = FakeOpenWebUI(False, reply='tone:flat | device:none | say "Check."')
    try:
        cfg_path = tmp_path / "relay.toml"
        cfg_path.write_text(f'openwebui_url = "{server.url}"\napi_key = "sk-test"\nmaster_model_id = "master"\n'
                            '[buttons]\nB1 = "pawprint:1"\nB2 = "pawprint:2"\n')
        assert asyncio.run(check_chat(cfg_path)) == 0
    finally:
        server.close()
    with pytest.raises(ValueError, match="unknown key"):
        bad = tmp_path / "bad.toml"
        bad.write_text('nonsense = 1\n[buttons]\nB1 = "x"\nB2 = "y"\n')
        load_config(bad)
