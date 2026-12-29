"""python -m evals.run --split dev|holdout --seeds 3 [--llm-provider P --model NAME]"""
from __future__ import annotations

import argparse
import copy
import json
import os
import tempfile
import time
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from rca.contracts import Diagnosis, Signal, load_config

from .score import same_location, score_run, summarise

AGENT_ERRORS = (Exception, SystemExit)


@dataclass
class Deps:
    list_scenarios: Callable
    generate_world: Callable
    build_connectors: Callable
    build_llm: Callable
    investigate: Callable
    detect: Callable


def real_deps() -> Deps:
    import sim
    from rca.agent import investigate
    from rca.connectors import build_connectors
    from rca.trace import traced
    from rca.detect import detect
    from rca.llm import build_llm

    return Deps(sim.list_scenarios, sim.generate_world, build_connectors, build_llm, traced(investigate), detect)


def _error(exc: BaseException) -> str:
    tail = "".join(traceback.format_exception(exc)[-4:])
    return f"{type(exc).__name__}: {exc}\n{tail}"[:2000]


def _pipeline_outputs(world: Path) -> dict[str, set[str]]:
    outputs: dict[str, set[str]] = {}
    path = world / "pipeline_runs.jsonl"
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                run = json.loads(line)
                outputs.setdefault(f"pipeline:{run['pipeline']}".lower(), set()).update(
                    a.lower() for a in run.get("outputs", []))
    return outputs


def _hide_truth(out: Path) -> dict:
    """Read ground truth into memory and delete it before any agent code runs."""
    paths = list(out.rglob("ground_truth.json"))
    if len(paths) != 1:
        raise RuntimeError(f"expected one ground_truth.json, found {len(paths)}")
    truth = json.loads(paths[0].read_text(encoding="utf-8"))
    paths[0].unlink()
    return truth


def _run_detect(deps: Deps, cfg: dict, truth: dict, outputs: dict) -> dict:
    incident = truth["status"] != "no_incident"
    result = {"hit": False if incident else None, "false_positive": None,
              "n_signals": None, "assets": [], "error": None}
    try:
        own = copy.deepcopy(cfg)
        signals = [Signal.model_validate(s, from_attributes=True)
                   for s in deps.detect(deps.build_connectors(own), own)]
    except AGENT_ERRORS as exc:
        result["error"] = _error(exc)
        return result
    result["assets"] = [s.asset for s in signals]
    result["n_signals"] = len(signals)
    if incident:
        targets = [truth["signal"]["asset"]] + ([truth["where"]] if truth["where"] != "unknown" else [])
        result["hit"] = any(same_location(s.asset, t, outputs) for s in signals for t in targets)
    else:
        result["false_positive"] = bool(signals)
    return result


def run_one(deps: Deps, scenario_id: str, seed: int, provider: str | None, model: str | None,
            out: Path) -> dict:
    """Generate one world and score it. Errors from the generator itself propagate."""
    config_path = deps.generate_world(scenario_id, out, seed)
    truth = _hide_truth(out)
    cfg = load_config(config_path)
    llm_cfg = cfg.setdefault("llm", {})
    if provider:
        llm_cfg["provider"] = provider
    if model:
        llm_cfg["model"] = model
    outputs = _pipeline_outputs(Path(cfg["local"]["world_dir"]))
    detect_result = _run_detect(deps, cfg, truth, outputs)

    got, error, start = None, None, time.perf_counter()
    try:
        own = copy.deepcopy(cfg)
        connectors = deps.build_connectors(own)
        # Flattened llm keys work whether build_llm expects the whole config or its llm section.
        llm = deps.build_llm({**own, **own["llm"]})
        start = time.perf_counter()
        diagnosis = deps.investigate(Signal.model_validate(truth["signal"]), connectors, llm)
        got = Diagnosis.model_validate(diagnosis, from_attributes=True).model_dump(mode="json")
    except AGENT_ERRORS as exc:
        error = _error(exc)
    duration = time.perf_counter() - start

    checks, failures = score_run(truth, got, outputs)
    if got and not 0 <= got["confidence"] <= 1:
        failures.append(f"confidence outside 0..1: {got['confidence']}")
    keep = ("status", "category", "where", "root_change_id")
    return {
        "scenario_id": scenario_id, "seed": seed,
        "expected": {k: truth[k] for k in keep},
        "got": {k: got[k] for k in (*keep, "confidence", "tool_calls", "what", "why")} if got else None,
        "checks": checks, "passed": not failures, "failures": failures, "error": error,
        "duration_seconds": duration, "detect": detect_result,
    }


