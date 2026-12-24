"""A deterministic LLMClient that needs no network access or API key.

Used for: Part 1's own unit tests (via a scripted list of canned
responses), and as the `provider: mock` option in config.yaml so the rest
of the system can run end-to-end offline.
"""
from __future__ import annotations

from typing import Any, Callable

from .jsonschema_utils import default_from_schema

ScriptFn = Callable[[str, str, dict, int], dict]


class MockLLMClient:
    """Scripted or schema-stub LLM client.

    - If `responses` is a list, each call to `complete_json` pops the next
      entry and returns it as-is (the caller/test is responsible for making
      sure it validates against the schema it asked for).
    - If `responses` is a callable, it is invoked as
      `responses(system, user, schema, call_index)` and must return a dict.
    - Once the list is exhausted (or none was given), falls back to
      `default_from_schema(schema)` so callers never crash on a missing
      script entry -- this keeps the investigation loop's "done" /
      "no more calls" paths exercising real code instead of needing an
      infinite script.
    """

    def __init__(self, responses: list[dict] | ScriptFn | None = None):
        self._responses = responses
        self._index = 0
        self.calls: list[dict] = []  # recorded (system, user, schema) for assertions in tests

    def complete_json(self, system: str, user: str, schema: dict) -> dict:
        self.calls.append({"system": system, "user": user, "schema": schema})
        try:
            if callable(self._responses):
                return self._responses(system, user, schema, self._index)
            if self._responses is not None and self._index < len(self._responses):
                return self._responses[self._index]
            return default_from_schema(schema)
        finally:
            self._index += 1
