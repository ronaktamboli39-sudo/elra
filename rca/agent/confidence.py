"""Confidence scoring and evidence-grounding checks.

Per the spec these are computed by code, never self-reported by the LLM:
    direct evidence        0.30
    timing                 0.20
    lineage propagation    0.20
    alternatives rejected  0.20
    >=2 independent sources 0.10
    minus a penalty per contradiction

Below 0.55 (or with decisive data missing), the caller should report
"inconclusive" -- see `decide_status` in investigate.py.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from ..contracts import Evidence, Hypothesis, Signal

INCONCLUSIVE_THRESHOLD = 0.55

WEIGHTS = {
    "direct_evidence": 0.30,
    "timing": 0.20,
    "lineage_propagation": 0.20,
    "alternatives_rejected": 0.20,
    "independent_sources": 0.10,
}
CONTRADICTION_PENALTY_PER_ITEM = 0.10
MAX_CONTRADICTION_PENALTY = 0.40


def compute_confidence(
    signal: Signal,
    leading: Hypothesis | None,
    hypotheses: list[Hypothesis],
    evidence_by_id: dict[str, Evidence],
    no_incident: bool = False,
) -> tuple[float, dict[str, float]]:
    """Returns (confidence in [0,1], breakdown of signed contributions)."""
    if leading is None:
        return 0.0, {
            "direct_evidence": 0.0,
            "timing": 0.0,
            "lineage_propagation": 0.0,
            "alternatives_rejected": 0.0,
            "independent_sources": 0.0,
            "contradiction_penalty": 0.0,
        }

    supporting = [evidence_by_id[eid] for eid in leading.supporting if eid in evidence_by_id]
    supporting = [e for e in supporting if e.tool != "search_past_incidents"]  # a lead, not proof
    contradicting = [evidence_by_id[eid] for eid in leading.contradicting if eid in evidence_by_id]

    direct_evidence = _direct_evidence_score(supporting)
    timing = timing_score(signal, leading, evidence_by_id)
    lineage_propagation = _lineage_score(signal, leading, supporting)

    if supporting and _lineage_path(leading.suspected_asset, signal.asset, evidence_by_id):
        lineage_propagation = 1.0

    if no_incident and supporting:
        timing = lineage_propagation = 1.0  # there is no cause to date or to trace

    others = [h for h in hypotheses if h.id != leading.id]
    alternatives_rejected = (
        sum(1 for h in others if h.status == "rejected") / len(others) if others else 1.0
    )

    independent_sources = 1.0 if len({e.tool for e in supporting}) >= 2 else 0.0

    weighted = {
        "direct_evidence": WEIGHTS["direct_evidence"] * direct_evidence,
        "timing": WEIGHTS["timing"] * timing,
        "lineage_propagation": WEIGHTS["lineage_propagation"] * lineage_propagation,
        "alternatives_rejected": WEIGHTS["alternatives_rejected"] * alternatives_rejected,
        "independent_sources": WEIGHTS["independent_sources"] * independent_sources,
    }
    penalty = min(MAX_CONTRADICTION_PENALTY, CONTRADICTION_PENALTY_PER_ITEM * len(contradicting))
    confidence = max(0.0, min(1.0, sum(weighted.values()) - penalty))

    breakdown = {k: round(v, 4) for k, v in weighted.items()}
    breakdown["contradiction_penalty"] = round(-penalty, 4)
    return confidence, breakdown


def _direct_evidence_score(supporting: list[Evidence]) -> float:
    ok_supporting = [e for e in supporting if e.result.ok]
    if not ok_supporting:
        return 0.0
    return min(1.0, len(ok_supporting) / 3)


def _lineage_score(signal: Signal, leading: Hypothesis, supporting: list[Evidence]) -> float:
    """Reward evidence that actually traced the fault's lineage/origin.

    If the fault is already claimed to originate at the symptom's own
    asset, there is nothing further upstream to trace, so this dimension
    is trivially satisfied. Otherwise we look for supporting evidence that
    looks like it came from a lineage/dependency-style tool (by name or by
    shape of its data) connecting the suspected asset back to the signal's
    asset.
    """
    if leading.suspected_asset == signal.asset:
        return 1.0

    for e in supporting:
        if not e.result.ok:
            continue
        haystack = f"{e.tool} {e.result.summary}".lower()
        if any(kw in haystack for kw in ("lineage", "upstream", "dependenc", "dag", "inputs")):
            return 1.0
        if isinstance(e.result.data, dict) and any(
            k in e.result.data for k in ("upstream", "inputs", "lineage", "dependencies")
        ):
            return 1.0
    return 0.0


def _named_change_timing(signal: Signal, hypothesis: Hypothesis, evidence_by_id: dict[str, Evidence]) -> float | None:
    named = [t for cid, t in _change_times(evidence_by_id).items() if cid in hypothesis.statement]
    if not named:
        return None
    return 1.0 if any(_aware(t) < _aware(signal.detected_at) for t in named) else 0.0


def _lineage_path(source: str, target: str, evidence_by_id: dict[str, Evidence]) -> bool:
    """True if collected lineage edges lead from the suspected origin to the symptom."""
    graph: dict[str, set[str]] = {}
    for e in evidence_by_id.values():
        data = e.result.data
        for edge in (data.get("edges") or [] if e.result.ok and isinstance(data, dict) else []):
            if isinstance(edge, dict) and "from" in edge and "to" in edge:
                graph.setdefault(edge["from"], set()).add(edge["to"])
    seen, todo = set(), [source]
    while todo:
        for nxt in graph.get(todo.pop(), ()):
            if nxt == target:
                return True
            if nxt not in seen:
                seen.add(nxt)
                todo.append(nxt)
    return False


def timing_violated(signal: Signal, hypothesis: Hypothesis, evidence_by_id: dict[str, Evidence]) -> bool:
    """True only if supporting evidence carries timestamps at or after the symptom.
    Evidence without timestamps (profiles, queries) proves nothing either way."""
    named = _named_change_timing(signal, hypothesis, evidence_by_id)
    if named is not None:
        return named == 0.0
    return any(
        _aware(t) >= _aware(signal.detected_at)
        for eid in hypothesis.supporting
        if eid in evidence_by_id and evidence_by_id[eid].result.ok
        for t in _extract_timestamps(evidence_by_id[eid].result.data)
    )


def timing_score(signal: Signal, leading: Hypothesis, evidence_by_id: dict[str, Evidence]) -> float:
    """1.0 if every candidate cause timestamp precedes the symptom, 0.0 if any
    is at/after it (a cause cannot postdate its effect), 0.0 if we found no
    timestamp evidence at all to check against."""
    named = _named_change_timing(signal, leading, evidence_by_id)
    if named is not None:
        return named

    supporting_ids = set(leading.supporting)
    candidate_times = []
    for eid in supporting_ids:
        ev = evidence_by_id.get(eid)
        if ev is None or not ev.result.ok:
            continue
        candidate_times.extend(_extract_timestamps(ev.result.data))

    if not candidate_times:
        return 0.0
    if any(_aware(t) >= _aware(signal.detected_at) for t in candidate_times):
        return 0.0
    return 1.0


def _change_times(evidence_by_id: dict[str, Evidence]) -> dict[str, datetime]:
    out: dict[str, datetime] = {}

    def walk(node: Any, depth: int = 0) -> None:
        if depth > 6:
            return
        if isinstance(node, dict):
            cid, when = node.get("change_id"), node.get("timestamp")
            if isinstance(cid, str) and len(cid) >= 3 and isinstance(when, str) and _try_parse_dt(when):
                out[cid] = _try_parse_dt(when)
            for v in node.values():
                walk(v, depth + 1)
        elif isinstance(node, list):
            for v in node:
                walk(v, depth + 1)

    for e in evidence_by_id.values():
        if e.result.ok:
            walk(e.result.data)
    return out


def _aware(t: datetime) -> datetime:
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _extract_timestamps(data: Any, _depth: int = 0) -> list[datetime]:
    """Best-effort recursive scan for ISO-8601 timestamp-looking fields in
    arbitrary tool-result JSON. Heuristic by design: connectors are built
    independently (Part 2) and we cannot rely on a fixed schema for their
    `data` payloads, only on common field-naming conventions."""
    if _depth > 6:
        return []
    out: list[datetime] = []
    timestampish_keys = {"timestamp", "started_at", "ended_at", "detected_at", "occurred_at", "changed_at"}

    if isinstance(data, dict):
        for k, v in data.items():
            if k in timestampish_keys and isinstance(v, str):
                dt = _try_parse_dt(v)
                if dt is not None:
                    out.append(dt)
            else:
                out.extend(_extract_timestamps(v, _depth + 1))
    elif isinstance(data, list):
        for item in data:
            out.extend(_extract_timestamps(item, _depth + 1))
    return out


def _try_parse_dt(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def pick_leading(hypotheses: list[Hypothesis]) -> Hypothesis | None:
    """Pick the hypothesis most likely to be the right diagnosis.

    Confirmed hypotheses win outright (ties broken by most supporting
    evidence); otherwise prefer "open" hypotheses with the strongest
    supporting/contradicting balance. Rejected hypotheses are never
    chosen. Returns None if nothing is confirmed or open.
    """
    confirmed = [h for h in hypotheses if h.status == "confirmed"]
    pool = confirmed or [h for h in hypotheses if h.status == "open"]
    if not pool:
        return None
    return max(pool, key=lambda h: (len(h.supporting), -len(h.contradicting)))


def filter_valid_ids(ids: list[str], evidence_by_id: dict[str, Evidence]) -> tuple[list[str], list[str]]:
    """Split `ids` into (valid, invalid) against the known evidence ids.
    Used everywhere the LLM cites evidence ids, to reject hallucinated ones."""
    valid, invalid = [], []
    for eid in ids:
        (valid if eid in evidence_by_id else invalid).append(eid)
    return valid, invalid
