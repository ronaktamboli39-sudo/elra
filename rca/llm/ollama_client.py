"""Open models on this machine through Ollama's /api/chat (no key, no quota, data stays local)."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

from .base import BaseJSONLLMClient, _Transient
from .errors import LLMConfigError

DEFAULT_MODEL = "qwen3.5:4b"
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never proxy localhost


class OllamaLLMClient(BaseJSONLLMClient):
    def __init__(self, model: str | None = None, host: str | None = None):
        self.model = model or os.environ.get("LLM_MODEL") or DEFAULT_MODEL
        self.host = (host or os.environ.get("OLLAMA_URL") or "http://127.0.0.1:11434").rstrip("/")
        self.num_ctx = int(os.environ.get("OLLAMA_NUM_CTX") or 16384)

    def _fit(self, system: str, user: str) -> str:
        """Ollama silently drops text beyond num_ctx, so trim the middle ourselves."""
        room = max(4000, (self.num_ctx - 2000) * 3 - len(system))
        if len(user) <= room:
            return user
        return f"{user[: room // 2]}\n...[middle omitted to fit the model]...\n{user[-(room // 2):]}"

    def _call_once(self, system: str, user: str, schema: dict) -> str:
        body = {"model": self.model, "stream": False, "think": os.environ.get("OLLAMA_THINK") == "1", "format": schema,
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": self._fit(system, user)}],
                "options": {"temperature": 0, "seed": 0, "num_ctx": self.num_ctx}}
        request = urllib.request.Request(f"{self.host}/api/chat", json.dumps(body).encode(),
                                         {"Content-Type": "application/json"})
        try:
            with _OPENER.open(request, timeout=900) as response:
                reply = json.loads(response.read())
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:300]
            if e.code == 404:
                raise LLMConfigError(f"Model '{self.model}' is not downloaded. Run: ollama pull {self.model}") from e
            if e.code >= 500:
                raise _Transient(detail) from e
            raise LLMConfigError(f"Ollama refused the request ({e.code}): {detail}") from e
        except (urllib.error.URLError, TimeoutError) as e:
            raise LLMConfigError(f"Cannot reach Ollama at {self.host}. Is the Ollama app running? {e}") from e
        self._record(reply.get("prompt_eval_count"), reply.get("eval_count"))
        return reply["message"]["content"]
