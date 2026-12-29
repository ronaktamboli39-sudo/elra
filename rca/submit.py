"""One command for the submission artefacts, using a REAL model:  python -m rca.submit [scenario ids]

Writes reasoning traces, approval packages and token totals into submission/.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main(ids: list[str], out: Path = ROOT / "submission") -> int:
    sys.path.insert(0, str(ROOT))
    import sim
    from rca import cli
    from rca.contracts import load_config
    from rca.usage import totals

    provider = os.environ.get("LLM_PROVIDER") or "gemini" if os.environ.get("GEMINI_API_KEY") else (
        "anthropic" if os.environ.get("ANTHROPIC_API_KEY") else os.environ.get("LLM_PROVIDER"))
    if not provider:
        print("Set GEMINI_API_KEY or ANTHROPIC_API_KEY first.")
        return 1
    os.environ["RCA_TRACE_DIR"] = str(out / "traces")
    os.environ["RCA_APPROVAL_DIR"] = str(out / "approvals")
    failed = 0
    if ids == ["all"]:
        ids = sim.list_scenarios("dev")
    for scenario in ids or ["d_02", "d_05", "d_11"]:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            cfg = load_config(sim.generate_world(scenario, Path(tmp), 0))
            cfg["llm"] = {"provider": provider, "model": os.environ.get("LLM_MODEL", "")}
            signals = cli.detect_signals(cli.connect(cfg), cfg)
            if not signals:
                print(f"{scenario}: detector raised no signal")
                continue
            before = set((out / "traces").glob("*"))
            try:
                d = cli.diagnose(signals[0], cli.connect(cfg), cfg)
                calls = sum(json.loads(p.read_text(encoding="utf-8"))["usage"].get("llm_calls", 0)
                            for p in set((out / "traces").glob("*.json")) - before)
                if not calls:
                    raise RuntimeError("the model never answered; check the key, model name and rate limit")
                print(f"{scenario}: {d.status}, {d.category.value}, {d.confidence:.0%}")
            except Exception as exc:
                failed += 1
                for p in set((out / "traces").glob("*")) - before:
                    p.unlink()  # never keep a trace of a run without a model
                (out / "approvals" / f"AP-{signals[0].id}.json").unlink(missing_ok=True)
                (out / "approvals" / f"AP-{signals[0].id}.md").unlink(missing_ok=True)
                print(f"{scenario}: FAILED - {exc}")
    used = totals(out / "traces")
    if used:
        rows = "\n".join(f"| {m} | {r['investigations']} | {r['llm_calls']} | {r['input_tokens']} | "
                         f"{r['output_tokens']} | {r['tool_calls']} |" for m, r in used.items())
        (out / "USAGE_TOTALS.md").write_text(
            "# Usage totals from submission/traces\n\nApproval-package generation calls are not included.\n\n"
            "| Model | Investigations | LLM calls | Input tokens | Output tokens | Tool calls |\n"
            f"|---|---|---|---|---|---|\n{rows}\n", encoding="utf-8")
    return 1 if failed or not used else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
