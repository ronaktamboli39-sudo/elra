"""Save the reasoning trace and usage of every investigation."""
from __future__ import annotations

import inspect
import json
import os
import time
from pathlib import Path

from rca.safety.redact import redact


def traced(investigate):
    def run(signal, connectors, llm, on_event=None, **kwargs):
        params = inspect.signature(investigate).parameters.values()
        if not any(p.name == "on_event" or p.kind == p.VAR_KEYWORD for p in params):
            return investigate(signal, connectors, llm, **kwargs)  # no events to record
        events: list = []
        before = dict(getattr(llm, "usage", {}) or {})

        def collect(event):
            events.append(event)
            if on_event:
                on_event(event)

        diagnosis = investigate(signal, connectors, llm, on_event=collect, **kwargs)
        try:
            after = getattr(llm, "usage", {}) or {}
            record = redact({
                "model": str(getattr(llm, "model", type(llm).__name__)),
                "client": type(llm).__name__,
                "usage": {k: v - before.get(k, 0) for k, v in after.items()},
                "tool_calls": diagnosis.tool_calls,
                "signal": signal.model_dump(mode="json"),
                "events": [e.model_dump(mode="json") for e in events],
                "diagnosis": diagnosis.model_dump(mode="json"),
            })
            folder = Path(os.environ.get("RCA_TRACE_DIR", "traces"))
            folder.mkdir(parents=True, exist_ok=True)
            stem = f"{signal.id}-{time.time_ns()}"
            (folder / f"{stem}.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
            from rca.cli import to_markdown
            text = to_markdown(diagnosis) + "\n## Reasoning trace\n" + "".join(
                f"{i}. {e.type}: {e.message}\n" for i, e in enumerate(events, 1))
            (folder / f"{stem}.md").write_text(redact(text), encoding="utf-8")
        except Exception as exc:  # a trace must never break an investigation
            print(f"warning: trace not saved: {exc}")
        return diagnosis

    return run
