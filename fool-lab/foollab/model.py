"""The predictive model: an intentionally small, interpretable logistic regression.

Why not a gradient-boosted forest? With a personal recommendation history the
reasonable sample size is in the hundreds. A regularized linear model on a
handful of standardized features is about the most that can be fitted without
memorising noise, and its coefficients produce an explanation the user can argue
with.

Two choices exist to keep the reported numbers honest:

* **Purged walk-forward evaluation.** A recommendation's label runs up to 504
  trading days forward, so training rows whose outcome window overlaps the test
  period would leak future returns into the "out-of-sample" score. Every fold
  therefore trains only on rows whose label window closed before the first test
  recommendation.
* **No class reweighting.** `class_weight="balanced"` turns `predict_proba`
  into a reweighted score whose values no longer mean "probability of beating
  the benchmark". The base rate is the honest prior, so the model keeps it.
"""

from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime

import numpy as np
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, roc_auc_score
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from .config import Settings
from .dataset import feature_vector, labelled_rows
from .market.features import NUMERIC_FEATURES

MODEL_VERSION = 4


@dataclass
class TrainResult:
    ok: bool
    horizon: int
    n: int = 0
    metrics: dict = field(default_factory=dict)
    artifact: dict | None = None
    reason: str = ""


def _uses_synthetic_prices(conn: sqlite3.Connection, row: dict, settings: Settings) -> bool:
    """Derive provenance from the price rows themselves, never from a JSON flag.

    A row counts as synthetic when any price in its holding window — for the
    stock or the benchmark — came from the synthetic provider. Missing price
    rows are also refused: an unexplained row is not historical evidence.
    """
    start = row.get("entry_date") or row["rec_date"]
    end = row.get("exit_date") or start
    for ticker in (row["ticker"], settings.benchmark):
        rows = conn.execute(
            "SELECT source FROM prices WHERE ticker = ? AND date >= ? AND date <= ?",
            (ticker, start, end),
        ).fetchall()
        if not rows:
            return True
        if any(item["source"] == "synthetic" for item in rows):
            return True
    return False


def _matrix(rows: list[dict]) -> np.ndarray:
    return np.array([[np.nan if v is None else float(v) for v in feature_vector(row["features"])] for row in rows])


