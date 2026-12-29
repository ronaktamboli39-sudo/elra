"""CLI and the helpers shared with the UI. Parts 1-2 are imported lazily."""
from __future__ import annotations
import argparse, json, sys, uuid
from datetime import datetime, timezone
from pathlib import Path
from .contracts import Signal, Diagnosis, load_config


def manual_signal(text: str, asset: str | None, cfg: dict) -> Signal:
    now = cfg.get("now")
    at = datetime.fromisoformat(str(now).replace("Z", "+00:00")) if now else datetime.now(timezone.utc)
    return Signal(id=f"manual-{uuid.uuid4().hex[:8]}", detected_at=at, asset=asset or "unknown",
                  metric="manual", description=text)


def connect(cfg: dict) -> list:
    from rca.connectors import build_connectors
    from rca.connectors.history import with_history
    return with_history(build_connectors(cfg), cfg)


def detect_signals(connectors: list, cfg: dict) -> list[Signal]:
    from rca.detect import detect
    return detect(connectors, cfg)


def revise(cfg, package_path, on_event=None):
    """Re-investigate a sent-back package, using the reviewer's comment as a lead."""
    import json
    from rca import approval
    from rca.contracts import Signal

    with open(package_path, encoding="utf-8") as fh:
        package = json.load(fh)
    if package["approval_status"] != "sent_back":
        raise ValueError("only a sent-back package can be revised")
    signal = Signal(**package["signal"])
    signal.description += (approval.FEEDBACK + package["decision"]["comment"]
                           + f" (previous answer, to re-check: {package['incident']['why']})")
    return diagnose(signal, connect(cfg), cfg, on_event)


def diagnose(signal, connectors, cfg, on_event=None, max_tool_calls=30) -> Diagnosis:
    from rca.agent import investigate
    from rca.llm import build_llm
    from rca.trace import traced
    llm = build_llm(cfg)
    diagnosis = traced(investigate)(signal, connectors, llm, on_event=on_event,
                                    max_tool_calls=max_tool_calls)
    from rca.context import add_business_context
    add_business_context(diagnosis, signal, connectors, cfg)
    try:
        from rca import approval
        approval.publish(approval.build_package(
            signal, diagnosis, llm, connectors, "bigquery" if cfg.get("mode") == "gcp" else "duckdb"))
    except Exception as exc:  # the diagnosis still matters if packaging fails
        print(f"warning: approval package not saved: {exc}")
    return diagnosis


def to_markdown(d: Diagnosis) -> str:
    out = [f"# Diagnosis for {d.signal_id}", "",
           f"- Status: {d.status}", f"- Category: {d.category.value}",
           f"- Confidence: {d.confidence:.0%}", f"- Where: {d.where}",
           f"- Severity: {d.severity} ({d.severity_reason})",
           f"- Root change: {d.root_change_id or 'none identified'}",
           "", "## What", d.what, "", "## Why", d.why, "", "## Causal chain",
           *[f"{i}. {c.step} [{', '.join(c.evidence_ids)}]" for i, c in enumerate(d.causal_chain, 1)],
           "", "## Timeline", *[f"- {t.time} {t.event} {t.evidence_id}" for t in d.timeline],
           "", "## Suggested fix", d.suggested_fix,
           "", "## Confidence breakdown"]
    out += [f"- {k}: {v:.2f}" for k, v in d.confidence_breakdown.items()]
    out += ["", "## Evidence"] + [f"- {e.id} `{e.tool}`: {e.result.summary}" for e in d.evidence]
    out += ["", "## Hypotheses"] + [f"- [{h.status}] {h.statement}" for h in d.hypotheses]
    out += ["", "## Missing information"] + [f"- {m}" for m in d.missing_information or ["none listed"]]
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="rca", description="Read-only root-cause analysis")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("detect", "investigate"):
        s = sub.add_parser(name)
        s.add_argument("--config", required=True)
        s.add_argument("--json", action="store_true", help="JSON on stdout")
    s.add_argument("--signal", help="free-text description of the problem")
    s.add_argument("--asset", help="e.g. table:analytics.daily_revenue")
    s.add_argument("--max-tool-calls", type=int, default=30)
    s.add_argument("--out", help="also write diagnoses to this JSON file")
    a = p.parse_args(argv)
    if a.cmd == "investigate" and a.asset and not a.signal:
        p.error("--asset needs --signal")
    try:
        cfg = load_config(a.config)
        conns = connect(cfg)
        if a.cmd == "investigate" and a.signal:
            signals = [manual_signal(a.signal, a.asset, cfg)]
        else:
            signals = detect_signals(conns, cfg)
        if a.cmd == "detect":
            if a.json:
                print(json.dumps([s.model_dump(mode="json") for s in signals], indent=2))
            else:
                for s in signals:
                    print(f"{s.id}  {s.asset}  {s.description}")
                if not signals:
                    print("No signals detected.")
            return 0
        def show(e):
            print(f"[{e.type}] {e.message}", file=sys.stderr, flush=True)
        results = [diagnose(s, conns, cfg, show, a.max_tool_calls) for s in signals]
        dumped = json.dumps([d.model_dump(mode="json") for d in results], indent=2)
        if a.out:
            Path(a.out).write_text(dumped, encoding="utf-8")
        if a.json:
            print(dumped)
        else:
            print("\n".join(map(to_markdown, results)) or "No signals detected.")
        return 0
    except Exception as exc:
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
