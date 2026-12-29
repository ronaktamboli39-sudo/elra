"""Shared scaffolding for provider-backed LLMClient implementations.

Each concrete adapter (Gemini, Anthropic) only has to implement
`_call_once`, which sends one request and returns the raw text the model
produced (or raises `_RateLimited` / `_Transient` on retryable failures).
Everything else -- JSON parsing, schema validation with a corrective
retry, and exponential backoff on rate limits -- lives here so the two
adapters cannot drift apart.
"""
from __future__ import annotations

import json
import os
import time

from .errors import LLMValidationError, LLMRateLimitedError
from .jsonschema_utils import validate_against_schema


class _RateLimited(Exception):
    """Raised internally by a subclass's _call_once to request a backoff+retry."""


class _Transient(Exception):
    """Raised internally for other retryable (e.g. 5xx/connection) failures."""


class BaseJSONLLMClient:
    """Common complete_json() implementation: validate-and-retry + backoff.

    Subclasses must implement `_call_once(system, user, schema) -> str`,
    returning the model's raw text output for one attempt, and should raise
    `_RateLimited` for 429s and `_Transient` for other retryable errors
    (5xx, timeouts, connection resets). Anything else should propagate as
    a normal exception, which `complete_json` lets through unmodified.
    """

    max_validation_retries = 2
    max_retryable_attempts = 8
    base_backoff_seconds = 1.0
    max_backoff_seconds = 30.0

    def _record(self, input_tokens, output_tokens) -> None:
        if not hasattr(self, "usage"):
            self.usage = {"llm_calls": 0, "input_tokens": 0, "output_tokens": 0}
        self.usage["llm_calls"] += 1
        self.usage["input_tokens"] += input_tokens or 0
        self.usage["output_tokens"] += output_tokens or 0

    def complete_json(self, system: str, user: str, schema: dict) -> dict:
        # Providers cannot express "an object with any keys" (tool arguments), so
        # it travels as a JSON string and is decoded before validation.
        wire_schema = _to_wire_schema(schema)
        validation_error: str | None = None
        last_raw: str | None = None

        for _ in range(self.max_validation_retries + 1):
            prompt_user = user
            if validation_error is not None:
                prompt_user = (
                    f"{user}\n\n"
                    "Your previous response did not satisfy the required JSON "
                    "schema. Return ONLY corrected JSON (no prose, no markdown "
                    f"fences) that fixes this problem: {validation_error}\n"
                    f"Previous response was:\n{last_raw}"
                )

            raw = self._call_with_backoff(system, prompt_user, wire_schema)
            last_raw = raw
            cleaned = _strip_code_fences(raw)

            try:
                data = json.loads(cleaned)
            except json.JSONDecodeError as e:
                validation_error = f"response was not valid JSON ({e})"
                continue

            data = _decode_open_objects(data, schema)
            error = validate_against_schema(data, schema)
            if error is None:
                return data
            validation_error = error

        raise LLMValidationError(
            f"provider never returned schema-valid JSON after "
            f"{self.max_validation_retries + 1} attempts: {validation_error}"
        )

    def _pace(self) -> None:
        """Space requests out when LLM_RPM (requests per minute) is set, for free tiers."""
        rpm = float(os.environ.get("LLM_RPM") or 0)
        if rpm > 0:
            wait = getattr(self, "_next_call", 0.0) - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._next_call = time.monotonic() + 60.0 / rpm

    def _call_with_backoff(self, system: str, user: str, schema: dict) -> str:
        delay = self.base_backoff_seconds
        last_exc: Exception | None = None

        for attempt in range(self.max_retryable_attempts):
            try:
                self._pace()
                return self._call_once(system, user, schema)
            except _RateLimited as e:
                last_exc = e
            except _Transient as e:
                last_exc = e

            if attempt < self.max_retryable_attempts - 1:
                time.sleep(delay)
                delay = min(delay * 2, self.max_backoff_seconds)

        raise LLMRateLimitedError(
            f"gave up after {self.max_retryable_attempts} attempts: {last_exc}"
        )

    def _call_once(self, system: str, user: str, schema: dict) -> str:  # pragma: no cover
        raise NotImplementedError


def _is_open_object(schema: dict) -> bool:
    return schema.get("type") == "object" and not schema.get("properties")


def _to_wire_schema(schema: dict) -> dict:
    if _is_open_object(schema):
        return {"type": "string", "description": 'A JSON object written as a string, e.g. {"name": "value"}. Use {} if empty.'}
    out = dict(schema)
    if "items" in out:
        out["items"] = _to_wire_schema(out["items"])
    if "properties" in out:
        out["properties"] = {k: _to_wire_schema(v) for k, v in out["properties"].items()}
    return out


def _decode_open_objects(data, schema: dict):
    if _is_open_object(schema) and isinstance(data, str):
        try:
            return json.loads(data or "{}")
        except json.JSONDecodeError:
            return data  # left as a string, so validation reports it
    if isinstance(data, list) and "items" in schema:
        return [_decode_open_objects(v, schema["items"]) for v in data]
    if isinstance(data, dict) and "properties" in schema:
        props = schema["properties"]
        return {k: _decode_open_objects(v, props[k]) if k in props else v for k, v in data.items()}
    return data


def _strip_code_fences(text: str) -> str:
    t = text.strip()
    if t.startswith("```"):
        lines = t.splitlines()
        if lines:
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        t = "\n".join(lines).strip()
    return t
