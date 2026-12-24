from __future__ import annotations

from datetime import date
from statistics import median


def expected_and_scale(history: dict[date, float], target: date, floor: float) -> tuple[float, float]:
    """Same-weekday median when there are >=3 samples; spread is the MAD of residuals."""
    by_day: dict[int, list] = {}
    for d, v in history.items():
        by_day.setdefault(d.weekday(), []).append(v)
    overall = median(history.values())

    def expect(d: date) -> float:
        same = by_day.get(d.weekday(), [])
        return median(same) if len(same) >= 3 else overall

    residuals = [v - expect(d) for d, v in history.items()]
    centre = median(residuals)
    mad = 1.4826 * median(abs(r - centre) for r in residuals)
    return expect(target), max(mad, floor, 1e-9)
