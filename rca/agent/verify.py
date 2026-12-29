"""Checks on a blamed change that do not depend on anything the model says.

They cannot prove causation. They reject causes that are impossible (wrong time or wrong part of
the pipeline) and lower confidence when other changes fit just as well.
"""
from __future__ import annotations

import json
import re
from datetime import date, timedelta

from ..contracts import Evidence, Signal
from .report import _walk

LOOKBACK_DAYS = 14
_CANNOT_ALTER_DATA = re.compile(r"(^|/)(docs?|dashboards?)/|\.(md|txt|rst)$", re.I)


def onset(signal: Signal, evidence: list[Evidence]) -> date | None:
    days = re.findall(r"\bon (\d{4}-\d\d-\d\d)", signal.description)
    for e in evidence:
        if e.tool == "upstream_health" and e.result.ok:
            days += [f["since"] for f in (e.result.data or {}).get("findings", []) if f.get("since")]
    return min(map(date.fromisoformat, days)) if days else None


def upstream_of(asset: str, evidence: list[Evidence]) -> set[str]:
    parents: dict[str, set[str]] = {}
    for e in evidence:
        for r in _walk(e.result.data if e.result.ok else None):
            if isinstance(r.get("from"), str) and isinstance(r.get("to"), str):
                parents.setdefault(r["to"], set()).add(r["from"])
    seen, todo = {asset}, [asset]
    while todo:
        for p in parents.get(todo.pop(), ()):
            if p not in seen:
                seen.add(p)
                todo.append(p)
    return seen if len(seen) > 1 else set()


def check_change(signal: Signal, evidence: list[Evidence], change_id: str, real_world: bool = False) -> tuple[list[str], list[str], bool]:
    """Returns (reasons it cannot be the cause, other changes that also fit, whether its diff was read)."""
    changes = {r["change_id"]: r for e in evidence if e.result.ok for r in _walk(e.result.data)
               if r.get("change_id") and r.get("timestamp")}
    # The signal may group several related tables; a cause upstream of any of them is in scope.
    mentioned = {signal.asset, *re.findall(r"table:\w+\.\w+", signal.description)}
    start = onset(signal, evidence)
    scope = set().union(*(upstream_of(a, evidence) for a in mentioned))
    names = {a.split(":", 1)[1].split(".")[-1] for a in scope}

    def problems(c: dict) -> list[str]:
        out, when = [], date.fromisoformat(str(c["timestamp"])[:10])
        if start and when > start:
            out.append(f"it was made on {when}, after the problem began on {start}")
        if start and when < start - timedelta(days=LOOKBACK_DAYS):
            out.append(f"it was made more than {LOOKBACK_DAYS} days before the problem began")
        files = c.get("files") or []
        if files and all(_CANNOT_ALTER_DATA.search(f) for f in files):
            out.append("it only changes documentation or dashboards")
        # A real-world cause (a campaign, a price) need not follow the data lineage.
        if scope and not real_world:
            assets = set(c.get("assets") or [])
            text = json.dumps([c.get("files"), c.get("diff"), c.get("summary")])
            if not (assets & scope if assets else any(n in text for n in names)):
                out.append(f"nothing shows it touches anything upstream of {signal.asset}")
        return out

    if change_id not in changes:
        return [f"change {change_id} is not in the retrieved change history"], [], False
    read = any(e.tool == "get_diff" and e.result.ok and change_id in json.dumps(e.args) for e in evidence)
    rivals = [cid for cid, c in changes.items() if cid != change_id and not problems(c)]
    return problems(changes[change_id]), rivals, read


def candidate_changes(signal: Signal, evidence: list[Evidence], limit: int = 4) -> list[str]:
    """Changes that fit the timing and scope, newest first. Their diffs are read before the model chooses."""
    changes = {r["change_id"]: str(r["timestamp"]) for e in evidence if e.result.ok for r in _walk(e.result.data)
               if r.get("change_id") and r.get("timestamp")}
    ordered = sorted(changes, key=changes.get, reverse=True)
    fits = [c for c in ordered if not check_change(signal, evidence, c)[0]]
    # Then changes outside the lineage: a real-world cause need not follow it.
    fits += [c for c in ordered if c not in fits and not check_change(signal, evidence, c, real_world=True)[0]]
    return fits[:limit]
