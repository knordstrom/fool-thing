"""Nearest historical calls to a given recommendation.

This is the intuitive answer to "what has looked like this before?" — a handful
of past recommendations with similar features and their actual outcomes. It is
deliberately restricted to the same service by default, because Stock Advisor and
Rule Breakers have different base rates and mixing them makes the comparison
misleading.

Distance is standardised Euclidean over the features both rows share, so no
single wide-ranging feature (dollar volume) dominates.
"""

from __future__ import annotations

import sqlite3
from math import sqrt
from statistics import mean, pstdev

from .dataset import load_panel
from .market.features import NUMERIC_FEATURES


def _z_stats(panel: list[dict]) -> dict[str, tuple[float, float]]:
    stats: dict[str, tuple[float, float]] = {}
    for name in NUMERIC_FEATURES:
        values = [row["features"].get(name) for row in panel if row["features"].get(name) is not None]
        if len(values) < 5:
            continue
        centre = mean(values)
        spread = pstdev(values) or 1.0
        stats[name] = (centre, spread)
    return stats


def _distance(a: dict, b: dict, stats: dict[str, tuple[float, float]]) -> float:
    total = 0.0
    used = 0
    for name, (centre, spread) in stats.items():
        left = a.get(name)
        right = b.get(name)
        if left is None or right is None:
            continue
        total += ((left - centre) / spread - (right - centre) / spread) ** 2
        used += 1
    return sqrt(total / used) if used else float("inf")


def nearest_calls(
    conn: sqlite3.Connection,
    rec_id: int,
    *,
    horizon: int,
    k: int = 5,
    same_service: bool = True,
) -> list[dict]:
    """Return up to k resolved recommendations closest to `rec_id`."""
    panel = load_panel(conn, horizon)
    target = next((row for row in panel if row["rec_id"] == rec_id), None)
    if target is None:
        return []
    candidates = [
        row
        for row in panel
        if row["rec_id"] != rec_id and row.get("beat") is not None and row.get("alpha") is not None
    ]
    if same_service and target.get("service"):
        filtered = [row for row in candidates if row.get("service") == target["service"]]
        candidates = filtered or candidates
    stats = _z_stats(panel)
    scored = sorted(candidates, key=lambda row: _distance(target["features"], row["features"], stats))
    results = []
    for row in scored[:k]:
        results.append(
            {
                "rec_id": row["rec_id"],
                "ticker": row["ticker"],
                "company": row["company"],
                "rec_date": row["rec_date"],
                "service": row["service"],
                "alpha": row["alpha"],
                "beat": row["beat"],
                "distance": round(_distance(target["features"], row["features"], stats), 3),
            }
        )
    return results