def train(conn: sqlite3.Connection, settings: Settings, horizon: int, *, minimum: int | None = None) -> TrainResult:
    rows = labelled_rows(conn, horizon)
    threshold = minimum or settings.min_labels_for_model
    if len(rows) < threshold:
        return TrainResult(
            ok=False,
            horizon=horizon,
            n=len(rows),
            reason=f"need at least {threshold} completed recommendations at {horizon} days, have {len(rows)}",
        )

    # Provenance comes from the stored prices, not the feature JSON: a flag can
    # be edited by anything with database access, the price rows cannot be
    # silently relabelled without changing history.
    synthetic_rows = [row for row in rows if _uses_synthetic_prices(conn, row, settings)]
    if synthetic_rows and not settings.allow_synthetic_training:
        return TrainResult(
            ok=False,
            horizon=horizon,
            n=len(rows),
            reason=(
                f"{len(synthetic_rows)} of {len(rows)} labelled rows were built from synthetic prices; "
                "modeling requires historical market data"
            ),
        )

    labels = np.array([1 if row["beat"] == 1 else 0 for row in rows])
    if labels.min() == labels.max():
        return TrainResult(
            ok=False,
            horizon=horizon,
            n=len(rows),
            reason=f"every one of the {len(rows)} recommendations has the same outcome; nothing to learn",
        )

    rows_sorted = sorted(rows, key=lambda row: row["rec_date"])
    X = _matrix(rows_sorted)
    y = np.array([1 if row["beat"] == 1 else 0 for row in rows_sorted])

    predictions = _walk_forward(rows_sorted, X, y, min_train=min(40, max(20, len(rows_sorted) // 3)))
    if int(predictions["mask"].sum()) == 0 or predictions["folds"] == 0:
        return TrainResult(
            ok=False,
            horizon=horizon,
            n=len(rows),
            reason=(
                "no purged walk-forward fold could be scored: every training row's label window "
                "overlaps the test period, so there is no out-of-sample evidence for this horizon"
            ),
        )
    metrics = _metrics(y[predictions["mask"]], predictions["probs"][predictions["mask"]])
    metrics["folds"] = predictions["folds"]
    metrics["fold_details"] = predictions["fold_details"]
    metrics["purge"] = "train rows whose label window closed before the test period"

    pipeline = _fit_pipeline(X, y)
    artifact = {
        "version": MODEL_VERSION,
        "horizon": horizon,
        "n": int(len(rows_sorted)),
        "trained_until": rows_sorted[-1]["rec_date"],
        "created_at": datetime.now(tz=UTC).isoformat(timespec="seconds"),
        "features": list(NUMERIC_FEATURES),
        "coefficients": _coefficients(pipeline),
        "intercept": float(pipeline.named_steps["model"].intercept_[0]),
        "imputer_medians": [float(v) for v in pipeline.named_steps["impute"].statistics_],
        "scaler_mean": [float(v) for v in pipeline.named_steps["scale"].mean_],
        "scaler_scale": [float(v) if v else 1.0 for v in pipeline.named_steps["scale"].scale_],
        "metrics": metrics,
        "synthetic_rows": len(synthetic_rows),
        "base_rate": float(y.mean()),
        # Out-of-fold alpha by predicted-probability band; the ranking page uses
        # these instead of in-sample numbers.
        "alpha_bands": _alpha_bands(rows_sorted, predictions),
    }

    cursor = conn.execute(
        "INSERT INTO runs(kind, created_at, params, metrics, artifact) VALUES('model', ?, ?, ?, ?)",
        (
            artifact["created_at"],
            json.dumps({"horizon": horizon, "min_labels": threshold}),
            json.dumps(metrics),
            json.dumps(artifact),
        ),
    )
    # The artifact needs its own row id so a frozen prediction can point at the
    # exact model that produced it.
    artifact["run_id"] = int(cursor.lastrowid)
    conn.execute("UPDATE runs SET artifact = ? WHERE id = ?", (json.dumps(artifact), artifact["run_id"]))
    conn.commit()
    return TrainResult(ok=True, horizon=horizon, n=len(rows), metrics=metrics, artifact=artifact)


def _fit_pipeline(X: np.ndarray, y: np.ndarray) -> Pipeline:
    pipeline = Pipeline(
        [
            # keep_empty_features keeps the matrix width stable when a column is
            # entirely missing (common before news is fetched), so saved
            # coefficients always line up with NUMERIC_FEATURES.
            ("impute", SimpleImputer(strategy="median", keep_empty_features=True)),
            ("scale", StandardScaler()),
            ("model", LogisticRegression(C=0.5, max_iter=2000, random_state=7)),
        ]
    )
    pipeline.fit(X, y)
    return pipeline


def _walk_forward(rows: list[dict], X: np.ndarray, y: np.ndarray, *, min_train: int) -> dict:
    """Purged expanding-window evaluation.

    A training row is eligible only if its label window closed before the first
    recommendation of the test block. Without that purge the model trains on
    returns that overlap the outcomes it is scored on.
    """
    n = len(y)
    probs = np.full(n, np.nan)
    mask = np.zeros(n, dtype=bool)
    fold_details: list[dict] = []
    successful_folds = 0
    train_end = max(min_train, 1)
    block = max(10, n // 6)
    while train_end < n - 5:
        test_end = min(n, train_end + block)
        test_start = rows[train_end]["rec_date"]
        eligible = [
            index
            for index in range(train_end)
            if rows[index].get("exit_date") and rows[index]["exit_date"] < test_start
        ]
        if len(eligible) >= max(20, min_train // 2):
            X_train = X[eligible]
            y_train = y[eligible]
            if len(np.unique(y_train)) == 2:
                try:
                    pipeline = _fit_pipeline(X_train, y_train)
                    probs[train_end:test_end] = pipeline.predict_proba(X[train_end:test_end])[:, 1]
                    mask[train_end:test_end] = True
                    successful_folds += 1
                    fold_details.append(
                        {
                            "n_train": int(len(eligible)),
                            "n_test": int(test_end - train_end),
                            "test_start": test_start,
                            "test_end": rows[test_end - 1]["rec_date"],
                        }
                    )
                except Exception as exc:  # a degenerate fold must not abort training
                    fold_details.append({"error": str(exc)[:120], "test_start": test_start})
        train_end = test_end
    return {"probs": probs, "mask": mask, "folds": successful_folds, "fold_details": fold_details}


def _metrics(y_true: np.ndarray, probs: np.ndarray) -> dict:
    if len(y_true) == 0:
        # No fold could be scored (all labels overlapped the test periods).
        # Keep the same keys so every consumer can render an honest gap.
        return {
            "auc": None,
            "brier": None,
            "accuracy": None,
            "base_rate_test": None,
            "mean_prediction": None,
            "calibration_gap": None,
            "top_decile_hit_rate": None,
            "top_decile_lift": None,
            "top_decile_note": "none",
            "top_decile_n": 0,
            "n_test": 0,
        }
    auc = float(roc_auc_score(y_true, probs)) if len(np.unique(y_true)) == 2 else None
    predicted = (probs >= 0.5).astype(int)
    accuracy = float((predicted == y_true).mean())
    brier = float(brier_score_loss(y_true, probs))
    base = float(y_true.mean())
    top_n = max(5, int(math.ceil(len(probs) * 0.1)))
    top_note = "top decile" if top_n == int(math.ceil(len(probs) * 0.1)) and top_n * 10 <= len(probs) else f"top {top_n} of {len(probs)}"
    order = np.argsort(-probs)[:top_n]
    top_rate = float(y_true[order].mean())
    return {
        "auc": auc,
        "brier": brier,
        "accuracy": accuracy,
        "base_rate_test": base,
        "mean_prediction": float(probs.mean()),
        "calibration_gap": float(probs.mean() - base),
        "top_decile_hit_rate": top_rate,
        "top_decile_lift": (top_rate - base) if base else None,
        "top_decile_note": top_note,
        "top_decile_n": int(len(order)),
        "n_test": int(len(y_true)),
    }


def _alpha_bands(rows: list[dict], predictions: dict) -> list[dict]:
    """Mean out-of-fold alpha in each predicted-probability quintile."""
    scored = [
        (float(predictions["probs"][index]), float(rows[index]["alpha"]))
        for index in range(len(rows))
        if predictions["mask"][index] and rows[index].get("alpha") is not None
    ]
    if len(scored) < 20:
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
        rng = np.random.default_rng(7)
        draws = rng.choice(alphas, size=(300, len(alphas)), replace=True).mean(axis=1)
        table.append(
            {
                "low": min(probabilities),
                "high": max(probabilities),
                "centre": sum(probabilities) / len(probabilities),
                "n": len(chunk),
                "mean_alpha": sum(alphas) / len(alphas),
                "alpha_ci_low": float(np.percentile(draws, 2.5)),
                "alpha_ci_high": float(np.percentile(draws, 97.5)),
            }
        )
    return table


def _coefficients(pipeline: Pipeline) -> dict[str, float]:
    model = pipeline.named_steps["model"]
    return {name: float(value) for name, value in zip(NUMERIC_FEATURES, model.coef_[0], strict=True)}


def provenance(artifact: dict) -> str:
    """Where the training rows came from: actual, synthetic, unknown, or legacy.

    `legacy` artifacts predate provenance tracking and cannot be verified;
    `unknown` is a current-version artifact whose provenance was not recorded.
    Neither is silently treated as actual.
    """
    if artifact.get("version") != MODEL_VERSION:
        return "legacy"
    synthetic_rows = artifact.get("synthetic_rows")
    if synthetic_rows is None:
        return "unknown"
    return "synthetic" if int(synthetic_rows) > 0 else "actual"


def load_model(conn: sqlite3.Connection, horizon: int, *, allow_synthetic: bool = True) -> dict | None:
    """Most recent scored artifact for this horizon, whatever its provenance.

    Synthetic and legacy artifacts are returned so the interface can show them;
    every page labels where the training rows came from. Pass
    `allow_synthetic=False` from a caller that must not score with them.
    """
    for row in conn.execute("SELECT artifact FROM runs WHERE kind = 'model' ORDER BY id DESC").fetchall():
        artifact = json.loads(row["artifact"])
        if artifact.get("horizon") != horizon:
            continue
        if not (artifact.get("metrics") or {}).get("n_test"):
            continue
        if provenance(artifact) == "synthetic" and not allow_synthetic:
            continue
        return artifact
    return None


def latest_models(conn: sqlite3.Connection, *, allow_synthetic: bool = True) -> dict[int, dict]:
    out: dict[int, dict] = {}
    for row in conn.execute("SELECT artifact FROM runs WHERE kind = 'model' ORDER BY id").fetchall():
        artifact = json.loads(row["artifact"])
        if not (artifact.get("metrics") or {}).get("n_test"):
            continue
        if provenance(artifact) == "synthetic" and not allow_synthetic:
            continue
        out[int(artifact["horizon"])] = artifact
    return out


def predict(artifact: dict, features: dict) -> tuple[float, list[dict]]:
    """Return (probability of beating the benchmark, top contributions)."""
    coefficients = artifact["coefficients"]
    medians = artifact["imputer_medians"]
    means = artifact["scaler_mean"]
    scales = artifact["scaler_scale"]
    names = artifact["features"]

    z_total = 0.0
    contributions: list[dict] = []
    for index, name in enumerate(names):
        raw = features.get(name)
        value = medians[index] if raw is None else float(raw)
        scale = scales[index] or 1.0
        z = (value - means[index]) / scale
        weight = coefficients.get(name, 0.0)
        contribution = z * weight
        z_total += contribution
        contributions.append({"feature": name, "value": raw, "z": z, "contribution": contribution})
    logit = z_total + artifact["intercept"]
    probability = 1.0 / (1.0 + math.exp(-logit))
    contributions.sort(key=lambda item: -abs(item["contribution"]))
    return probability, contributions[:5]
