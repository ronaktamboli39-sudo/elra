"""Business impact and SLA come from config (cfg["assets"]), never from names in code."""
from __future__ import annotations

from datetime import datetime

from rca.agent.report import _walk, downstream_of

_RANK = ["none", "low", "medium", "high", "critical"]


def add_business_context(d, signal, connectors, cfg) -> None:
    assets = cfg.get("assets") or {}
    if d.status == "no_incident" or not assets:
        return
    exposed = {d.where, signal.asset, *downstream_of(d.where, d.evidence)}
    runs = []
    for c in connectors:
        if any(t.name == "pipeline_runs" for t in c.tools()):
            result = c.call("pipeline_runs", {})
            runs = [r for r in _walk(result.data) if r.get("status") == "success"] if result.ok else []
    notes, level = [], d.severity
    for asset in sorted(exposed & set(assets)):
        meta = assets[asset]
        impact = meta.get("business_impact")
        if impact in _RANK:
            notes.append(f"{asset} business impact {impact}")
            level = max(level, impact, key=_RANK.index)
        done = [r["ended_at"] for r in runs if asset in (r.get("outputs") or []) and r.get("ended_at")]
        if meta.get("sla_hours") and done:
            last = datetime.fromisoformat(max(done).replace("Z", "+00:00"))
            late = (signal.detected_at - last).total_seconds() / 3600
            if late > meta["sla_hours"]:
                notes.append(f"SLA breached on {asset}: {late:.0f}h since last success, limit {meta['sla_hours']}h")
                level = max(level, "high", key=_RANK.index)
    if notes:
        d.severity, d.severity_reason = level, "; ".join([d.severity_reason, *notes])
