"""The Ollama adapter against a fake local server."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from rca.llm import build_llm
from rca.llm.errors import LLMConfigError


def serve(status, payload, seen):
    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in ("RCA_MAX_TOOL_CALLS", "RCA_EVIDENCE_CHARS", "RCA_MAX_SECONDS"):
        monkeypatch.setenv(name, "1")
        monkeypatch.delenv(name)
    monkeypatch.setenv("LLM_PROVIDER", "ollama")


SCHEMA = {"type": "object", "properties": {"args": {"type": "object"}}, "required": ["args"]}


def test_request_shape_and_tool_args(monkeypatch):
    seen = []
    server = serve(200, {"message": {"content": '{"args": "{\\"a\\": 1}"}'}, "prompt_eval_count": 7, "eval_count": 3}, seen)
    monkeypatch.setenv("OLLAMA_URL", f"http://127.0.0.1:{server.server_port}")
    llm = build_llm({"llm": {"provider": "gemini"}})
    assert llm.complete_json("s", "x" * 200_000, SCHEMA) == {"args": {"a": 1}}
    path, body = seen[0]
    assert path == "/api/chat" and body["format"]["properties"]["args"]["type"] == "string"
    assert len(body["messages"][1]["content"]) < 50_000 and llm.usage["input_tokens"] == 7
    server.shutdown()


def test_missing_model_says_how_to_get_it(monkeypatch):
    server = serve(404, {"error": "model not found"}, [])
    monkeypatch.setenv("OLLAMA_URL", f"http://127.0.0.1:{server.server_port}")
    with pytest.raises(LLMConfigError, match="ollama pull"):
        build_llm({}).complete_json("s", "u", SCHEMA)
    server.shutdown()
