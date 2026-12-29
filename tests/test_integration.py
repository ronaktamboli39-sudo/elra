"""Real world, connectors, detector and agent together; only the model is scripted."""
import json

import sim
from rca import cli
from rca.agent import investigate
from rca.contracts import load_config
from rca.llm.base import BaseJSONLLMClient


class Scripted(BaseJSONLLMClient):
    """Speaks the provider wire format: tool arguments arrive as JSON strings."""

    def __init__(self, change_id):
        self.change_id = change_id

    def _call_once(self, system, user, schema):
        props = schema["properties"]
        if "calls" in props:
            out = {"calls": [{"tool": t, "args": "{}", "reason": "map"} for t in ("get_lineage", "list_changes")]}
        elif "hypotheses" in props:
            out = {"hypotheses": [
                {"category": c, "statement": c, "suspected_asset": "table:raw.orders", "is_null_hypothesis": i == 3}
                for i, c in enumerate(("schema_change", "code_change", "business_change", "unknown"))]}
        elif "done" in props:
            done = "tool=get_diff" in user
            out = {"done": done, "tool": "" if done else "get_diff",
                   "args": json.dumps({"change_id": self.change_id}), "reason": "r", "target_hypothesis_ids": ["H1"]}
        elif "updates" in props:
            out = {"updates": [{"id": "H1", "status": "confirmed", "supporting_add": ["E1", "E2", "E6"],
                                "contradicting_add": [], "note": ""}]}
        elif "attempt_falsification" in props:
            out = {"attempt_falsification": False, "tool": "", "args": "{}", "reason": ""}
        else:
            out = {"what": "w", "why": "y", "root_change_id": self.change_id, "suggested_fix": "f",
                   "missing_information": []}
        return json.dumps(out)


def test_detect_then_investigate(tmp_path):
    cfg = load_config(sim.generate_world("d_02", tmp_path, seed=0))
    truth = json.loads((tmp_path / "ground_truth.json").read_text())
    connectors = cli.connect(cfg)
    signals = cli.detect_signals(connectors, cfg)
    assert signals

    result = investigate(signals[0], cli.connect(cfg), Scripted(truth["root_change_id"]))

    tools = [e.tool for e in result.evidence]
    assert tools[:6] == ["upstream_health", "get_lineage", "list_changes", "pipeline_runs", "search_logs", "api_status"]
    assert tools[6:] and set(tools[6:]) == {"get_diff"}  # candidate diffs are collected by code
    assert all(e.result.ok for e in result.evidence)
    assert result.root_change_id == truth["root_change_id"]
    assert result.status == "diagnosed"
    assert cli.to_markdown(result)
