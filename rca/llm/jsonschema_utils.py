"""JSON Schema helpers shared by every LLM adapter.

Kept dependency-light (uses the `jsonschema` package, which is pure Python
and has no network or native-build requirements) so that `rca.llm` can be
imported and unit-tested without any provider SDK installed.
"""
from __future__ import annotations

from typing import Any

import jsonschema


def validate_against_schema(data: Any, schema: dict) -> str | None:
    """Return None if `data` matches `schema`, else a short human-readable error."""
    try:
        jsonschema.validate(instance=data, schema=schema)
    except jsonschema.ValidationError as e:
        path = "/".join(str(p) for p in e.path) or "<root>"
        return f"at {path}: {e.message}"
    except jsonschema.SchemaError as e:  # pragma: no cover - our own schemas should be valid
        return f"invalid schema itself: {e.message}"
    return None


_TYPE_DEFAULTS = {
    "string": "",
    "integer": 0,
    "number": 0.0,
    "boolean": False,
    "null": None,
}


def default_from_schema(schema: dict) -> Any:
    """Build a minimal value that satisfies `schema` well enough to not crash callers.

    Used by the mock LLM client as a fallback when no scripted response is
    queued, and as a last-resort stub. It is deliberately simplistic: it
    fills every property listed in `required` (or, if none, every property),
    picks the first enum value when present, and recurses into nested
    objects/arrays. It does not attempt to satisfy `minItems` beyond 1 or
    other advanced constraints.
    """
    if "enum" in schema and schema["enum"]:
        return schema["enum"][0]

    for key in ("anyOf", "oneOf"):
        if key in schema and schema[key]:
            return default_from_schema(schema[key][0])

    schema_type = schema.get("type", "object")

    if schema_type == "object":
        props = schema.get("properties", {})
        required = schema.get("required") or list(props.keys())
        out: dict[str, Any] = {}
        for name in required:
            sub = props.get(name, {})
            out[name] = default_from_schema(sub)
        return out

    if schema_type == "array":
        min_items = schema.get("minItems", 0)
        item_schema = schema.get("items", {})
        count = max(min_items, 0)
        return [default_from_schema(item_schema) for _ in range(count)]

    return _TYPE_DEFAULTS.get(schema_type, None)
