"""Pure scoring functions: no I/O, no dependence on the rest of the system."""
from __future__ import annotations

import math

BINS = [(0.0, 0.2), (0.2, 0.4), (0.4, 0.6), (0.6, 0.8), (0.8, 1.0)]


def same_location(got: str | None, want: str | None, outputs: dict[str, set[str]]) -> bool:
    """Exact asset match, or a pipeline named in place of a table it writes (and vice versa)."""
    a, b = (got or "").strip().lower(), (want or "").strip().lower()
    return bool(a) and (a == b or b in outputs.get(a, set()) or a in outputs.get(b, set()))


def score_run(truth: dict, diag: dict | None, outputs: dict[str, set[str]]) -> tuple[dict, list[str]]:
    """Return (checks, failures). A check is None when it does not apply. diag None means crash."""
    diagnosable = truth["status"] == "diagnosed"
    names = ["status"] + (["category", "location", "location_strict", "root_change"] if diagnosable else [])
    checks: dict = dict.fromkeys(["status", "category", "location", "location_strict", "root_change"])
    checks.update(dict.fromkeys(names, False))
    if diag is None:
        return checks, ["crash"]
    claimed = diag["status"] == "diagnosed"
    checks["status"] = diag["status"] == truth["status"]
    if diagnosable:
        checks["category"] = claimed and diag["category"] == truth["category"]
        checks["location"] = claimed and same_location(diag["where"], truth["where"], outputs)
        checks["location_strict"] = claimed and diag["where"] == truth["where"]
        checks["root_change"] = claimed and diag["root_change_id"] == truth["root_change_id"]
    failures = [
        f"{n}: expected {truth[key]!r}, got {diag[key]!r}"
        for n, key in (("status", "status"), ("category", "category"), ("location", "where"),
                       ("root_change", "root_change_id"))
        if checks[n] is False
    ]
    return checks, failures


def rate(values: list) -> dict:
    values = [bool(v) for v in values if v is not None]
    return {"value": sum(values) / len(values) if values else None, "count": sum(values), "n": len(values)}


def calibration(pairs: list[tuple[float, bool]]) -> dict:
    n = len(pairs)
    bins, ece = [], 0.0
    for low, high in BINS:
        group = [(c, ok) for c, ok in pairs if low <= c < high or (high == 1.0 and c == 1.0)]
        if not group:
            continue
        conf = sum(c for c, _ in group) / len(group)
        acc = sum(ok for _, ok in group) / len(group)
        ece += len(group) / n * abs(acc - conf)
        bins.append({"range": [low, high], "n": len(group), "mean_confidence": conf, "accuracy": acc})
    return {
        "n": n,
        "mean_confidence": sum(c for c, _ in pairs) / n if n else None,
        "accuracy": sum(ok for _, ok in pairs) / n if n else None,
        "brier": sum((c - ok) ** 2 for c, ok in pairs) / n if n else None,
        "ece": ece if n else None,
        "bins": bins,
    }


def _spread(values: list) -> dict:
    values = [v for v in values if v is not None]
    return {"mean": sum(values) / len(values) if values else None, "max": max(values, default=None)}


def summarise(records: list[dict]) -> dict:
    answered = [r for r in records if r["got"] is not None]
    confident = [(r["got"]["confidence"], r["passed"]) for r in answered
                 if math.isfinite(r["got"]["confidence"]) and 0 <= r["got"]["confidence"] <= 1]
    detected = [r["detect"] for r in records]
    return {
        "runs": len(records),
        "crashes": len(records) - len(answered),
        "fully_correct": rate([r["passed"] for r in records]),
        **{f"{name}_accuracy": rate([r["checks"][name] for r in records])
           for name in ("status", "category", "location", "location_strict", "root_change")},
        # Healthy worlds where the agent claimed an incident (crashed runs are counted in crashes).
        "false_positive_rate": rate([r["got"]["status"] == "diagnosed" for r in answered
                                     if r["expected"]["status"] == "no_incident"]),
        "overclaim_rate": rate([r["got"]["status"] == "diagnosed" for r in answered
                                if r["expected"]["status"] == "inconclusive"]),
        "calibration": calibration(confident),
        "tool_calls": _spread([r["got"]["tool_calls"] for r in answered]),
        "duration_seconds": _spread([r["duration_seconds"] for r in records]),
        "detect": {
            "recall": rate([d["hit"] for d in detected]),
            "false_positive_rate": rate([d["false_positive"] for d in detected]),
            "crashes": sum(d["error"] is not None for d in detected),
            "signals_per_world": _spread([d["n_signals"] for d in detected])["mean"],
        },
    }
