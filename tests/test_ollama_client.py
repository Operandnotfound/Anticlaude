"""Tests for the streaming Ollama client, using a local fake Ollama server."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from anticlaude import ollama
from anticlaude.config import Config


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # silence test noise
        pass

    @property
    def fake(self):
        return self.server.fake

    def do_POST(self):  # /api/chat
        fake = self.fake
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length) or b"{}")
        fake.requests.append(body)

        if fake.http_error is not None:
            payload = json.dumps({"error": fake.http_error[1]}).encode()
            self.send_response(fake.http_error[0])
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return

        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()
        if fake.hang:
            time.sleep(5)
            return
        for chunk in fake.chunks:
            event = {"message": {"role": "assistant", "content": chunk}, "done": False}
            self.wfile.write((json.dumps(event) + "\n").encode())
            self.wfile.flush()
            if fake.delay:
                time.sleep(fake.delay)
        final = {"done": True, "eval_count": 7, "eval_duration": 3_500_000_000}
        self.wfile.write((json.dumps(final) + "\n").encode())
        self.wfile.flush()

    def do_GET(self):  # /api/tags
        fake = self.fake
        payload = json.dumps({"models": fake.models}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class FakeOllama:
    """Minimal Ollama stand-in: streams NDJSON chunks for /api/chat."""

    def __init__(self, chunks=(), *, models=None, delay=0.0, hang=False, http_error=None):
        self.chunks = list(chunks)
        self.models = models if models is not None else []
        self.delay = delay
        self.hang = hang
        self.http_error = http_error
        self.requests = []
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.fake = self
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"

    def stop(self):
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture()
def cfg():
    return Config()


def test_chat_streams_and_returns_content(cfg):
    server = FakeOllama(["hello ", "world"])
    try:
        cfg.ollama_url = server.url
        content, stats = ollama.chat(cfg, [{"role": "user", "content": "hi"}])
        assert content == "hello world"
        assert stats["eval_count"] == 7
        assert server.requests[0]["model"] == cfg.model
        assert server.requests[0]["options"]["num_ctx"] == cfg.num_ctx
        assert server.requests[0]["keep_alive"] == cfg.keep_alive
    finally:
        server.stop()


def test_chat_http_error_fails_fast_without_retry(cfg):
    server = FakeOllama(http_error=(404, "model 'x' not found"))
    try:
        cfg.ollama_url = server.url
        cfg.request_retries = 3
        with pytest.raises(ollama.OllamaError, match="model 'x' not found"):
            ollama.chat(cfg, [{"role": "user", "content": "hi"}])
        assert len(server.requests) == 1  # no retries on HTTP errors
    finally:
        server.stop()


def test_chat_idle_timeout(cfg):
    server = FakeOllama(["stalled"], hang=True)
    try:
        cfg.ollama_url = server.url
        cfg.idle_timeout_seconds = 1
        cfg.request_retries = 0
        with pytest.raises(ollama.OllamaTimeout):
            ollama.chat(cfg, [{"role": "user", "content": "hi"}])
    finally:
        server.stop()


def test_chat_retries_on_connection_refused(cfg):
    cfg.ollama_url = "http://127.0.0.1:1"  # nothing listens here
    cfg.request_retries = 1
    with pytest.raises(ollama.OllamaError, match="unreachable after retries"):
        ollama.chat(cfg, [{"role": "user", "content": "hi"}])


def test_check_ollama_model_present(cfg):
    server = FakeOllama(models=[{"name": "qwen2.5-coder:1.5b", "size": 986000000}])
    try:
        cfg.ollama_url = server.url
        cfg.model = "qwen2.5-coder:1.5b"
        ok, msg = ollama.check_ollama(cfg)
        assert ok and "available" in msg
    finally:
        server.stop()


def test_check_ollama_model_missing(cfg):
    server = FakeOllama(models=[{"name": "other:latest", "size": 1}])
    try:
        cfg.ollama_url = server.url
        cfg.model = "nope:latest"
        ok, msg = ollama.check_ollama(cfg)
        assert not ok and "not pulled" in msg
    finally:
        server.stop()
