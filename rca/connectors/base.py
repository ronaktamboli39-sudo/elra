from __future__ import annotations

import logging
import math
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

from rca.contracts import ToolResult, ToolSpec
from rca.safety import redact

log = logging.getLogger("rca.connectors")


def parse_time(value: Any = None) -> datetime:
    """ISO string / datetime / None -> aware UTC datetime (None means now)."""
    if value in (None, ""):
        return datetime.now(timezone.utc)
    if not isinstance(value, datetime):
        value = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(v) for v in value]
    if isinstance(value, Decimal):
        value = float(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if value is None or isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, bytes):
        return f"<{len(value)} bytes>"
    return str(value)


_TYPES = {"string": str, "integer": int, "boolean": bool}


class BaseConnector:
    name = "base"

    def __init__(self) -> None:
        self._tools: dict[str, tuple] = {}

    def add(self, name: str, description: str, properties: dict, required: tuple = ()) -> None:
        schema = {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}
        self._tools[name] = (description, schema, getattr(self, "_" + name))

    def tools(self) -> list[ToolSpec]:
        return [ToolSpec(name=n, description=d, parameters=s) for n, (d, s, _) in self._tools.items()]

    def call(self, tool: str, args: dict) -> ToolResult:
        """Never raises."""
        try:
            if tool not in self._tools:
                raise ValueError(f"unknown tool {tool!r}")
            _, schema, fn = self._tools[tool]
            args = {k: v for k, v in (args or {}).items() if v is not None}
            unknown = set(args) - set(schema["properties"])
            missing = set(schema["required"]) - set(args)
            if unknown or missing:
                raise ValueError(f"bad arguments; unknown={sorted(unknown)} missing={sorted(missing)}")
            for key, value in args.items():
                expected = _TYPES[schema["properties"][key]["type"]]
                if not isinstance(value, expected) or (expected is int and isinstance(value, bool)):
                    raise ValueError(f"argument {key!r} must be {schema['properties'][key]['type']}")
            summary, data = fn(**args)
            return ToolResult(ok=True, summary=redact(summary), data=redact(jsonable(data)))
        except Exception as err:  # contract: never raise
            message = redact(f"{type(err).__name__}: {err}")[:500]
            log.warning("tool %s failed: %s", tool, message)
            return ToolResult(ok=False, summary=f"{tool} failed", error=message)
