"""Hidden-test incidents on a ride-hailing pipeline."""
from __future__ import annotations

from pathlib import Path

from .scenarios import SCENARIOS
from .world import build


def list_scenarios() -> list[str]:
    return list(SCENARIOS)


def generate_world(scenario_id: str, out_dir: Path, seed: int = 0) -> Path:
    if scenario_id not in SCENARIOS:
        raise ValueError(f"unknown holdout scenario: {scenario_id}")
    now, fault = SCENARIOS[scenario_id]
    return build(scenario_id, Path(out_dir), seed, now, fault)
