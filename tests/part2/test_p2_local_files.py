"""Local tools that need only files (no DuckDB)."""
import json

from rca.connectors import build_connectors

NOW = "2026-01-15T12:00:00Z"


def make(tmp_path):
    def lines(name, rows):
        (tmp_path / name).write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json\n")

    lines("pipeline_runs.jsonl", [{"run_id": "r1", "pipeline": "load", "status": "failed",
                                   "started_at": "2026-01-15T01:00:00Z", "inputs": ["table:raw.a"],
                                   "outputs": ["table:staging.a"], "error": "x"}])
    lines("logs.jsonl", [{"timestamp": "2026-01-15T01:00:00Z", "severity": "ERROR", "service": "s",
                          "message": "bad token=abcdef123", "fields": {}}])
    lines("changes.jsonl", [{"change_id": "c1", "timestamp": "2026-01-14T01:00:00Z", "type": "commit",
                             "author": "a@b.com", "summary": "edit", "assets": [], "files": [], "diff": "-a\n+b"},
                            {"change_id": "future", "timestamp": "2026-02-01T00:00:00Z", "type": "commit"}])
    (tmp_path / "code").mkdir()
    (tmp_path / "code" / "load.sql").write_text("SELECT amount\nFROM raw.a\n")
    (tmp_path / "ground_truth.json").write_text('{"secret_answer": "amount"}')
    cfg = {"mode": "local", "now": NOW, "local": {"world_dir": str(tmp_path)}}
    return {t.name: c for c in build_connectors(cfg) for t in c.tools()}


def call(tools, name, **args):
    return tools[name].call(name, args)


def test_ops_and_changes(tmp_path):
    t = make(tmp_path)
    assert call(t, "pipeline_runs").data["runs"][0]["run_id"] == "r1"
    assert call(t, "get_lineage", asset="table:raw.a").data["downstream"] == ["pipeline:load", "table:staging.a"]
    assert "abcdef123" not in str(call(t, "search_logs").data)
    changes = call(t, "list_changes").data["changes"]
    assert [c["change_id"] for c in changes] == ["c1"] and changes[0]["author"] == "[EMAIL]"
    assert call(t, "get_diff", change_id="c1").data["diff"] == "-a\n+b"
    assert not call(t, "get_diff", change_id="future").ok
    assert call(t, "search_code", text="AMOUNT").data["matches"][0]["line"] == 1
    assert call(t, "read_code", path="code/load.sql").ok


def test_ground_truth_unreachable(tmp_path):
    t = make(tmp_path)
    for path in ["../ground_truth.json", "ground_truth.json", str(tmp_path / "ground_truth.json")]:
        assert not call(t, "read_code", path=path).ok
    assert call(t, "search_code", text="secret_answer").data["matches"] == []


def test_unique_tool_names(tmp_path):
    cfg = {"mode": "local", "now": NOW, "local": {"world_dir": str(tmp_path)}}
    names = [s.name for c in build_connectors(cfg) for s in c.tools()]
    assert len(names) == len(set(names)) == 13
