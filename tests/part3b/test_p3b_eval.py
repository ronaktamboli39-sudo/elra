"""Scorer and runner tests with fake agent, connectors and detector."""
import json
import sys
import types
from pathlib import Path

import pytest

import sim
from evals.run import Deps, evaluate, main, to_markdown
from evals.score import calibration, same_location, score_run
from rca.contracts import Diagnosis, Signal

IDS = sim.list_scenarios("holdout")


def diagnosis(signal, status="diagnosed", category="code_change", where="table:raw.x", root=None, conf=0.9):
    return Diagnosis(signal_id=signal.id, status=status, what="w", where=where, why="y", category=category,
                     root_change_id=root, confidence=conf, confidence_breakdown={}, evidence=[], hypotheses=[],
                     suggested_fix="f", tool_calls=4, duration_seconds=1.0)


class Fakes:
    """behaviour: oracle | liar | crash. The test harness keeps truth; the fake agent gets it by signal id."""

    def __init__(self, behaviour):
        self.behaviour, self.truths, self.worlds, self.llm_configs = behaviour, {}, [], []
        self.real_generate = sim.generate_world

    def generate(self, sid, out, seed):
        path = self.real_generate(sid, out, seed)
        truth = json.loads((path.parent / "ground_truth.json").read_text())
        self.truths[truth["signal"]["id"]] = truth
        return path

    def connectors(self, cfg):
        world = Path(cfg["local"]["world_dir"])
        assert not list(world.rglob("ground_truth.json")), "agent could see ground truth"
        assert not any(i in str(world) for i in IDS)
        self.worlds.append(world)
        return []

    def llm(self, cfg):
        self.llm_configs.append(cfg)
        return object()

    def investigate(self, signal, connectors, llm):
        assert isinstance(signal, Signal)
        truth = self.truths[signal.id]
        if self.behaviour == "crash":
            raise RuntimeError("boom")
        if self.behaviour == "liar":
            return diagnosis(signal)
        return diagnosis(signal, truth["status"], truth["category"], truth["where"], truth["root_change_id"])

    def detect(self, connectors, cfg):
        if self.behaviour == "crash":
            raise ValueError("detector boom")
        if self.behaviour == "liar":
            return [Signal(id="s", detected_at=cfg["now"], asset="table:raw.x", metric="m", description="d")]
        return [Signal.model_validate(t["signal"]) for t in self.truths.values()
                if t["status"] != "no_incident" and t["signal"]["detected_at"] == cfg["now"]]

    def deps(self):
        return Deps(sim.list_scenarios, self.generate, self.connectors, self.llm, self.investigate, self.detect)


def test_location_equivalence():
    outputs = {"pipeline:p": {"table:a.b"}}
    assert same_location("pipeline:p", "table:a.b", outputs)
    assert same_location("table:a.b", "pipeline:p", outputs)
    assert not same_location("pipeline:q", "table:a.b", outputs)
    assert not same_location("", "", outputs)


def test_right_answer_without_claiming_it_scores_nothing():
    truth = {"status": "diagnosed", "category": "code_change", "where": "table:a.b", "root_change_id": "c"}
    got = {"status": "inconclusive", "category": "code_change", "where": "table:a.b", "root_change_id": "c"}
    checks, failures = score_run(truth, got, {})
    assert not any(checks.values()) and len(failures) == 4


def test_calibration_numbers():
    c = calibration([(1.0, True), (0.9, False)])
    assert c["accuracy"] == 0.5 and c["brier"] == pytest.approx(0.405) and c["ece"] == pytest.approx(0.45)
    assert calibration([])["ece"] is None


def test_oracle_scores_perfectly():
    fakes = Fakes("oracle")
    s = evaluate("holdout", 1, "anthropic", "some-model", fakes.deps())["summary"]
    assert s["runs"] == 6 and s["crashes"] == 0
    assert s["fully_correct"]["value"] == 1 and s["root_change_accuracy"]["n"] == 4
    assert s["false_positive_rate"] == {"value": 0.0, "count": 0, "n": 1}
    assert s["detect"]["recall"]["value"] == 1 and s["detect"]["false_positive_rate"]["value"] == 0
    assert fakes.llm_configs[0]["llm"] == {"provider": "anthropic", "model": "some-model"}
    assert fakes.llm_configs[0]["provider"] == "anthropic"
    assert not any(w.exists() for w in fakes.worlds)


def test_wrong_agent():
    report = evaluate("holdout", 1, deps=Fakes("liar").deps())
    s = report["summary"]
    assert s["fully_correct"]["value"] == 0 and s["location_accuracy"]["value"] == 0
    assert s["false_positive_rate"]["value"] == 1 and s["overclaim_rate"]["value"] == 1
    assert s["detect"]["false_positive_rate"]["value"] == 1 and s["detect"]["recall"]["value"] == 0
    assert "## Failures" in to_markdown(report) and "h_heron seed 0 (agent)" in to_markdown(report)


def test_crashes_count_as_failures():
    report = evaluate("holdout", 1, deps=Fakes("crash").deps())
    s = report["summary"]
    assert s["crashes"] == 6 and s["status_accuracy"] == {"value": 0.0, "count": 0, "n": 6}
    assert s["detect"]["crashes"] == 6 and s["detect"]["recall"]["value"] == 0
    assert all("boom" in r["error"] for r in report["runs"])


def test_cli_uses_contract_imports(tmp_path, monkeypatch):
    fakes = Fakes("oracle")
    for name, attr, fn in (("agent", "investigate", fakes.investigate), ("llm", "build_llm", fakes.llm),
                           ("connectors", "build_connectors", fakes.connectors), ("detect", "detect", fakes.detect)):
        module = types.ModuleType(f"rca.{name}")
        setattr(module, attr, fn)
        monkeypatch.setitem(sys.modules, f"rca.{name}", module)
    monkeypatch.setattr(sim, "generate_world", fakes.generate)
    assert main(["--split", "holdout", "--seeds", "1", "--out", str(tmp_path)]) == 0
    assert json.loads((tmp_path / "holdout.json").read_text())["summary"]["fully_correct"]["value"] == 1
    assert (tmp_path / "holdout.md").read_text().rstrip().endswith("None.")
