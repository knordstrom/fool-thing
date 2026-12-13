"""End-to-end pipeline on synthetic prices: import -> build -> label -> train -> rank."""

from __future__ import annotations

from datetime import date, timedelta

from foollab.dataset import build_dataset, load_panel
from foollab.ingest.csv_import import import_csv_text
from foollab.model import predict, train
from foollab.ranking import rank

TICKERS = ["AAPL", "MSFT", "NVDA", "SHOP", "NET", "DDOG"]


def seed(conn, count: int = 48) -> None:
    rows = ["date,ticker,action,company,service,analyst"]
    start = date(2022, 1, 3)
    for index in range(count):
        ticker = TICKERS[index % len(TICKERS)]
        rec_date = start + timedelta(days=int(index * 20))
        rows.append(f"{rec_date.isoformat()},{ticker},buy,{ticker} Inc,stock_advisor,Ron Gross")
    # One fresh call: its 252-day window is not complete, so it stays unlabelled
    # and is the candidate the ranking page works on.
    recent = date.today() - timedelta(days=5)
    rows.append(f"{recent.isoformat()},{TICKERS[0]},buy,{TICKERS[0]} Inc,stock_advisor,Ron Gross")
    import_csv_text(conn, "\n".join(rows) + "\n")


def test_build_creates_features_and_labels(conn, settings):
    seed(conn)
    report = build_dataset(conn, settings, allow_network=False)
    assert report.recommendations == 49
    assert report.with_features >= 40
    # A 252-day horizon cannot be complete for the newest recommendations.
    assert report.labelled[252] < report.recommendations
    panel = load_panel(conn, 252)
    labelled = [row for row in panel if row["beat"] is not None]
    assert labelled
    for row in labelled:
        assert row["alpha"] is not None
        assert row["beat"] in (0, 1)
        assert abs((row["fwd_return"] - row["benchmark_return"]) - row["alpha"]) < 1e-9


def test_training_and_prediction_are_consistent(conn, settings):
    seed(conn)
    build_dataset(conn, settings, allow_network=False)
    result = train(conn, settings, 252)
    assert result.ok, result.reason
    assert result.artifact is not None
    assert len(result.artifact["coefficients"]) == len(result.artifact["features"])
    panel = load_panel(conn, 252)
    row = panel[0]
    probability, contributions = predict(result.artifact, row["features"])
    assert 0.0 <= probability <= 1.0
    assert 0 < len(contributions) <= 5


def test_ranking_prefers_open_recommendations(conn, settings):
    seed(conn)
    build_dataset(conn, settings, allow_network=False)
    train(conn, settings, 252)
    result = rank(conn, settings, horizon=252)
    assert result["model"]["available"] is True
    assert result["items"]
    assert all(item["probability"] is not None for item in result["items"])
    assert result["items"] == sorted(result["items"], key=lambda item: -(item["score"] or 0))
