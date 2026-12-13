"""The predictive model: an intentionally small, interpretable logistic regression.

Why not a gradient-boosted forest? With a personal recommendation history the
reasonable sample size is in the hundreds. A regularized linear model on a
handful of standardized features is about the most that can be fitted without
memorising noise, and its coefficients produce an explanation the user can
argue with. Walk-forward evaluation keeps the reported numbers honest: every
prediction is made by a model that had not seen that recommendation.
"""

from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone

import numpy as np
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, roc_auc_score
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from .config import Settings
from .dataset import NUMERIC_FEATURES, feature_vector, labelled_rows

MODEL_VERSION = 1


@dataclass
class TrainResult:
    ok: bool
    horizon: int
    n: int = 0
    metrics: dict = field(default_factory=dict)
    artifact: dict | None = None
    reason: str = ""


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

    predictions = _walk_forward(X, y, min_train=min(40, max(20, len(rows_sorted) // 3)))
    metrics = _metrics(y[predictions["mask"]], predictions["probs"][predictions["mask"]])
    metrics["folds"] = predictions["folds"]

    pipeline = _fit_pipeline(X, y)
    coefficients = _coefficients(pipeline)
    artifact = {
        "version": MODEL_VERSION,
        "horizon": horizon,
        "n": int(len(rows_sorted)),
        "trained_until": rows_sorted[-1]["rec_date"],
        "created_at": datetime.now(tz=timezone.utc).isoformat(timespec="seconds"),
        "features": list(NUMERIC_FEATURES),
        "coefficients": coefficients,
        "intercept": float(pipeline.named_steps["model"].intercept_[0]),
        "imputer_medians": [float(v) for v in pipeline.named_steps["impute"].statistics_],
        "scaler_mean": [float(v) for v in pipeline.named_steps["scale"].mean_],
        "scaler_scale": [float(v) if v else 1.0 for v in pipeline.named_steps["scale"].scale_],
        "metrics": metrics,
        "base_rate": float(y.mean()),
    }

    conn.execute(
        "INSERT INTO runs(kind, created_at, params, metrics, artifact) VALUES('model', ?, ?, ?, ?)",
        (
            artifact["created_at"],
            json.dumps({"horizon": horizon, "min_labels": threshold}),
            json.dumps(metrics),
            json.dumps(artifact),
        ),
    )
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
            ("model", LogisticRegression(C=0.5, class_weight="balanced", max_iter=2000, random_state=7)),
        ]
    )
    pipeline.fit(X, y)
    return pipeline


def _walk_forward(X: np.ndarray, y: np.ndarray, *, min_train: int) -> dict:
    """Expanding-window evaluation: train on the past, predict the next block."""
    n = len(y)
    probs = np.full(n, np.nan)
    mask = np.zeros(n, dtype=bool)
    folds = 0
    train_end = max(min_train, 1)
    block = max(10, n // 6)
    while train_end < n - 5:
        test_end = min(n, train_end + block)
        X_train, y_train = X[:train_end], y[:train_end]
        X_test, y_test = X[train_end:test_end], y[train_end:test_end]
        if len(np.unique(y_train)) == 2 and len(y_test) > 0:
            try:
                pipeline = _fit_pipeline(X_train, y_train)
                probs[train_end:test_end] = pipeline.predict_proba(X_test)[:, 1]
                mask[train_end:test_end] = True
                folds += 1
            except Exception:
                pass
        train_end = test_end
    return {"probs": probs, "mask": mask, "folds": folds}


def _metrics(y_true: np.ndarray, probs: np.ndarray) -> dict:
    if len(y_true) == 0:
        return {"auc": None, "brier": None, "accuracy": None, "top_decile_lift": None, "n_test": 0}
    if len(np.unique(y_true)) == 2:
        auc = float(roc_auc_score(y_true, probs))
    else:
        auc = None
    predicted = (probs >= 0.5).astype(int)
    accuracy = float((predicted == y_true).mean())
    brier = float(brier_score_loss(y_true, probs))
    base = float(y_true.mean())
    top_n = max(5, int(math.ceil(len(probs) * 0.1)))
    order = np.argsort(-probs)[:top_n]
    top_rate = float(y_true[order].mean())
    return {
        "auc": auc,
        "brier": brier,
        "accuracy": accuracy,
        "base_rate_test": base,
        "top_decile_hit_rate": top_rate,
        "top_decile_lift": (top_rate - base) if base else None,
        "n_test": int(len(y_true)),
    }


def _coefficients(pipeline: Pipeline) -> dict[str, float]:
    model = pipeline.named_steps["model"]
    return {name: float(value) for name, value in zip(NUMERIC_FEATURES, model.coef_[0])}


def load_model(conn: sqlite3.Connection, horizon: int) -> dict | None:
    """Most recent artifact for this horizon (runs store one artifact per horizon)."""
    for row in conn.execute("SELECT artifact FROM runs WHERE kind = 'model' ORDER BY id DESC").fetchall():
        artifact = json.loads(row["artifact"])
        if artifact.get("horizon") == horizon:
            return artifact
    return None


def latest_models(conn: sqlite3.Connection) -> dict[int, dict]:
    out: dict[int, dict] = {}
    for row in conn.execute("SELECT artifact FROM runs WHERE kind = 'model' ORDER BY id").fetchall():
        artifact = json.loads(row["artifact"])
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
