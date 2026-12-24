import os

import pytest

from rca.llm import build_llm, MockLLMClient
from rca.llm.base import BaseJSONLLMClient, _RateLimited, _Transient
from rca.llm.errors import LLMConfigError, LLMRateLimitedError, LLMValidationError
from rca.llm.jsonschema_utils import default_from_schema, validate_against_schema

SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "count": {"type": "integer"},
        "tag": {"type": "string", "enum": ["a", "b"]},
    },
    "required": ["name", "count", "tag"],
}


# ---------------------------------------------------------------------------
# jsonschema_utils
# ---------------------------------------------------------------------------


def test_validate_against_schema_ok():
    assert validate_against_schema({"name": "x", "count": 1, "tag": "a"}, SCHEMA) is None


def test_validate_against_schema_reports_error():
    err = validate_against_schema({"name": "x", "count": "not-an-int", "tag": "a"}, SCHEMA)
    assert err is not None
    assert "count" in err


def test_default_from_schema_fills_required_fields():
    out = default_from_schema(SCHEMA)
    assert out == {"name": "", "count": 0, "tag": "a"}
    assert validate_against_schema(out, SCHEMA) is None


def test_default_from_schema_handles_arrays_and_nesting():
    schema = {
        "type": "object",
        "properties": {
            "items": {
                "type": "array",
                "minItems": 1,
                "items": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]},
            }
        },
        "required": ["items"],
    }
    out = default_from_schema(schema)
    assert out == {"items": [{"id": ""}]}


# ---------------------------------------------------------------------------
# MockLLMClient
# ---------------------------------------------------------------------------


def test_mock_llm_returns_scripted_responses_in_order():
    llm = MockLLMClient(responses=[{"x": 1}, {"x": 2}])
    assert llm.complete_json("sys", "user", {}) == {"x": 1}
    assert llm.complete_json("sys", "user", {}) == {"x": 2}


def test_mock_llm_falls_back_to_schema_stub_once_script_exhausted():
    llm = MockLLMClient(responses=[{"x": 1}])
    llm.complete_json("sys", "user", {})
    out = llm.complete_json("sys", "user", SCHEMA)
    assert validate_against_schema(out, SCHEMA) is None


def test_mock_llm_records_calls():
    llm = MockLLMClient()
    llm.complete_json("sys1", "user1", SCHEMA)
    assert llm.calls == [{"system": "sys1", "user": "user1", "schema": SCHEMA}]


# ---------------------------------------------------------------------------
# BaseJSONLLMClient retry/backoff scaffolding
# ---------------------------------------------------------------------------


class _ScriptedBase(BaseJSONLLMClient):
    """Test double exercising the retry/backoff logic every real adapter inherits."""

    max_retryable_attempts = 3
    base_backoff_seconds = 0.0  # keep tests fast
    max_backoff_seconds = 0.0

    def __init__(self, script):
        self._script = list(script)
        self.call_count = 0

    def _call_once(self, system, user, schema):
        self.call_count += 1
        item = self._script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def test_base_llm_succeeds_first_try():
    client = _ScriptedBase(['{"name": "x", "count": 1, "tag": "a"}'])
    out = client.complete_json("sys", "user", SCHEMA)
    assert out == {"name": "x", "count": 1, "tag": "a"}
    assert client.call_count == 1


def test_base_llm_retries_on_invalid_json_then_succeeds():
    client = _ScriptedBase(["not json at all", '{"name": "x", "count": 1, "tag": "a"}'])
    out = client.complete_json("sys", "user", SCHEMA)
    assert out == {"name": "x", "count": 1, "tag": "a"}
    assert client.call_count == 2


def test_base_llm_retries_on_schema_violation_then_succeeds():
    client = _ScriptedBase(
        ['{"name": "x", "count": "nope", "tag": "a"}', '{"name": "x", "count": 1, "tag": "a"}']
    )
    out = client.complete_json("sys", "user", SCHEMA)
    assert out == {"name": "x", "count": 1, "tag": "a"}
    assert client.call_count == 2


def test_base_llm_gives_up_after_validation_retries_exhausted():
    client = _ScriptedBase(["nope"] * 10)
    with pytest.raises(LLMValidationError):
        client.complete_json("sys", "user", SCHEMA)
    assert client.call_count == client.max_validation_retries + 1


