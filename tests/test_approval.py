import json

import pytest

from rca import approval, submit
from tests.test_integration import Scripted


class Counting(Scripted):
    def _call_once(self, system, user, schema):
        self._record(10, 5)
        if "rollback" in schema["properties"]:
            return json.dumps({"proposed_change": "revert", "risks": ["r"], "impact": "i",
                               "validation_steps": ["v"], "rollback": ["b"]})
        return super()._call_once(system, user, schema)


def test_submission_artefacts_and_human_gate(tmp_path, monkeypatch):
    import sim
    world = sim.generate_world("d_02", tmp_path / "w", seed=0)
    change = json.loads((world.parent / "ground_truth.json").read_text())["root_change_id"]
    monkeypatch.setattr("rca.llm.build_llm", lambda c: Counting(change))
    monkeypatch.setenv("GEMINI_API_KEY", "test-only")
    out = tmp_path / "submission"
    assert submit.main(["d_02"], out) == 0
    assert list((out / "traces").glob("*.json")) and (out / "USAGE_TOTALS.md").is_file()
    package = next((out / "approvals").glob("*.json"))
    data = json.loads(package.read_text())
    assert data["approval_status"] == "pending_human_approval" and data["cited_evidence"]
    assert data["remediation"]["rollback"] == ["b"]
    with pytest.raises(ValueError):
        approval.decide(package, "approve", "  ")
    assert approval.decide(package, "send_back", "Asha", "check again")["approval_status"] == "sent_back"
    assert "sent_back" in package.with_suffix(".md").read_text()


def test_submit_refuses_without_a_key(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert submit.main([], tmp_path) == 1
    assert not list(tmp_path.iterdir())
