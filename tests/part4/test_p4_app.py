import importlib.util, json, sys, types
from datetime import datetime, timezone
from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from rca import cli
from rca.contracts import *  # noqa


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    def investigate(signal, connectors, llm, on_event=None, max_tool_calls=30):
        on_event(AgentEvent(type="step", message="looking"))
        ev = Evidence(id="E1", tool="t", args={}, result=ToolResult(ok=True, summary="nulls found"),
                      collected_at=datetime.now(timezone.utc))
        return Diagnosis(signal_id=signal.id, status="diagnosed", what="w", where=signal.asset,
                         why="y", category=Category.DATA_QUALITY, confidence=0.8,
                         confidence_breakdown={"evidence": 0.8}, evidence=[ev],
                         hypotheses=[Hypothesis(id="H1", category=Category.CODE_CHANGE, statement="s",
                                                suspected_asset="a", status="rejected")],
                         suggested_fix="f", tool_calls=1, duration_seconds=0.1)
    sig = Signal(id="s1", detected_at=datetime.now(timezone.utc), asset="table:a.b",
                 metric="m", description="drop")
    for name, attrs in {"rca.agent": {"investigate": investigate},
                        "rca.llm": {"build_llm": lambda c: None},
                        "rca.connectors": {"build_connectors": lambda c: []},
                        "rca.detect": {"detect": lambda c, k: [sig]}}.items():
        mod = types.ModuleType(name)
        mod.__dict__.update(attrs)
        monkeypatch.setitem(sys.modules, name, mod)
    path = tmp_path / "config.yaml"
    path.write_text('mode: local\nnow: "2026-01-15T12:00:00Z"\n')
    return str(path)


def test_detect(cfg, capsys):
    assert cli.main(["detect", "--config", cfg, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["id"] == "s1"


def test_free_text(cfg, capsys):
    assert cli.main(["investigate", "--config", cfg, "--signal", "x", "--asset", "table:a.c", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["where"] == "table:a.c"


def test_asset_needs_signal(cfg):
    with pytest.raises(SystemExit):
        cli.main(["investigate", "--config", cfg, "--asset", "x"])


def test_bad_config(cfg):
    assert cli.main(["detect", "--config", cfg + ".missing"]) == 1


def test_app(cfg):
    from streamlit.testing.v1 import AppTest
    at = AppTest.from_file(str(ROOT / "ui" / "app.py"), default_timeout=30).run()
    at.sidebar.text_input[0].set_value(cfg).run()
    at.text_area[0].set_value("revenue dropped").run()
    next(b for b in at.button if b.label == "Investigate").click().run()
    assert not at.exception and not at.error
    assert [m.value for m in at.metric] == ["diagnosed", "data quality", "80%"]


def test_probe():
    spec = importlib.util.spec_from_file_location("pr", ROOT / "infra" / "prove_readonly.py")
    pr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pr)
    def refuse(): raise PermissionError()
    def broken(): raise ValueError()
    assert pr.probe(refuse, PermissionError).startswith("PASS")
    assert pr.probe(broken, PermissionError).startswith("INCONCLUSIVE")
    assert pr.probe(lambda: None, PermissionError).startswith("FAIL")