def test_base_llm_strips_markdown_code_fences():
    client = _ScriptedBase(['```json\n{"name": "x", "count": 1, "tag": "a"}\n```'])
    out = client.complete_json("sys", "user", SCHEMA)
    assert out == {"name": "x", "count": 1, "tag": "a"}


def test_base_llm_backs_off_and_retries_rate_limits_then_succeeds():
    client = _ScriptedBase([_RateLimited("429"), _RateLimited("429"), '{"name": "x", "count": 1, "tag": "a"}'])
    out = client.complete_json("sys", "user", SCHEMA)
    assert out == {"name": "x", "count": 1, "tag": "a"}
    assert client.call_count == 3


def test_base_llm_rate_limit_exhausted_raises():
    client = _ScriptedBase([_RateLimited("429")] * 10)
    with pytest.raises(LLMRateLimitedError):
        client.complete_json("sys", "user", SCHEMA)
    assert client.call_count == client.max_retryable_attempts


def test_base_llm_transient_error_also_retries():
    client = _ScriptedBase([_Transient("503"), '{"name": "x", "count": 1, "tag": "a"}'])
    out = client.complete_json("sys", "user", SCHEMA)
    assert out == {"name": "x", "count": 1, "tag": "a"}


# ---------------------------------------------------------------------------
# build_llm factory
# ---------------------------------------------------------------------------


def test_build_llm_mock_default():
    llm = build_llm({})
    assert isinstance(llm, MockLLMClient)


def test_build_llm_mock_with_script():
    llm = build_llm({"llm": {"provider": "mock", "script": [{"a": 1}]}})
    assert llm.complete_json("s", "u", {}) == {"a": 1}


def test_build_llm_unknown_provider_raises():
    with pytest.raises(LLMConfigError):
        build_llm({"llm": {"provider": "not-a-real-provider"}})


def test_build_llm_anthropic_missing_key_raises(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(LLMConfigError):
        build_llm({"llm": {"provider": "anthropic"}})


def test_build_llm_anthropic_constructs_with_key():
    from rca.llm.anthropic_client import AnthropicLLMClient

    llm = build_llm({"llm": {"provider": "anthropic", "api_key": "fake-key-for-construction-only", "model": "claude-sonnet-5"}})
    assert isinstance(llm, AnthropicLLMClient)
    assert llm.model == "claude-sonnet-5"


def test_build_llm_gemini_missing_key_raises(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(LLMConfigError):
        build_llm({"llm": {"provider": "gemini"}})


def test_build_llm_gemini_constructs_with_key():
    from rca.llm.gemini_client import GeminiLLMClient

    llm = build_llm({"llm": {"provider": "gemini", "api_key": "fake-key-for-construction-only", "model": "gemini-3.6-flash"}})
    assert isinstance(llm, GeminiLLMClient)
    assert llm.model == "gemini-3.6-flash"


# ---------------------------------------------------------------------------
# Provider schema converters (pure functions; no network/SDK calls)
# ---------------------------------------------------------------------------


def test_gemini_schema_converter_uppercases_types_and_recurses():
    from rca.llm.gemini_client import _to_gemini_schema

    out = _to_gemini_schema(SCHEMA)
    assert out["type"] == "OBJECT"
    assert out["properties"]["name"]["type"] == "STRING"
    assert out["properties"]["count"]["type"] == "INTEGER"
    assert out["required"] == ["name", "count", "tag"]


def test_gemini_schema_converter_recurses_into_arrays():
    from rca.llm.gemini_client import _to_gemini_schema

    schema = {"type": "array", "items": {"type": "object", "properties": {"id": {"type": "string"}}}}
    out = _to_gemini_schema(schema)
    assert out["type"] == "ARRAY"
    assert out["items"]["type"] == "OBJECT"
    assert out["items"]["properties"]["id"]["type"] == "STRING"


def test_anthropic_schema_converter_forces_additional_properties_false():
    from rca.llm.anthropic_client import _to_anthropic_schema

    out = _to_anthropic_schema(SCHEMA)
    assert out["additionalProperties"] is False
    assert out["type"] == "object"


def test_anthropic_schema_converter_recurses_into_nested_objects():
    from rca.llm.anthropic_client import _to_anthropic_schema

    schema = {
        "type": "object",
        "properties": {"child": {"type": "object", "properties": {"x": {"type": "string"}}}},
    }
    out = _to_anthropic_schema(schema)
    assert out["properties"]["child"]["additionalProperties"] is False
