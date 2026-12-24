"""Fake connectors for testing rca.agent in isolation from the real
rca.connectors (Part 2) implementation, which this part cannot see.

A FakeConnector is a simple scripted stand-in: it's handed a dict of
`tool name -> ToolResult | Exception | callable(args) -> ToolResult` at
construction time, and answers `call()` from that table.
"""
from __future__ import annotations

from typing import Callable

from rca.contracts import ToolResult, ToolSpec

Handler = ToolResult | Callable[[dict], ToolResult] | Exception


class FakeConnector:
    name = "fake"

    def __init__(self, name: str, specs: list[ToolSpec], handlers: dict[str, Handler]):
        self.name = name
        self._specs = specs
        self._handlers = handlers
        self.calls: list[tuple[str, dict]] = []

    def tools(self) -> list[ToolSpec]:
        return list(self._specs)

    def call(self, tool: str, args: dict) -> ToolResult:
        self.calls.append((tool, args))
        handler = self._handlers.get(tool)
        if handler is None:
            return ToolResult(ok=False, summary=f"unknown tool {tool!r}", error="no such tool")
        if isinstance(handler, Exception):
            # Simulate a connector that *shouldn't* raise but a bug made it anyway;
            # investigate() must survive this (contract says call() never raises,
            # but we should not simply trust that blindly).
            raise handler
        if isinstance(handler, ToolResult):
            return handler
        try:
            return handler(args)
        except Exception as e:  # real connectors "never raise" per contract; fakes must still misbehave safely
            return ToolResult(ok=False, summary="fake handler blew up", error=str(e))


class ScriptedLLM:
    """Test double for rca.contracts.LLMClient, used instead of
    rca.llm.MockLLMClient whenever a test needs to control exactly what
    the agent is told at each phase of the loop (orient, hypothesize,
    next_action, update, skeptic, finalize).

    Responses are supplied per-phase as a list; each call to that phase
    pops the next entry, and once a phase's list is exhausted its last
    entry keeps being replayed (so e.g. a single `{"done": True, ...}`
    for "next_action" is enough to end the loop on every subsequent turn).
    The phase is detected from a distinctive, stable substring of the
    `user` prompt that investigate.py actually sends (see PHASE_MARKERS) --
    this is intentionally coupled to investigate.py's wording so a test
    breaks loudly if that wording ever changes instead of silently
    returning the wrong canned answer.
    """

    PHASE_MARKERS: list[tuple[str, str]] = [
        ("orient", "Orientation phase"),
        ("hypotheses", "Generate at least 4 competing hypotheses"),
        ("next_action", "Pick the single next tool call"),
        ("update", "New evidence was just collected"),
        ("skeptic", "acting as a skeptic"),
        ("finalize", "Write the final narrative"),
    ]

    def __init__(self, scripts: dict[str, list[dict]]):
        self._scripts = {k: list(v) for k, v in scripts.items()}
        self._last: dict[str, dict] = {}
        self.calls: list[tuple[str, str]] = []  # (phase, user) -- handy for assertions/debugging

    def complete_json(self, system: str, user: str, schema: dict) -> dict:
        phase = self._detect_phase(user)
        self.calls.append((phase, user))

        queue = self._scripts.get(phase)
        if queue:
            response = queue.pop(0)
            self._last[phase] = response
            return response
        if phase in self._last:
            return self._last[phase]
        return self._fallback(phase, schema)

    def _detect_phase(self, user: str) -> str:
        for phase, marker in self.PHASE_MARKERS:
            if marker in user:
                return phase
        return "unknown"

    @staticmethod
    def _fallback(phase: str, schema: dict) -> dict:
        from rca.llm.jsonschema_utils import default_from_schema

        if phase == "next_action":
            return {"done": True, "tool": "", "args": {}, "reason": "no script left", "target_hypothesis_ids": []}
        if phase == "skeptic":
            return {"attempt_falsification": False, "tool": "", "args": {}, "reason": "no script left"}
        if phase == "update":
            return {"updates": []}
        return default_from_schema(schema)


def simple_spec(name: str, description: str, properties: dict | None = None) -> ToolSpec:
    return ToolSpec(
        name=name,
        description=description,
        parameters={
            "type": "object",
            "properties": properties or {},
        },
    )
