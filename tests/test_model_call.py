"""Model calls with hard limits, against a fake Open WebUI that streams (and notices a hang-up)."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from pishock_bridge.model_call import ModelCallError, ModelStopped, strip_thinking, stream_chat


class QuietServer(ThreadingHTTPServer):
    """The bridge hangs up on purpose (time limits, Stop): that is not an error worth printing."""
    daemon_threads = True

    def handle_error(self, request, client_address):
        import sys
        if isinstance(sys.exc_info()[1], (ConnectionError, OSError)):
            return
        super().handle_error(request, client_address)


class FakeStream:
    """``script`` decides the answer: a list of (delay_s, chunk-dict or raw bytes); ``forever`` keeps
    sending a piece every 0.1 s, like a model that never stops thinking."""

    def __init__(self, script=(), forever=False, status=200, json_answer=None, silent=False):
        self.script, self.forever, self.status = list(script), forever, status
        self.json_answer, self.silent = json_answer, silent
        self.bodies: list[dict] = []
        self.hung_up = threading.Event()        # the server saw the bridge hang up
        self.sent_after_hang_up = 0
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_POST(self):
                owner.bodies.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                if owner.status != 200:
                    raw = b'{"detail": "Not authenticated"}'
                    self.send_response(owner.status)
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                if owner.json_answer is not None:
                    raw = json.dumps(owner.json_answer).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                try:
                    if owner.silent:
                        time.sleep(3)
                        return
                    for delay, piece in owner.script:
                        time.sleep(delay)
                        self._chunk(piece)
                    while owner.forever:
                        time.sleep(0.1)
                        self._chunk({"choices": [{"delta": {"reasoning_content": "hmm "}}]})
                    self._chunk(b"data: [DONE]\n\n")
                    self.wfile.write(b"0\r\n\r\n")
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    owner.hung_up.set()

            def _chunk(self, piece):
                data = piece if isinstance(piece, bytes) else b"data: " + json.dumps(piece).encode() + b"\n\n"
                self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
                self.wfile.flush()

        self.httpd = QuietServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.forever = False
        self.httpd.shutdown()


@pytest.fixture
def server():
    made = []

    def make(**kw):
        made.append(FakeStream(**kw))
        return made[-1]
    yield make
    for s in made:
        s.close()


def content(text, finish=None):
    choice = {"delta": {"content": text}}
    if finish:
        choice["finish_reason"] = finish
    return {"choices": [choice]}


MESSAGES = [{"role": "user", "content": "hi"}]


def test_a_streamed_answer_with_its_thinking_removed_and_the_limit_sent(server):
    s = server(script=[(0, {"choices": [{"delta": {"reasoning_content": "let me think"}}]}),
                       (0, content("<think>more thinking</think>")), (0, content('{"name": ')),
                       (0, content('"x"}', finish="stop"))])
    progress = []
    result = stream_chat(s.url, "sk", "qwen", MESSAGES, max_tokens=777, time_limit_s=10,
                         on_progress=lambda *a: progress.append(a))
    assert result.text == '{"name": "x"}' and result.finish_reason == "stop" and result.thinking
    body = s.bodies[0]
    assert body["max_tokens"] == 777 and body["stream"] is True and body["model"] == "qwen"


def test_the_time_limit_hangs_up_and_the_server_sees_it(server):
    """The bug: a request that wasn't streamed kept Qwen generating after the bridge gave up."""
    s = server(forever=True)
    started = time.monotonic()
    with pytest.raises(ModelStopped) as caught:
        stream_chat(s.url, "sk", "qwen", MESSAGES, max_tokens=100, time_limit_s=1.0)
    assert caught.value.reason == "time" and time.monotonic() - started < 2.5
    assert caught.value.tokens > 0 and "time limit" in str(caught.value)
    assert s.hung_up.wait(3), "the server must notice the hang-up (that is what stops the model)"


def test_stop_ends_it_at_once(server):
    s = server(forever=True)
    cancel = threading.Event()
    threading.Timer(0.4, cancel.set).start()
    started = time.monotonic()
    with pytest.raises(ModelStopped) as caught:
        stream_chat(s.url, "sk", "qwen", MESSAGES, max_tokens=100, time_limit_s=60, cancel=cancel)
    assert caught.value.reason == "cancelled" and time.monotonic() - started < 1.5
    assert s.hung_up.wait(3)


def test_a_server_that_sends_nothing(server):
    s = server(silent=True)
    with pytest.raises(ModelStopped) as caught:
        stream_chat(s.url, "sk", "qwen", MESSAGES, max_tokens=100, time_limit_s=60, silent_s=1)
    assert caught.value.reason == "silent"


def test_errors_and_a_server_that_ignores_stream(server):
    with pytest.raises(ModelCallError, match="HTTP 401"):
        stream_chat(server(status=401).url, "bad", "qwen", MESSAGES, max_tokens=100, time_limit_s=5)
    plain = server(json_answer={"choices": [{"message": {"content": "<think>x</think>ok"},
                                             "finish_reason": "length"}], "usage": {"completion_tokens": 100}})
    result = stream_chat(plain.url, "sk", "qwen", MESSAGES, max_tokens=100, time_limit_s=5)
    assert result.text == "ok" and result.finish_reason == "length" and result.tokens == 100
    with pytest.raises(ModelCallError, match="Could not reach"):
        stream_chat("http://127.0.0.1:1", "sk", "qwen", MESSAGES, max_tokens=100, time_limit_s=5)


def test_scene_writer_reports_the_token_limit_and_the_stop(server):
    from pishock_bridge.hub.scene_ai import SceneAIError, openwebui_complete
    s = server(script=[(0, {"choices": [{"delta": {"reasoning_content": "..."}}]}),
                       (0, content("{", finish="length"))])
    with pytest.raises(SceneAIError, match="limit of 512 tokens before finishing \\(most of it thinking\\)"):
        openwebui_complete(s.url, "sk", "qwen", MESSAGES, timeout=5, max_tokens=512)
    with pytest.raises(SceneAIError, match="stopped after .* Nothing keeps running"):
        openwebui_complete(server(forever=True).url, "sk", "qwen", MESSAGES, timeout=1, max_tokens=512)


def test_strip_thinking():
    assert strip_thinking("<think>a\nb</think>\n[1]") == "[1]"
    assert strip_thinking("half a thought</think>{}") == "{}"
    assert strip_thinking("<THINKING>x</THINKING>ok") == "ok"
