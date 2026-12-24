"""Shared dispatcher. Copy verbatim into sim/__init__.py."""
from __future__ import annotations
from importlib import import_module
from pathlib import Path


def list_scenarios(split: str) -> list[str]:
    if split not in ("dev", "holdout"):
        raise ValueError("split must be 'dev' or 'holdout'")
    return import_module(f"sim.{split}").list_scenarios()


def generate_world(scenario_id: str, out_dir: Path, seed: int = 0) -> Path:
    split = "holdout" if scenario_id.startswith("h_") else "dev"
    return import_module(f"sim.{split}").generate_world(scenario_id, Path(out_dir), seed)
