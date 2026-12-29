"""One YAML file per failure class. Add a class by adding a file; no code changes."""
from pathlib import Path

import yaml

FOLDER = Path(__file__).resolve().parents[1] / "playbooks"


def load(folder: Path = FOLDER) -> list[dict]:
    return [yaml.safe_load(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("*.yaml"))]


def as_text() -> str:
    return "Playbooks (starting points, not answers; evidence decides):\n" + "".join(
        f"- {p['name']} [{p['category']}]: signs: {p['signs']}. Check: {p['checks']}. Fix: {p['fixes']}.\n"
        for p in load())
