"""Turn any incident folder into a world the agent can read.  python -m rca.bundle FOLDER [--out DIR]

The bundle is only read. Tables (CSV, TSV, Parquet) go to a new DuckDB file, logs to logs.jsonl,
other text files to code/, and git history (if any) to changes.jsonl.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import duckdb
import yaml

_TIME = re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:?\d\d)?")
_LEVEL = re.compile(r"\b(CRITICAL|FATAL|ERROR|WARN(?:ING)?|INFO|DEBUG)\b")
_TEXT = {".sql", ".py", ".yaml", ".yml", ".json", ".md", ".tf", ".toml", ".ini", ".cfg", ".conf", ".txt", ".sh"}
_STANDARD = ("logs.jsonl", "pipeline_runs.jsonl", "changes.jsonl", "api_status.jsonl")


def _iso(text: str) -> str:
    t = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _git_changes(folder: Path) -> list[dict]:
    if not (folder / ".git").is_dir():
        return []
    git = ["git", "-c", "core.fsmonitor=false", "-C", str(folder), "--no-pager"]
    run = lambda *a: subprocess.run([*git, *a], capture_output=True, text=True, errors="replace", timeout=60).stdout
    out = []
    for line in run("log", "-n", "50", "--pretty=%H%x1f%aI%x1f%an%x1f%s").splitlines():
        sha, when, author, summary = line.split("\x1f", 3)
        show = ("show", "--no-ext-diff", "--no-textconv", "--format=", sha)
        out.append({"change_id": sha[:10], "timestamp": _iso(when), "type": "commit", "author": author,
                    "summary": summary, "assets": [], "files": run(*show, "--name-only").split(),
                    "diff": run(*show)[:20000]})
    return out


def build(folder: Path, out: Path) -> Path:
    folder, out = Path(folder).resolve(), Path(out).resolve()
    if not folder.is_dir() or out == folder or folder in out.parents:
        raise ValueError("bundle must be a folder, and --out must be outside it")
    (out / "code").mkdir(parents=True, exist_ok=True)
    (out / "warehouse.duckdb").unlink(missing_ok=True)
    lines: dict[str, list[str]] = {n: [] for n in _STANDARD}
    lines["changes.jsonl"] = [json.dumps(c) for c in _git_changes(folder)]
    con = duckdb.connect(str(out / "warehouse.duckdb"))
    for schema in ("raw", "staging", "analytics"):
        con.execute(f"CREATE SCHEMA {schema}")
    for path in sorted(folder.rglob("*")):
        rel = path.relative_to(folder)
        if (path.is_symlink() or not path.is_file() or any(x.startswith(".") for x in rel.parts)
                or path.name.startswith("ground_truth") or path.stat().st_size > 50_000_000):
            continue
        ext = path.suffix.lower()
        if ext in (".csv", ".tsv", ".parquet"):
            parts = [re.sub(r"\W+", "_", x) for x in path.stem.split(".")]
            schema, name = parts[-2:] if len(parts) > 1 else ("raw", parts[0])
            reader = "read_parquet" if ext == ".parquet" else "read_csv_auto"
            con.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
            con.execute(f'CREATE OR REPLACE TABLE "{schema}"."{name}" AS SELECT * FROM {reader}(?)', [str(path)])
        elif path.name in _STANDARD:
            lines[path.name] += [x for x in path.read_text(errors="replace", encoding="utf-8").splitlines() if x.strip()]
        elif ext == ".log" or (ext in (".jsonl", ".txt") and "log" in str(rel).lower()):
            for raw in path.read_text(errors="replace", encoding="utf-8").splitlines():
                when, level = _TIME.search(raw), _LEVEL.search(raw)
                if when:
                    lines["logs.jsonl"].append(json.dumps({
                        "timestamp": _iso(when.group()), "service": path.stem, "message": raw[:2000], "fields": {},
                        "severity": level.group().replace("FATAL", "CRITICAL") if level else "INFO"}))
        elif ext in _TEXT:
            target = out / "code" / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(path.read_bytes())
    data_end = []
    for schema, table, column in con.execute(
            "SELECT table_schema, table_name, column_name FROM information_schema.columns "
            "WHERE data_type = 'DATE' OR data_type LIKE 'TIMESTAMP%'").fetchall():
        latest = con.execute(f'SELECT max(CAST("{column}" AS DATE)) FROM "{schema}"."{table}"').fetchone()[0]
        if latest and latest <= datetime.now(timezone.utc).date():
            data_end.append(latest)
    con.close()
    for name, rows in lines.items():
        (out / name).write_text("".join(r + "\n" for r in rows), encoding="utf-8")
    # "Now" comes from what was observed (logs, runs, API checks, data), not from commit dates.
    stamps = sorted(_iso(m) for name, rows in lines.items() if name != "changes.jsonl"
                    for r in rows for m in _TIME.findall(r))
    now = stamps[-1] if stamps else None
    if data_end and (not now or now[:10] < str(max(data_end))):
        now = f"{max(data_end) + timedelta(days=1)}T00:00:00Z"
    config = {"mode": "local", "local": {"world_dir": "."}, "llm": {"provider": "gemini", "model": ""},
              **({"now": now} if now else {})}
    for extra in ("assets.yaml", "sla.yaml"):
        if (folder / extra).is_file():
            config["assets"] = yaml.safe_load((folder / extra).read_text(encoding="utf-8"))
    (out / "config.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
    return out / "config.yaml"


if __name__ == "__main__":
    a = argparse.ArgumentParser(prog="rca.bundle")
    a.add_argument("folder")
    a.add_argument("--out", default="world/bundle")
    args = a.parse_args()
    print(build(Path(args.folder), Path(args.out)))
