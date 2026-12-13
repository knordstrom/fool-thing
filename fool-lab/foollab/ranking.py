"""Rank open recommendations by how much history says they are worth acting on.

The output is a priority list, not an order. Three numbers are kept separate on
purpose: the model score, the expected excess return inferred from comparable
*out-of-fold* history, and a deliberately conservative suggested position size.
They answer different questions and conflating them is how research tools talk
people into bad trades.

The probability is a model estimate, not a calibrated forecast. The UI shows the
calibration gap beside it so the number is read with the right amount of trust.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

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


def _nearest_band(probability: float, bands: list[dict]) -> dict | None:
    if not bands:
        return None
    # Bands are sorted by probability; pick the closest centre, never a value
    # from outside the observed range.
    return min(bands, key=lambda band: abs(band.get("centre", (band["low"] + band["high"]) / 2) - probability))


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
    bands = (model or {}).get("alpha_bands") or []

    base_rate = None
    labelled = [row for row in panel if row.get("beat") is not None]
    if labelled:
        base_rate = sum(1 for row in labelled if row.get("beat") == 1) / len(labelled)

    metrics = (model or {}).get("metrics") or {}
    calibration_gap = metrics.get("calibration_gap")
    # A suggested size is only meaningful when the score is roughly calibrated
    # and there was a real out-of-sample test. Otherwise the app shows no size.
    size_note = None
    if model is None:
        size_note = "no model for this horizon"
    elif not metrics.get("n_test"):
        size_note = "the model had no scored out-of-sample folds"
    elif calibration_gap is None or abs(calibration_gap) > 0.15:
        size_note = (
            f"score is not calibrated enough to size a position "
            f"(mean prediction differs from the test base rate by {calibration_gap:+.0%})"
            if calibration_gap is not None
            else "calibration is unavailable"
        )

    items = []
    for row in open_rows:
        probability = None
        reasons = []
        band = None
        if model:
            probability, contributions = predict(model, row["features"])
            band = _nearest_band(probability, bands)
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
        expected = band["mean_alpha"] if band else None
        baseline = base_rate if base_rate is not None else 0.5
        edge = None if probability is None or size_note else max(0.0, probability - baseline)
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
                "expected_alpha_band": band,
                "score": score,
                "suggested_pct": round(min(0.10, edge * 0.20) * 100, 1) if edge is not None else None,
                "size_note": size_note,
                "reasons": reasons,
                "features": row["features"],
            }
        )

    items.sort(key=lambda item: -(item["score"] or 0))
    return {
        "generated_at": datetime.now(tz=UTC).isoformat(timespec="seconds"),
        "horizon": horizon,
        "model": {
            "available": model is not None,
            "metrics": model["metrics"] if model else None,
            "trained_until": model["trained_until"] if model else None,
            "base_rate": model["base_rate"] if model else None,
        },
        "base_rate": base_rate,
        "size_note": size_note,
        "bands": bands,
        "items": items[:limit],
        "total_open": len(items),
    }
