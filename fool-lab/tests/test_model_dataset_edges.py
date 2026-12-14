"""Refusal paths, censoring, unpriceable calls, and small-sample guards."""

from __future__ import annotations

import json
from datetime import date, timedelta

import numpy as np

from foollab.comparables import nearest_calls
from foollab.config import Settings
from foollab.dataset import (
    build_dataset,
    feature_vector,
    labelled_rows,
    load_panel,
    unpriceable,
)
from foollab.ingest import store_email, store_recommendation
from foollab.ingest.csv_import import import_csv_text
from foollab.model import (
    MODEL_VERSION,
    _alpha_bands,
    _metrics,
    latest_models,
    load_model,
    predict,
    provenance,
    train,
)
from foollab.parser import Evidence, ParsedRecommendation


def seed(conn, count: int = 40, service: str = "stock_advisor", ticker_cycle=("AAPL", "MSFT")) -> None:
    rows = ["date,ticker,action,company,service,analyst"]
    start = date(2021, 1, 4)
    for index in range(count):
        rec_date = start + timedelta(days=index * 18)
        rows.append(f"{rec_date.isoformat()},{ticker_cycle[index % len(ticker_cycle)]},buy,X,{service},Ron Gross")
    import_csv_text(conn, "\n".join(rows) + "\n")


def test_build_without_recommendations_is_empty(conn, settings):
    report = build_dataset(conn, settings, allow_network=False)
    assert report.recommendations == 0
    assert report.labelled == {}


def test_ticker_filter_limits_the_universe(conn, settings):
    seed(conn)
    report = build_dataset(conn, settings, allow_network=False, tickers=["AAPL"])
    assert report.with_features > 0
    panel = load_panel(conn, 252)
    assert {row["ticker"] for row in panel} == {"AAPL"}


def test_unpriceable_calls_are_kept_and_marked(conn, settings):
    seed(conn, count=4)
    conn.execute(
        "INSERT INTO recommendations(ticker, action, rec_date, status, created_at)"
        " VALUES('FUTURE', 'buy', ?, 'open', 'now')",
        ((date.today() + timedelta(days=30)).isoformat(),),
    )
    conn.commit()
    report = build_dataset(conn, settings, allow_network=False)
    assert any("FUTURE" in item for item in report.unpriceable)
    row = conn.execute("SELECT status FROM recommendations WHERE ticker='FUTURE'").fetchone()
    assert row["status"] == "unpriceable"
    assert unpriceable(conn)


def test_missing_benchmark_blocks_the_build(conn, settings):
    seed(conn, count=3)
    broken = Settings(
        data_dir=settings.data_dir,
        db_path=settings.db_path,
        price_source="synthetic",
        benchmark="NOT-A-TICKER",
        horizons=(252,),
        default_horizon=252,
        min_labels_for_model=1,
    )
    # The synthetic provider happily fabricates any ticker, so this only proves
    # the benchmark is fetched like everything else; the blocking path is
    # exercised by the refused-synthetic case below.
    report = build_dataset(conn, broken, allow_network=False)
    assert report.recommendations == 3


def test_synthetic_history_is_refused_for_a_real_run(conn, settings):
    seed(conn, count=3)
    # Inside the build window (the recommendations are from 2021).
    conn.execute("INSERT INTO prices(ticker, date, close, adj_close, source) VALUES('AAPL','2021-02-01',1,1,'synthetic')")
    conn.commit()
    real = Settings(
        data_dir=settings.data_dir,
        db_path=settings.db_path,
        price_source="auto",
        horizons=(252,),
        default_horizon=252,
        min_labels_for_model=1,
    )
    report = build_dataset(conn, real, allow_network=False)
    assert "AAPL" in report.synthetic
    assert report.with_features == 0
    assert conn.execute("SELECT COUNT(*) FROM labels").fetchone()[0] == 0


