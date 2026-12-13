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


def test_entry_is_strictly_after_the_recommendation_date(conn, settings):
    seed(conn)
    build_dataset(conn, settings, allow_network=False)
    row = conn.execute(
        "SELECT r.rec_date, f.entry_date FROM recommendations r JOIN features f ON f.rec_id = r.id LIMIT 1"
    ).fetchone()
    assert row["entry_date"] > row["rec_date"]


def test_synthetic_prices_are_refused_unless_the_run_asked_for_them(conn, settings):
    from datetime import date

    from foollab.config import Settings
    from foollab.market.providers import SyntheticProvider
    from foollab.market.store import upsert_bars

    seed(conn)
    provider = SyntheticProvider()
    for ticker in TICKERS + ["SPY"]:
        upsert_bars(conn, provider.fetch_daily(ticker, date(2021, 1, 1), date(2026, 1, 1)))
    conn.commit()

    real_settings = Settings(
        data_dir=settings.data_dir,
        db_path=settings.db_path,
        price_source="auto",
        horizons=(21, 63, 252),
        default_horizon=252,
        min_labels_for_model=20,
        min_labels_for_analysis=10,
    )
    report = build_dataset(conn, real_settings, allow_network=False)
    assert report.with_features == 0
    assert "SPY" in report.synthetic
    assert conn.execute("SELECT COUNT(*) FROM labels").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM recommendations WHERE status = 'unpriceable'").fetchone()[0] == 49


def test_walk_forward_purges_labels_that_overlap_the_test_period():
    import numpy as np

    from foollab.model import _walk_forward

    rows = [
        {"rec_date": f"2022-{1 + index % 12:02d}-01", "exit_date": "2030-01-01"}
        for index in range(40)
    ]
    X = np.random.RandomState(0).rand(40, 3)
    y = np.array([0, 1] * 20)
    # Every label runs far past every test start, so nothing may be predicted.
    result = _walk_forward(rows, X, y, min_train=10)
    assert int(result["mask"].sum()) == 0

    purged = [dict(row, exit_date="2021-01-01") for row in rows]
    result = _walk_forward(purged, X, y, min_train=10)
    assert int(result["mask"].sum()) > 0


def test_training_refuses_when_no_purged_fold_can_be_scored(conn, settings):
    seed(conn)
    build_dataset(conn, settings, allow_network=False)
    # Pretend every label runs far into the future: no training row can be
    # purged before a test period, so out-of-sample evidence cannot exist.
    conn.execute("UPDATE labels SET exit_date = '2030-01-01'")
    conn.commit()
    result = train(conn, settings, 252)
    assert not result.ok
    assert "purged" in result.reason


def test_news_published_after_entry_does_not_mark_history_available(conn, settings):
    seed(conn)
    build_dataset(conn, settings, allow_network=False)
    conn.execute(
        "INSERT INTO news(ticker, published_at, title, url, source, sentiment, fetched_at)"
        " VALUES('AAPL', '2026-06-01', 'A later headline', 'https://example.com/x', 'test', 0.5, 'now')"
    )
    conn.commit()
    build_dataset(conn, settings, allow_network=False)
    panel = load_panel(conn, 252)
    row = next(item for item in panel if item["ticker"] == "AAPL")
    # No news existed before that entry, so the feature must be unavailable, not zero.
    assert row["features"]["news_count_30d"] is None
