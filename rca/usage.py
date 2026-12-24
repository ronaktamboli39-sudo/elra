"""Totals for the usage declaration: python -m rca.usage [trace_dir]"""
import json
import sys
from pathlib import Path


def totals(folder="traces") -> dict:
    out: dict = {}
    for path in Path(folder).glob("*.json"):
        r = json.loads(path.read_text(encoding="utf-8"))
        row = out.setdefault(r["model"], {"investigations": 0, "llm_calls": 0, "input_tokens": 0,
                                          "output_tokens": 0, "tool_calls": 0})
        row["investigations"] += 1
        row["tool_calls"] += r["tool_calls"]
        for k in ("llm_calls", "input_tokens", "output_tokens"):
            row[k] += r["usage"].get(k, 0)
    return out


if __name__ == "__main__":
    print(json.dumps(totals(*sys.argv[1:2]), indent=2))
