from datetime import datetime, timezone

import pytest

from rca.agent.confidence import (
    compute_confidence,
    filter_valid_ids,
    pick_leading,
    timing_score,
)
from rca.contracts import Category, Evidence, Hypothesis, Signal, ToolResult


def _signal(detected_at="2026-01-15T12:00:00Z") -> Signal:
    return Signal(
        id="S1",
        detected_at=detected_at,
        asset="table:analytics.orders_daily",
        metric="row_count",
        observed=10.0,
        expected=1000.0,
        description="row count dropped",
    )


def _evidence(eid, tool, ok=True, data=None, summary="ok") -> Evidence:
    return Evidence(
        id=eid,
        tool=tool,
        args={},
        result=ToolResult(ok=ok, summary=summary, data=data),
        collected_at=datetime.now(timezone.utc),
    )


def _hyp(hid, supporting=(), contradicting=(), status="open", asset="table:analytics.orders_daily") -> Hypothesis:
    return Hypothesis(
        id=hid,
        category=Category.SCHEMA_CHANGE,
        statement="stmt",
        suspected_asset=asset,
        supporting=list(supporting),
        contradicting=list(contradicting),
        status=status,
    )


def test_pick_leading_prefers_confirmed_over_open():
    h1 = _hyp("H1", supporting=["E1"], status="open")
    h2 = _hyp("H2", supporting=[], status="confirmed")
    assert pick_leading([h1, h2]).id == "H2"


def test_pick_leading_breaks_ties_by_supporting_count():
    h1 = _hyp("H1", supporting=["E1"], status="open")
    h2 = _hyp("H2", supporting=["E1", "E2"], status="open")
    assert pick_leading([h1, h2]).id == "H2"


def test_pick_leading_none_when_nothing_confirmed_or_open():
    h1 = _hyp("H1", status="untested")
    h2 = _hyp("H2", status="rejected")
    assert pick_leading([h1, h2]) is None


def test_filter_valid_ids_splits_hallucinated_ones():
    evidence_by_id = {"E1": _evidence("E1", "tool_a")}
    valid, invalid = filter_valid_ids(["E1", "E99"], evidence_by_id)
    assert valid == ["E1"]
    assert invalid == ["E99"]


def test_timing_score_zero_with_no_timestamp_evidence():
    signal = _signal()
    h = _hyp("H1", supporting=["E1"])
    evidence_by_id = {"E1": _evidence("E1", "t", data={"nothing": "here"})}
    assert timing_score(signal, h, evidence_by_id) == 0.0


def test_timing_score_one_when_cause_precedes_symptom():
    signal = _signal()
    h = _hyp("H1", supporting=["E1"])
    evidence_by_id = {
        "E1": _evidence("E1", "t", data={"change_id": "C1", "timestamp": "2026-01-14T09:00:00Z"})
    }
    assert timing_score(signal, h, evidence_by_id) == 1.0


def test_timing_score_zero_when_cause_postdates_symptom():
    signal = _signal()
    h = _hyp("H1", supporting=["E1"])
    evidence_by_id = {
        "E1": _evidence("E1", "t", data={"change_id": "C1", "timestamp": "2026-01-15T13:00:00Z"})
    }
    assert timing_score(signal, h, evidence_by_id) == 0.0


def test_compute_confidence_none_leading_is_zero():
    signal = _signal()
    confidence, breakdown = compute_confidence(signal, None, [], {})
    assert confidence == 0.0
    assert all(v == 0.0 for v in breakdown.values())


def test_compute_confidence_strong_case_is_high():
    signal = _signal()
    evidence_by_id = {
        "E1": _evidence("E1", "list_recent_changes", data={"change_id": "C1", "timestamp": "2026-01-14T09:00:00Z"}),
        "E2": _evidence("E2", "get_schema_diff", data={"change_id": "C1", "diff": "dropped a column"}),
    }
    leading = _hyp("H1", supporting=["E1", "E2"], status="confirmed")
    rejected_others = [_hyp("H2", status="rejected"), _hyp("H3", status="rejected"), _hyp("H4", status="rejected")]
    confidence, breakdown = compute_confidence(signal, leading, [leading, *rejected_others], evidence_by_id)
    assert confidence > 0.8
    assert breakdown["contradiction_penalty"] == 0.0


def test_compute_confidence_penalizes_contradictions():
    signal = _signal()
    evidence_by_id = {
        "E1": _evidence("E1", "tool_a", data={"timestamp": "2026-01-14T09:00:00Z"}),
        "E2": _evidence("E2", "tool_b", data={"note": "contradicts it"}),
    }
    leading = _hyp("H1", supporting=["E1"], contradicting=["E2"], status="open")
    with_contradiction, _ = compute_confidence(signal, leading, [leading], evidence_by_id)

    leading_no_contra = _hyp("H1", supporting=["E1"], contradicting=[], status="open")
    without_contradiction, _ = compute_confidence(signal, leading_no_contra, [leading_no_contra], evidence_by_id)

    assert with_contradiction < without_contradiction


def test_compute_confidence_zero_direct_evidence_when_nothing_supports():
    signal = _signal()
    leading = _hyp("H1", supporting=[], status="confirmed")
    confidence, breakdown = compute_confidence(signal, leading, [leading], {})
    # No supporting evidence at all should cap this well below the inconclusive threshold,
    # no matter what status the hypothesis was given.
    assert breakdown["direct_evidence"] == 0.0
    assert confidence < 0.55
