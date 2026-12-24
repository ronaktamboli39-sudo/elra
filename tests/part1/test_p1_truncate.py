from rca.agent.investigate import MAX_TOOL_RESULT_CHARS, _truncate_result
from rca.contracts import ToolResult


def test_large_results_keep_the_newest_entries():
    runs = [{"run_id": f"run_{i:04d}", "started_at": f"2026-01-01T{i // 60:02d}:{i % 60:02d}:00Z", "note": "x" * 80}
            for i in range(200)]
    for ordered in (runs, runs[::-1]):
        out = _truncate_result(ToolResult(ok=True, summary="s", data={"runs": list(ordered)}))
        kept = [r["run_id"] for r in out.data["runs"]]
        assert "run_0199" in kept and "run_0000" not in kept
        assert len(str(out.data)) <= MAX_TOOL_RESULT_CHARS + 500
