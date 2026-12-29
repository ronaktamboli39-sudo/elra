"""Gemini adapter.

Uses the `google-genai` SDK's native structured-output support
(`response_mime_type="application/json"` + `response_schema=...`), which
is documented to be the only way to *guarantee* schema-valid JSON from
Gemini (a bare `response_mime_type` without a schema is only "a strong
hint"). Gemini's structured-output schema format is a restricted,
upper-cased subset of OpenAPI/JSON-Schema (`"type": "OBJECT"` etc.), so we
convert our plain (lower-case) JSON Schemas before sending them.

NOTE (see NOTES-part1.md): this adapter has been exercised against a
monkeypatched `_call_once` in unit tests only. It has not been run against
the live Gemini API in this environment (no network egress to
generativelanguage.googleapis.com here, and no API key). The request
shape below follows Google's current published docs as of Dec 2026;
verify against `google-genai`'s installed version if results look off.
"""
from __future__ import annotations

import os

from .base import BaseJSONLLMClient, _RateLimited, _Transient
from .errors import LLMConfigError

DEFAULT_MODEL = "gemini-flash-latest"


class GeminiLLMClient(BaseJSONLLMClient):
    def __init__(self, api_key: str | None = None, model: str | None = None):
        try:
            from google import genai  # noqa: F401
        except ImportError as e:  # pragma: no cover - exercised only when SDK missing
            raise LLMConfigError(
                "the 'google-genai' package is required for provider 'gemini' "
                "(pip install google-genai)"
            ) from e

        api_key = api_key or os.environ.get("GEMINI_API_KEY")
        if not api_key:
            raise LLMConfigError("GEMINI_API_KEY is required for provider 'gemini'")

        self._genai = genai
        # Recent SDK versions default to "v1", where model aliases and structured output are not available.
        self._client = genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})
        self.model = model or os.environ.get("LLM_MODEL") or DEFAULT_MODEL

    def _call_once(self, system: str, user: str, schema: dict) -> str:
        types = self._genai.types
        try:
            response = self._client.models.generate_content(
                model=self.model,
                contents=user,
                config=types.GenerateContentConfig(
                    system_instruction=system,
                    temperature=0,
                    response_mime_type="application/json",
                    response_schema=_to_gemini_schema(schema),
                ),
            )
        except Exception as e:  # SDK raises google.genai.errors.{ClientError,ServerError}
            code = getattr(e, "code", None) or getattr(e, "status_code", None)
            message = str(e)
            if code == 429 or "RESOURCE_EXHAUSTED" in message or "429" in message:
                raise _RateLimited(message) from e
            if code is not None and 500 <= int(code) < 600:
                raise _Transient(message) from e
            if "UNAVAILABLE" in message or "DEADLINE_EXCEEDED" in message:
                raise _Transient(message) from e
            if code == 404:
                try:
                    names = [m.name.removeprefix("models/") for m in self._client.models.list()]
                except Exception:
                    names = []
                flash = ", ".join(n for n in names if "flash" in n) or "could not list them"
                raise LLMConfigError(f"Model '{self.model}' was not found. Set LLM_MODEL to one of: {flash}") from e
            raise

        used = getattr(response, "usage_metadata", None)
        self._record(getattr(used, "prompt_token_count", 0),
                     (getattr(used, "candidates_token_count", 0) or 0) + (getattr(used, "thoughts_token_count", 0) or 0))
        text = getattr(response, "text", None)
        if text is None:  # pragma: no cover - defensive, SDK normally always sets .text
            raise _Transient("empty response from Gemini (no .text on response)")
        return text


_TYPE_MAP = {
    "object": "OBJECT",
    "array": "ARRAY",
    "string": "STRING",
    "integer": "INTEGER",
    "number": "NUMBER",
    "boolean": "BOOLEAN",
    "null": "NULL",
}

# Fields Gemini's structured-output schema subset actually understands.
# (See Vertex/Gemini "Control generated output" docs.) Everything else
# (e.g. "additionalProperties", "$schema") is dropped rather than sent,
# since unsupported fields can trigger a 400 on some model versions.
_ALLOWED_KEYS = {
    "type",
    "format",
    "description",
    "nullable",
    "enum",
    "items",
    "properties",
    "required",
    "propertyOrdering",
    "minItems",
    "maxItems",
    "minimum",
    "maximum",
}


def _to_gemini_schema(schema: dict) -> dict:
    """Convert a plain JSON Schema into Gemini's upper-cased structured-output subset."""
    if not isinstance(schema, dict):
        return schema

    out: dict = {}
    schema_type = schema.get("type")
    if schema_type in _TYPE_MAP:
        out["type"] = _TYPE_MAP[schema_type]
    elif schema_type is not None:
        out["type"] = str(schema_type).upper()

    for key in _ALLOWED_KEYS:
        if key == "type" or key not in schema:
            continue
        if key == "items":
            out["items"] = _to_gemini_schema(schema["items"])
        elif key == "properties":
            out["properties"] = {k: _to_gemini_schema(v) for k, v in schema["properties"].items()}
        else:
            out[key] = schema[key]

    return out