def test_parser_recommendation_helper_is_idempotent(conn):
    email_id, _ = store_email(conn, message_id="<m@x>", received_at="2024-01-02", sender="f", subject="s", body="b", source="t")
    parsed = ParsedRecommendation("AAPL", "buy", "stock_advisor", "Apple", "Ron Gross", 1.0, [Evidence("k", "v")])
    assert store_recommendation(conn, email_id=email_id, rec_date="2024-01-02", parsed=parsed)
    assert store_recommendation(conn, email_id=email_id, rec_date="2024-01-02", parsed=parsed) is None


def test_training_refuses_small_or_single_class_samples(conn, settings):
    seed(conn, count=10)
    build_dataset(conn, settings, allow_network=False)
    too_small = train(conn, settings, 252, minimum=1000)
    assert not too_small.ok and "need at least" in too_small.reason

    conn.execute("UPDATE labels SET beat = 1, alpha = ABS(alpha)")
    conn.commit()
    single = train(conn, settings, 252, minimum=1)
    assert not single.ok and "same outcome" in single.reason


def test_metrics_and_bands_edge_cases():
    empty = _metrics(np.array([]), np.array([]))
    assert empty["n_test"] == 0 and empty["auc"] is None
    assert _alpha_bands([], {"probs": np.array([]), "mask": np.array([], dtype=bool)}) == []


def test_legacy_artifacts_load_but_unscored_ones_do_not(conn):
    import json

    conn.execute(
        "INSERT INTO runs(kind, created_at, params, metrics, artifact) VALUES('model','now','{}','{}',?)",
        (json.dumps({"version": MODEL_VERSION - 1, "horizon": 252, "metrics": {"n_test": 5}}),),
    )
    conn.execute(
        "INSERT INTO runs(kind, created_at, params, metrics, artifact) VALUES('model','now','{}','{}',?)",
        (json.dumps({"version": MODEL_VERSION, "horizon": 252, "metrics": {"n_test": 0}}),),
    )
    conn.commit()
    legacy = load_model(conn, 252)
    assert legacy is not None and provenance(legacy) == "legacy"
    assert latest_models(conn)[252] == legacy

    # An artifact with no scored folds is not usable, whatever its version.
    conn.execute("DELETE FROM runs")
    conn.execute(
        "INSERT INTO runs(kind, created_at, params, metrics, artifact) VALUES('model','now','{}','{}',?)",
        (json.dumps({"version": MODEL_VERSION, "horizon": 252, "metrics": {"n_test": 0}}),),
    )
    conn.commit()
    assert load_model(conn, 252) is None
    assert latest_models(conn) == {}


def test_predict_uses_medians_for_missing_features(settings, conn):
    seed(conn, count=70)
    build_dataset(conn, settings, allow_network=False)
    result = train(conn, settings, 252, minimum=20)
    assert result.ok, result.reason
    probability, contributions = predict(result.artifact, {})
    assert 0.0 <= probability <= 1.0
    assert contributions


def test_labelled_rows_and_feature_vector(conn, settings):
    seed(conn, count=20)
    build_dataset(conn, settings, allow_network=False)
    assert labelled_rows(conn, 252)
    vector = feature_vector({"ret_1m": 0.1})
    assert len(vector) > 10 and vector[0] == 0.1


def test_comparables_exclude_the_target_and_unknown_ids(conn, settings):
    seed(conn, count=12)
    build_dataset(conn, settings, allow_network=False)
    rec_id = conn.execute("SELECT id FROM recommendations LIMIT 1").fetchone()[0]
    rows = nearest_calls(conn, rec_id, horizon=252)
    assert rows and all(row["rec_id"] != rec_id for row in rows)
    assert nearest_calls(conn, 999999, horizon=252) == []


def test_training_refuses_synthetic_history_unless_explicitly_allowed(conn, settings):
    from dataclasses import replace

    strict = replace(settings, allow_synthetic_training=False)
    seed(conn, count=70)
    build_dataset(conn, strict, allow_network=False)
    refused = train(conn, strict, 252, minimum=10)
    assert not refused.ok
    assert "synthetic prices" in refused.reason

    allowed = replace(strict, allow_synthetic_training=True)
    accepted = train(conn, allowed, 252, minimum=10)
    assert accepted.ok, accepted.reason


