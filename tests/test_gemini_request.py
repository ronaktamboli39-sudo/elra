"""The real google-genai SDK against a local fake server: checks the URL and body we send."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from rca.llm.errors import LLMConfigError
from rca.llm.gemini_client import GeminiLLMClient


def serve(status, payload, seen):
    class H(BaseHTTPRequestHandler):
        def _reply(self, code, body):
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            seen.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            self._reply(status, payload)

        def do_GET(self):
            self._reply(200, {"models": [{"name": "models/some-flash"}]})

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


SCHEMA = {"type": "object", "properties": {"ok": {"type": "string"}}, "required": ["ok"]}


def test_uses_v1beta_and_sends_a_schema(monkeypatch):
    seen = []
    server = serve(200, {"candidates": [{"content": {"parts": [{"text": '{"ok":"yes"}'}]}}]}, seen)
    monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", f"http://127.0.0.1:{server.server_port}")
    assert GeminiLLMClient(api_key="k", model="m").complete_json("s", "u", SCHEMA) == {"ok": "yes"}
    path, body = seen[0]
    assert path == "/v1beta/models/m:generateContent" and "responseSchema" in body["generationConfig"]
    server.shutdown()


def test_unknown_model_lists_what_is_available(monkeypatch):
    server = serve(404, {"error": {"code": 404, "message": "not found", "status": "NOT_FOUND"}}, [])
    monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", f"http://127.0.0.1:{server.server_port}")
    with pytest.raises(LLMConfigError, match="some-flash"):
        GeminiLLMClient(api_key="k", model="m").complete_json("s", "u", SCHEMA)
    server.shutdown()