def evaluate(split: str, seeds: int, provider: str | None = None, model: str | None = None,
             deps: Deps | None = None, only: list[str] | None = None) -> dict:
    deps = deps or real_deps()
    previous = os.environ.get("LLM_MODEL")
    if model:  # an explicit flag beats the environment
        os.environ["LLM_MODEL"] = model
    records, harness_errors = [], []
    try:
        for scenario_id in [s for s in deps.list_scenarios(split) if not only or s in only]:
            for seed in range(seeds):
                with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
                    try:
                        # Neutral folder name, so paths cannot hint at the scenario.
                        record = run_one(deps, scenario_id, seed, provider, model, Path(tmp) / "world")
                    except Exception as exc:
                        harness_errors.append({"scenario_id": scenario_id, "seed": seed, "error": _error(exc)})
                        print(f"{scenario_id} seed={seed}: HARNESS ERROR {exc}", flush=True)
                        continue
                records.append(record)
                print(f"{scenario_id} seed={seed}: {'pass' if record['passed'] else 'FAIL'}", flush=True)
    finally:
        if model:
            if previous is None:
                os.environ.pop("LLM_MODEL", None)
            else:
                os.environ["LLM_MODEL"] = previous
    return {"split": split, "seeds": seeds, "llm_provider": provider, "model": model,
            "summary": summarise(records), "runs": records, "harness_errors": harness_errors}


def _pct(r: dict) -> str:
    return "n/a" if r["value"] is None else f"{r['value']:.1%} ({r['count']}/{r['n']})"


def _num(value, digits: int = 2) -> str:
    return "n/a" if value is None else f"{value:.{digits}f}"


def to_markdown(report: dict) -> str:
    s, c, d = report["summary"], report["summary"]["calibration"], report["summary"]["detect"]
    lines = [
        f"# Evaluation: {report['split']}", "",
        f"Seeds per scenario: {report['seeds']}. LLM: {report['llm_provider'] or 'from config'} / "
        f"{report['model'] or 'from config or env'}.", "",
        "| Metric | Value |", "|---|---|",
        f"| Runs | {s['runs']} |", f"| Crashes | {s['crashes']} |",
        f"| Harness errors (not scored) | {len(report['harness_errors'])} |",
        *[f"| {label} | {_pct(s[key])} |" for label, key in (
            ("Fully correct", "fully_correct"), ("Status accuracy", "status_accuracy"),
            ("Category accuracy", "category_accuracy"), ("Location accuracy", "location_accuracy"),
            ("Location accuracy (exact id)", "location_strict_accuracy"),
            ("Root-change accuracy", "root_change_accuracy"),
            ("False-positive rate (healthy)", "false_positive_rate"),
            ("Over-claim rate (missing evidence)", "overclaim_rate"))],
        f"| Tool calls mean / max | {_num(s['tool_calls']['mean'], 1)} / {s['tool_calls']['max']} |",
        f"| Seconds mean / max | {_num(s['duration_seconds']['mean'])} / {_num(s['duration_seconds']['max'])} |",
        "", "## Confidence calibration", "",
        f"Mean confidence {_num(c['mean_confidence'])}, accuracy {_num(c['accuracy'])}, "
        f"Brier {_num(c['brier'], 3)}, ECE {_num(c['ece'], 3)} (n={c['n']}).", "",
        "| Confidence | Runs | Mean confidence | Accuracy |", "|---|---|---|---|",
        *[f"| {b['range'][0]:.1f}-{b['range'][1]:.1f} | {b['n']} | {b['mean_confidence']:.2f} | "
          f"{b['accuracy']:.2f} |" for b in c["bins"]],
        "", "## Detector", "",
        f"Recall {_pct(d['recall'])}; false-positive rate {_pct(d['false_positive_rate'])}; "
        f"crashes {d['crashes']}; signals per world {_num(d['signals_per_world'], 1)}.",
        "", "## Failures", "",
    ]
    failed = []
    for r in report["runs"]:
        head = f"- {r['scenario_id']} seed {r['seed']}"
        if r["failures"]:
            extra = f" [{r['error'].splitlines()[0]}]" if r["error"] else ""
            failed.append(f"{head} (agent): {'; '.join(r['failures'])}{extra}")
        det = r["detect"]
        if det["error"]:
            failed.append(f"{head} (detect): crash [{det['error'].splitlines()[0]}]")
        elif det["hit"] is False:
            failed.append(f"{head} (detect): missed; signalled {det['assets']}")
        elif det["false_positive"]:
            failed.append(f"{head} (detect): false positive on {det['assets']}")
    failed += [f"- {e['scenario_id']} seed {e['seed']} (harness): {e['error'].splitlines()[0]}"
               for e in report["harness_errors"]]
    return "\n".join(lines + (failed or ["None."])) + "\n"


def main(argv: list[str] | None = None, deps: Deps | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.run")
    parser.add_argument("--split", required=True, choices=["dev", "holdout"])
    parser.add_argument("--seeds", type=int, default=3)
    parser.add_argument("--llm-provider", choices=["gemini", "anthropic", "ollama", "mock"])
    parser.add_argument("--model")
    parser.add_argument("--only", help="comma-separated scenario ids, e.g. d_02,d_05")
    parser.add_argument("--out", type=Path, default=Path("evals/results"))
    args = parser.parse_args(argv)
    if args.seeds < 1:
        parser.error("--seeds must be at least 1")
    report = evaluate(args.split, args.seeds, args.llm_provider, args.model, deps,
                      only=args.only.split(",") if args.only else None)
    args.out.mkdir(parents=True, exist_ok=True)
    markdown = to_markdown(report)
    (args.out / f"{args.split}.md").write_text(markdown, encoding="utf-8")
    (args.out / f"{args.split}.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("\n" + markdown)
    return 1 if report["harness_errors"] or not report["runs"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