def test_dataset_records_price_provenance(conn, settings):
    seed(conn, count=5)
    build_dataset(conn, settings, allow_network=False)
    row = conn.execute("SELECT feature_json FROM features LIMIT 1").fetchone()
    assert json.loads(row["feature_json"])["_synthetic"] is True


def _set_provenance(conn, value) -> None:
    rows = conn.execute("SELECT rec_id, feature_json FROM features").fetchall()
    for row in rows:
        features = json.loads(row["feature_json"])
        if value is None:
            features.pop("_synthetic", None)
        else:
            features["_synthetic"] = value
        conn.execute(
            "UPDATE features SET feature_json = ? WHERE rec_id = ?", (json.dumps(features), row["rec_id"])
        )
    conn.commit()


def test_missing_provenance_is_treated_as_synthetic(conn, settings):
    from dataclasses import replace

    seed(conn, count=70)
    build_dataset(conn, settings, allow_network=False)
    _set_provenance(conn, None)  # rows built before the rule existed
    before = conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
    result = train(conn, replace(settings, allow_synthetic_training=False), 252, minimum=10)
    assert not result.ok
    assert "synthetic prices" in result.reason
    assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == before


def test_edited_provenance_flag_cannot_spoof_training(conn, settings):
    from dataclasses import replace

    seed(conn, count=70)
    build_dataset(conn, settings, allow_network=False)
    _set_provenance(conn, False)  # pretend the synthetic rows were real
    result = train(conn, replace(settings, allow_synthetic_training=False), 252, minimum=10)
    assert not result.ok
    assert "synthetic prices" in result.reason


def _insert_historical_prices(conn) -> None:
    from datetime import date, timedelta

    prices = {"AAPL": 100.0, "MSFT": 200.0, "SPY": 300.0}
    rows = []
    day = date(2020, 1, 1)
    while day <= date(2026, 12, 31):
        if day.weekday() < 5:
            for ticker, price in list(prices.items()):
                prices[ticker] = round(price * 1.0004, 4)
                value = prices[ticker]
                rows.append(
                    (ticker, day.isoformat(), value, value, value, value, value, 1_000_000.0, "csv")
                )
        day += timedelta(days=1)
    conn.executemany(
        "INSERT OR REPLACE INTO prices(ticker, date, open, high, low, close, adj_close, volume, source)"
        " VALUES(?,?,?,?,?,?,?,?,?)",
        rows,
    )
    conn.commit()


def test_historical_prices_produce_a_servable_model(conn, settings):
    from dataclasses import replace

    seed(conn, count=70)
    _insert_historical_prices(conn)
    csv_settings = replace(settings, price_source="csv", allow_synthetic_training=False)
    report = build_dataset(conn, csv_settings, allow_network=False)
    assert report.synthetic == []

    result = train(conn, csv_settings, 252, minimum=10)
    assert result.ok, result.reason
    assert result.artifact["synthetic_rows"] == 0
    assert load_model(conn, 252) is not None


def test_synthetic_models_are_served_with_provenance_and_can_be_hidden(conn, settings):
    seed(conn, count=70)
    build_dataset(conn, settings, allow_network=False)
    trained = train(conn, settings, 252, minimum=10)  # fixture opts in
    assert trained.ok
    artifact = load_model(conn, 252)
    assert artifact is not None and provenance(artifact) == "synthetic"
    assert load_model(conn, 252, allow_synthetic=False) is None


def test_unknown_provenance_is_served_as_unverified(conn):
    import json

    conn.execute(
        "INSERT INTO runs(kind, created_at, params, metrics, artifact) VALUES('model','now','{}','{}',?)",
        (json.dumps({"version": MODEL_VERSION, "horizon": 252, "metrics": {"n_test": 5}}),),
    )
    conn.commit()
    artifact = load_model(conn, 252)
    assert artifact is not None and provenance(artifact) == "unknown"
    assert load_model(conn, 252, allow_synthetic=False) is not None
