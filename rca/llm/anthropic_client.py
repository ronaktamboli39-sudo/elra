"""Anthropic (Claude) adapter.

Uses Anthropic's GA structured-outputs feature
(`output_config={"format": {"type": "json_schema", "schema": ...}}`),
which constrains the response's text content block to valid JSON matching
the schema -- no beta header required. We deliberately do NOT use the
older "force a tool call to smuggle out JSON" trick: current-generation
Claude models reject a forced `tool_choice` when thinking/other features
are involved, and the GA structured-outputs path is now the documented,
supported way to get schema-valid JSON.

Structured outputs only support a subset of JSON Schema (basic types,
enum, properties/required, items, description) and require
`additionalProperties: false` on every object; `_to_anthropic_schema`
below enforces that recursively.

NOTE (see NOTES-part1.md): this adapter has been exercised against a
monkeypatched `_call_once` in unit tests only, not against the live
Anthropic API in this environment (no API key configured here). The
request shape follows Anthropic's current published docs as of Dec 2026.
"""
from __future__ import annotations

import copy
import os

from .base import BaseJSONLLMClient, _RateLimited, _Transient
from .errors import LLMConfigError

DEFAULT_MODEL = "claude-sonnet-5-6"
DEFAULT_MAX_TOKENS = 16000  # thinking counts towards this limit


class AnthropicLLMClient(BaseJSONLLMClient):
    def __init__(self, api_key: str | None = None, model: str | None = None, max_tokens: int = DEFAULT_MAX_TOKENS):
        try:
            import anthropic
        except ImportError as e:  # pragma: no cover - exercised only when SDK missing
            raise LLMConfigError(
                "the 'anthropic' package is required for provider 'anthropic' "
                "(pip install anthropic)"
            ) from e

        api_key = api_key or os.environ.get("ANTHROPIC_API_KEY")
        if not api_key:
            raise LLMConfigError("ANTHROPIC_API_KEY is required for provider 'anthropic'")

        self._anthropic = anthropic
        self._client = anthropic.Anthropic(api_key=api_key)
        self.model = model or os.environ.get("LLM_MODEL") or DEFAULT_MODEL
        self.max_tokens = max_tokens

    def _call_once(self, system: str, user: str, schema: dict) -> str:
        anthropic = self._anthropic
        try:
            response = self._client.messages.create(
                model=self.model,
                max_tokens=self.max_tokens,
                system=system,
                messages=[{"role": "user", "content": user}],
                output_config={
                    "format": {
                        "type": "json_schema",
                        "schema": _to_anthropic_schema(schema),
                    }
                },
            )
        except anthropic.RateLimitError as e:
            raise _RateLimited(str(e)) from e
        except anthropic.APIConnectionError as e:
            raise _Transient(str(e)) from e
        except anthropic.APIStatusError as e:
            if e.status_code == 429:
                raise _RateLimited(str(e)) from e
            if 500 <= e.status_code < 600:
                raise _Transient(str(e)) from e
            raise

        used = getattr(response, "usage", None)
        self._record(getattr(used, "input_tokens", 0), getattr(used, "output_tokens", 0))
        parts = [block.text for block in response.content if getattr(block, "type", None) == "text"]
        text = "".join(parts)
        if not text:  # pragma: no cover - defensive
            raise _Transient("empty text content in Anthropic response")
        return text


# JSON Schema keywords Anthropic's structured-outputs subset supports.
_ALLOWED_KEYS = {
    "type",
    "description",
    "enum",
    "items",
    "properties",
    "required",
    "additionalProperties",
}


def _to_anthropic_schema(schema: dict) -> dict:
    """Recursively strip unsupported keywords and force additionalProperties: false
    on every object, as Anthropic's structured-outputs docs require."""
    if not isinstance(schema, dict):
        return schema

    out: dict = {}
    for key in _ALLOWED_KEYS:
        if key not in schema:
            continue
        if key == "items":
            out["items"] = _to_anthropic_schema(schema["items"])
        elif key == "properties":
            out["properties"] = {k: _to_anthropic_schema(v) for k, v in schema["properties"].items()}
        else:
            out[key] = copy.deepcopy(schema[key])

    if out.get("type") == "object":
        out.setdefault("properties", {})
        out["additionalProperties"] = False

    return out
