"""The shadow book: what the model said before the outcome was known.

A prediction is written the first time a model scores a live recommendation
(`ranking.freeze_prediction`) and resolved exactly once when the horizon closes
(`dataset.build_dataset`). Nothing here can rewrite a probability, which is the
whole point: this is the only score that is not hindsight.

The scorecard also compares the human's decisions with the model's: acted calls
versus passed calls, and the actual fill versus the theoretical entry price.
"""

from __future__ import annotations

import json
import sqlite3
from statistics import mean

from .model import provenance

BANDS = 5


def _bands(pairs: list[tuple[float, float]]) -> list[dict]:
    if len(pairs) < 10:
        return []
    ordered = sorted(pairs)
    size = max(1, len(ordered) // BANDS)
    out = []
    for index in range(BANDS):
        chunk = ordered[index * size : (index + 1) * size] if index < BANDS - 1 else ordered[index * size :]
        if not chunk:
            continue
        probabilities = [item[0] for item in chunk]
        outcomes = [item[1] for item in chunk]
        out.append(
            {
                "low": min(probabilities),
                "high": max(probabilities),
                "n": len(chunk),
                "mean_prediction": mean(probabilities),
                "hit_rate": sum(1 for value in outcomes if value > 0) / len(outcomes),
                "mean_alpha": mean(outcomes),
            }
        )
    return out


def _include_artifact(artifact: dict, allow_synthetic: bool) -> bool:
    return allow_synthetic or provenance(artifact) != "synthetic"


def scorecard(
    conn: sqlite3.Connection,
    horizon: int | None = None,
    *,
    allow_synthetic: bool = True,
) -> dict:
    """Frozen predictions, their resolved outcomes, and the decision comparison.

    Predictions from synthetic-trained and legacy models are included and
    labelled with their provenance; they are not evidence, and the page says so.
    """
    where = "WHERE p.horizon_days = ?" if horizon else ""
    args: tuple = (horizon,) if horizon else ()
    raw_rows = [
        dict(row)
        for row in conn.execute(
            "SELECT p.*, r.ticker, r.company, r.service, r.rec_date, r.analyst, m.created_at AS model_created_at,"
            " m.artifact AS model_artifact"
            " FROM predictions p"
            " JOIN recommendations r ON r.id = p.rec_id"
            " JOIN runs m ON m.id = p.model_run_id"
            f" {where} ORDER BY p.created_at DESC",
            args,
        ).fetchall()
    ]
    rows = []
    for row in raw_rows:
        try:
            artifact = json.loads(row.pop("model_artifact") or "{}")
        except json.JSONDecodeError:
            continue
        if not _include_artifact(artifact, allow_synthetic):
            continue
        row["model_version"] = artifact.get("version")
        row["trained_until"] = artifact.get("trained_until")
        row["provenance"] = provenance(artifact)
        rows.append(row)

    resolved = [row for row in rows if row.get("outcome_alpha") is not None]
    pairs = [(float(row["probability"]), float(row["outcome_alpha"])) for row in resolved]
    hits = sum(1 for _, alpha in pairs if alpha > 0)
    base_rates = [row["base_rate"] for row in resolved if row.get("base_rate") is not None]

    brier = None
    if pairs:
        brier = mean((probability - (1.0 if alpha > 0 else 0.0)) ** 2 for probability, alpha in pairs)

    by_model: dict[int, dict] = {}
    for row in rows:
        bucket = by_model.setdefault(
            int(row["model_run_id"]),
            {
                "model_run_id": int(row["model_run_id"]),
                "version": row["model_version"],
                "provenance": row["provenance"],
                "trained_until": row["trained_until"],
                "created_at": row["model_created_at"],
                "n": 0,
                "resolved": 0,
                "hits": 0,
                "alpha_sum": 0.0,
            },
        )
        bucket["n"] += 1
        if row.get("outcome_alpha") is not None:
            bucket["resolved"] += 1
            bucket["alpha_sum"] += float(row["outcome_alpha"])
            bucket["hits"] += 1 if float(row["outcome_alpha"]) > 0 else 0
    for bucket in by_model.values():
        bucket["hit_rate"] = (bucket["hits"] / bucket["resolved"]) if bucket["resolved"] else None
        bucket["mean_alpha"] = (bucket["alpha_sum"] / bucket["resolved"]) if bucket["resolved"] else None
        bucket.pop("alpha_sum", None)

    decisions = [
        dict(row)
        for row in conn.execute(
            "SELECT d.*, r.ticker, r.rec_date, f.feature_json AS feature_json"
            " FROM decisions d JOIN recommendations r ON r.id = d.rec_id"
            " LEFT JOIN features f ON f.rec_id = d.rec_id"
            " ORDER BY d.decided_at DESC"
        ).fetchall()
    ]
    acted = [row for row in decisions if row["action"] == "act"]
    resolved_by_rec = {int(row["rec_id"]): row for row in resolved}

    acted_alpha = []
    slippage = []
    for decision in acted:
        prediction = resolved_by_rec.get(int(decision["rec_id"]))
        if prediction:
            acted_alpha.append(float(prediction["outcome_alpha"]))
        features = json.loads(decision.pop("feature_json") or "{}")
        entry = features.get("entry_price")
        if decision.get("fill_price") and entry:
            slippage.append(float(decision["fill_price"]) / float(entry) - 1.0)

    passed_recs = {int(row["rec_id"]) for row in decisions if row["action"] == "pass"}
    passed_alpha = [
        float(row["outcome_alpha"]) for row in resolved if int(row["rec_id"]) in passed_recs
    ]

    return {
        "horizon": horizon,
        "n_predictions": len(rows),
        "synthetic_predictions": sum(1 for row in rows if row["provenance"] == "synthetic"),
        "legacy_predictions": sum(
            1 for row in rows if row["provenance"] in {"legacy", "unknown"}
        ),
        "n_resolved": len(resolved),
        "hit_rate": (hits / len(pairs)) if pairs else None,
        "base_rate": mean(base_rates) if base_rates else None,
        "mean_prediction": mean(probability for probability, _ in pairs) if pairs else None,
        "mean_alpha": mean(alpha for _, alpha in pairs) if pairs else None,
        "brier": brier,
        "bands": _bands(pairs),
        "by_model": sorted(by_model.values(), key=lambda item: item["created_at"] or "", reverse=True),
        "decisions": decisions,
        "decision_summary": {
            "acted": len(acted),
            "passed": len(passed_recs),
            "acted_mean_alpha": mean(acted_alpha) if acted_alpha else None,
            "passed_mean_alpha": mean(passed_alpha) if passed_alpha else None,
            "mean_slippage": mean(slippage) if slippage else None,
            "fills_recorded": len(slippage),
        },
        "recent": rows[:25],
    }
