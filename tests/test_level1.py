from datetime import datetime, timezone

from rca.agent.report import build_timeline, grounded_chain, severity_of
from rca.contracts import Evidence, Signal, ToolResult
from rca.safety.redact import redact
from rca.usage import totals

NOW = datetime(2026, 3, 10, tzinfo=timezone.utc)
SIGNAL = Signal(id="s", detected_at=NOW, asset="table:a.c", metric="m", observed=40, expected=100, description="drop")


def ev(data, ok=True, i="E1"):
    return Evidence(id=i, tool="t", args={}, collected_at=NOW, result=ToolResult(ok=ok, summary="", data=data))


def test_timeline_is_ordered_and_cites_evidence():
    data = [{"change_id": "c1", "type": "commit", "summary": "x", "timestamp": "2026-03-09T01:00:00Z"},
            {"run_id": "r1", "pipeline": "p", "status": "failed", "started_at": "2026-03-08T01:00:00Z"}]
    out = build_timeline(SIGNAL, [ev(data)])
    assert [t.evidence_id for t in out] == ["E1", "E1", ""]
    assert "r1" in out[0].event and "c1" in out[1].event


def test_chain_drops_invented_citations():
    steps = [{"step": "real", "evidence_ids": ["E1", "E9"]}, {"step": "invented", "evidence_ids": ["E9"]}]
    out = grounded_chain(steps, [ev({})], "", [])
    assert [(c.step, c.evidence_ids) for c in out] == [("real", ["E1"])]


def test_severity():
    edges = {"edges": [{"from": "table:a.b", "to": "table:a.c"}]}
    assert severity_of(SIGNAL, "diagnosed", "table:a.b", [ev(edges)])[0] == "critical"
    assert severity_of(SIGNAL, "no_incident", "table:a.b", [])[0] == "none"


def test_personal_data_is_masked_but_operational_values_survive():
    out = redact({"note": "call +91 98765 43210 or 9876543210", "customer_name": "Asha", "phone": 9876543210,
                  "t": "2026-03-10T08:30:00+05:30", "run_id": "run-20260310-0001", "v": "revenue 1738.23"})
    assert "98765" not in out["note"] and out["customer_name"] == out["phone"] == "[PII]"
    assert out["t"].startswith("2026-03-10T08:30") and out["run_id"] == "run-20260310-0001"
    assert out["v"] == "revenue 1738.23"


def test_trace_and_usage(tmp_path, monkeypatch):
    import sim
    from rca import cli
    from rca.contracts import load_config
    from tests.test_integration import Scripted

    monkeypatch.setenv("RCA_TRACE_DIR", str(tmp_path / "traces"))
    cfg = load_config(sim.generate_world("d_02", tmp_path / "w", seed=0))
    truth = (tmp_path / "w" / "ground_truth.json").read_text()
    llm = Scripted(__import__("json").loads(truth)["root_change_id"])
    monkeypatch.setattr("rca.llm.build_llm", lambda c: llm)
    signal = cli.detect_signals(cli.connect(cfg), cfg)[0]
    d = cli.diagnose(signal, cli.connect(cfg), cfg)
    assert d.severity != "none" and d.causal_chain and d.timeline
    assert list((tmp_path / "traces").glob("*.md"))
    assert totals(tmp_path / "traces")["Scripted"]["tool_calls"] == d.tool_calls
    assert "## Causal chain" in cli.to_markdown(d)
