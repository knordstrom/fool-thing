"""Rank open recommendations by how much history says they are worth acting on.

The output is a priority list, not an order. Three numbers are kept separate on
purpose: the model probability, the expected excess return inferred from
comparable history, and a deliberately conservative suggested position size.
They answer different questions and conflating them is how research tools talk
people into bad trades.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from .config import Settings
from .dataset import load_panel
from .model import load_model, predict

FEATURE_LABELS = {
    "ret_1m": "1-month momentum",
    "ret_3m": "3-month momentum",
    "ret_6m": "6-month momentum",
    "ret_12m": "12-month momentum",
    "vol_60d": "60-day volatility",
    "dd_52w": "distance from 52-week high",
    "max_dd_60d": "recent drawdown",
    "above_ma50": "above 50-day average",
    "above_ma200": "above 200-day average",
    "beta_252": "beta to benchmark",
    "bench_ret_3m": "benchmark 3-month return",
    "bench_above_ma200": "benchmark trend",
    "log_dollar_vol_60d": "liquidity (dollar volume)",
    "news_count_30d": "news volume",
    "news_sent_mean_30d": "news tone",
    "news_sent_std_30d": "news tone dispersion",
    "days_since_prior_rec": "gap since previous recommendation",
    "recs_last_30d": "recommendations in the last 30 days",
    "entry_price": "entry price",
}


def _band_table(panel: list[dict], model: dict) -> list[dict]:
    """Mean historical alpha inside each predicted-probability band."""
    scored = []
    for row in panel:
        if row.get("beat") is None or row.get("alpha") is None:
            continue
        probability, _ = predict(model, row["features"])
        scored.append((probability, row["alpha"]))
    if not scored:
        return []
    scored.sort()
    bands = 5
    size = max(1, len(scored) // bands)
    table = []
    for index in range(bands):
        chunk = scored[index * size : (index + 1) * size] if index < bands - 1 else scored[index * size :]
        if not chunk:
            continue
        probabilities = [item[0] for item in chunk]
        alphas = [item[1] for item in chunk]
        table.append(
            {
                "low": min(probabilities),
                "high": max(probabilities),
                "n": len(chunk),
                "mean_alpha": sum(alphas) / len(alphas),
            }
        )
    return table


def _expected_alpha(probability: float, table: list[dict]) -> float | None:
    for band in table:
        if band["low"] <= probability <= band["high"]:
            return band["mean_alpha"]
    return table[-1]["mean_alpha"] if table else None


def rank(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    horizon: int | None = None,
    limit: int = 100,
    actions: tuple[str, ...] = ("buy", "add"),
) -> dict:
    horizon = horizon or settings.default_horizon
    model = load_model(conn, horizon)
    panel = load_panel(conn, horizon)
    open_rows = [row for row in panel if row.get("beat") is None and row.get("action") in actions]

    base_rate = None
    labelled = [row for row in panel if row.get("beat") is not None]
    if labelled:
        base_rate = sum(1 for row in labelled if row.get("beat") == 1) / len(labelled)

    table = _band_table(labelled, model) if model else []
    items = []
    for row in open_rows:
        probability = None
        reasons = []
        if model:
            probability, contributions = predict(model, row["features"])
            for contribution in contributions[:3]:
                label = FEATURE_LABELS.get(contribution["feature"], contribution["feature"])
                direction = "supports" if contribution["contribution"] > 0 else "argues against"
                reasons.append(
                    {
                        "feature": contribution["feature"],
                        "label": label,
                        "contribution": round(contribution["contribution"], 3),
                        "text": f"{label} {direction} the call",
                    }
                )
        expected = _expected_alpha(probability, table) if probability is not None else None
        baseline = base_rate if base_rate is not None else 0.5
        edge = None if probability is None else max(0.0, probability - baseline)
        score = None
        if probability is not None:
            score = probability * (1.0 + max(-0.5, min(0.5, expected or 0.0)))
        items.append(
            {
                "rec_id": row["rec_id"],
                "ticker": row["ticker"],
                "company": row["company"],
                "action": row["action"],
                "rec_date": row["rec_date"],
                "service": row["service"],
                "analyst": row["analyst"],
                "entry_date": row.get("entry_date"),
                "probability": probability,
                "expected_alpha": expected,
                "score": score,
                "suggested_pct": round(min(0.10, edge * 0.20) * 100, 1) if edge is not None else None,
                "reasons": reasons,
                "features": row["features"],
            }
        )

    items.sort(key=lambda item: (-(item["score"] or 0), item["rec_date"]), reverse=False)
    return {
        "generated_at": datetime.now(tz=timezone.utc).isoformat(timespec="seconds"),
        "horizon": horizon,
        "model": {
            "available": model is not None,
            "metrics": model["metrics"] if model else None,
            "trained_until": model["trained_until"] if model else None,
        },
        "base_rate": base_rate,
        "bands": table,
        "items": items[:limit],
        "total_open": len(items),
    }
