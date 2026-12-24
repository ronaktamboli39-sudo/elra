"""Rules that decide whether an answer is reported."""
from datetime import datetime, timezone

from rca.agent.confidence import timing_violated
from rca.agent.investigate import _decide_status
from rca.contracts import Category, Evidence, Hypothesis, Signal, ToolResult

SIGNAL = Signal(id="s", detected_at="2026-01-15T12:00:00Z", asset="table:a.b", metric="m", description="d")


def _hypothesis(status, supporting=()):
    return Hypothesis(id="H1", category=Category.CODE_CHANGE, statement="s", suspected_asset="table:a.b",
                      status=status, supporting=list(supporting))


def _evidence(data):
    return {"E1": Evidence(id="E1", tool="t", args={}, result=ToolResult(ok=True, summary="", data=data),
                           collected_at=datetime.now(timezone.utc))}


def test_unconfirmed_hypothesis_is_never_an_answer():
    h = _hypothesis("open")
    assert _decide_status(h, [h], set(), 0.9)[0] == "inconclusive"
    h.status = "confirmed"
    assert _decide_status(h, [h], set(), 0.9)[0] == "diagnosed"


def test_evidence_without_timestamps_is_not_a_timing_violation():
    h = _hypothesis("confirmed", ["E1"])
    assert not timing_violated(SIGNAL, h, _evidence({"rows": 3}))
    assert timing_violated(SIGNAL, h, _evidence({"timestamp": "2026-01-16T00:00:00Z"}))
