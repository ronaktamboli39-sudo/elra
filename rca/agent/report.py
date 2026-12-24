"""Severity and timeline are computed by code from collected evidence, never written by the LLM."""
from __future__ import annotations

from ..contracts import CausalStep, Evidence, Signal, TimelineEvent


def _walk(node, depth=0):
    if depth > 7:
        return
    if isinstance(node, dict):
        yield node
        for v in node.values():
            yield from _walk(v, depth + 1)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v, depth + 1)


def build_timeline(signal: Signal, evidence: list[Evidence], limit: int = 25) -> list[TimelineEvent]:
    changes, others, seen = [], [], set()
    for e in evidence:
        if not e.result.ok:
            continue
        for r in _walk(e.result.data):
            when = r.get("timestamp") or r.get("ended_at") or r.get("started_at")
            if not isinstance(when, str):
                continue
            bucket, key, text = others, None, None
            if r.get("change_id"):
                bucket, key = changes, r["change_id"]
                text = f"{r.get('type', 'change')} {r['change_id']}: {r.get('summary', '')}"
            elif r.get("run_id") and r.get("status") not in (None, "success"):
                key = r["run_id"]
                text = f"run {r['run_id']} of {r.get('pipeline', '?')} {r['status']}: {r.get('error') or ''}"
            elif str(r.get("severity", "")).upper() in ("ERROR", "CRITICAL") and r.get("message"):
                key = (r.get("service"), r["message"])  # first occurrence only
                text = f"{r['severity']} in {r.get('service', '?')}: {r['message']}"
            elif isinstance(r.get("status_code"), int) and r["status_code"] >= 400:
                key = (r.get("endpoint"), r["status_code"])
                text = f"API {r.get('endpoint', '?')} returned {r['status_code']}"
            if text and key not in seen:
                seen.add(key)
                bucket.append(TimelineEvent(time=when, event=text[:200], evidence_id=e.id))
    events = (changes + sorted(others, key=lambda t: t.time))[: limit - 1]
    events.append(TimelineEvent(time=signal.detected_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
                                event=f"signal detected: {signal.description}"[:200], evidence_id=""))
    return sorted(events, key=lambda t: t.time)


def downstream_of(asset: str, evidence: list[Evidence]) -> set[str]:
    graph: dict[str, set[str]] = {}
    for e in evidence:
        for r in _walk(e.result.data if e.result.ok else None):
            if isinstance(r.get("from"), str) and isinstance(r.get("to"), str):
                graph.setdefault(r["from"], set()).add(r["to"])
    seen, todo = set(), [asset]
    while todo:
        for n in graph.get(todo.pop(), ()):
            if n not in seen and n != asset:
                seen.add(n)
                todo.append(n)
    return seen


def severity_of(signal: Signal, status: str, where: str, evidence: list[Evidence]) -> tuple[str, str]:
    if status == "no_incident":
        return "none", "judged a false alarm"
    deviation = None
    if signal.observed is not None and signal.expected:
        deviation = abs(signal.observed - signal.expected) / abs(signal.expected)
    reach = len({a for a in downstream_of(where, evidence) if a.startswith("table:")})
    size = "unknown size" if deviation is None else f"{deviation:.0%} deviation"
    reason = f"{size}; {reach} downstream table(s) exposed"
    if deviation is not None and deviation >= 0.5 and reach:
        level = "critical"
    elif (deviation or 0) >= 0.25 or reach >= 3:
        level = "high"
    elif (deviation or 0) >= 0.1 or reach or deviation is None:
        level = "medium"
    else:
        level = "low"
    return level, reason


def grounded_chain(steps: list, evidence: list[Evidence], statement: str, supporting: list[str]) -> list[CausalStep]:
    """Keep only steps that cite evidence which was really retrieved."""
    valid = {e.id for e in evidence if e.result.ok}
    out = []
    for s in steps or []:
        ids = [i for i in dict.fromkeys(s.get("evidence_ids") or []) if i in valid]
        if ids and s.get("step"):
            out.append(CausalStep(step=s["step"], evidence_ids=ids))
    ids = [i for i in supporting if i in valid]
    if not out and statement and ids:
        out.append(CausalStep(step=statement, evidence_ids=ids))
    return out
