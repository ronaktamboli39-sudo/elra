"""Past incidents: approved packages (and cfg["history_dir"]), read only."""
from __future__ import annotations

import json
import os
from pathlib import Path

from rca.contracts import ToolResult, ToolSpec
from rca.safety.redact import redact


class PastIncidents:
    name = "history"

    def __init__(self, records: list[dict]):
        self.records = records

    def tools(self):
        return [ToolSpec(name="search_past_incidents",
                         description="Earlier approved incidents. A lead to check, never proof.",
                         parameters={"type": "object", "properties": {"text": {"type": "string"}}})]

    def call(self, tool, args):
        words = str((args or {}).get("text", "")).lower().split()
        ranked = sorted(self.records, key=lambda r: -sum(w in json.dumps(r).lower() for w in words))[:5]
        return ToolResult(ok=True, summary=f"{len(ranked)} past incident(s)", data={"incidents": ranked})


def with_history(connectors: list, cfg: dict) -> list:
    records = []
    for folder in (cfg.get("history_dir"), os.environ.get("RCA_APPROVAL_DIR", "approvals")):
        for path in sorted(Path(folder).glob("*.json")) if folder else []:
            try:
                p = json.loads(path.read_text(encoding="utf-8"))
                if p.get("approval_status") == "approved":
                    records.append(redact({"id": p["package_id"], **{k: p["incident"][k] for k in
                                   ("where", "what", "why", "category")}, "fix": p["remediation"]["proposed_change"]}))
            except (ValueError, KeyError, OSError):
                continue
    return [*connectors, PastIncidents(records)] if records else connectors
