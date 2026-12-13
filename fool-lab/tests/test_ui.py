"""The decision workflow: frozen predictions, decisions, comparables, charts, theme."""

from __future__ import annotations

from datetime import date, timedelta

from fastapi.testclient import TestClient

from foollab.comparables import nearest_calls
from foollab.dataset import build_dataset, load_panel
from foollab.db import session
from foollab.ingest.csv_import import import_csv_text
from foollab.model import train
from foollab.pipeline import run_step, status
from foollab.ranking import rank
from foollab.shadowbook import scorecard
from foollab.web import charts
from foollab.web.app import create_app

TICKERS = ["AAPL", "MSFT", "NVDA", "SHOP"]


def seed(conn, count: int = 70, service: str = "stock_advisor") -> None:
    rows = ["date,ticker,action,company,service,analyst"]
    start = date(2021, 1, 3)
    for index in range(count):
        rec_date = start + timedelta(days=int(index * 18))
        ticker = TICKERS[index % len(TICKERS)]
        rows.append(f"{rec_date.isoformat()},{ticker},buy,{ticker} Inc,{service},Ron Gross")
    recent = date.today() - timedelta(days=10)
    rows.append(f"{recent.isoformat()},{TICKERS[0]},buy,{TICKERS[0]} Inc,{service},Ron Gross")
    import_csv_text(conn, "\n".join(rows) + "\n")


def test_rank_freezes_predictions_once_per_model(conn, settings):
    seed(conn)
    build_dataset(conn, settings, allow_network=False)
    train(conn, settings, 252)
    rank(conn, settings, horizon=252)
    first = conn.execute("SELECT COUNT(*) FROM predictions").fetchone()[0]
    assert first > 0

    probabilities = [row[0] for row in conn.execute("SELECT probability FROM predictions").fetchall()]
    rank(conn, settings, horizon=252)
    assert conn.execute("SELECT COUNT(*) FROM predictions").fetchone()[0] == first
    assert [row[0] for row in conn.execute("SELECT probability FROM predictions").fetchall()] == probabilities

    # A retrain is a new model, so its predictions are recorded separately and
    # the old ones keep their original values.
    train(conn, settings, 252)
    rank(conn, settings, horizon=252)
    assert conn.execute("SELECT COUNT(*) FROM predictions").fetchone()[0] > first
    assert conn.execute("SELECT COUNT(DISTINCT model_run_id) FROM predictions").fetchone()[0] >= 2


def test_build_resolves_a_frozen_prediction_only_once(conn, settings):
    from foollab.model import load_model
    from foollab.ranking import freeze_prediction

    seed(conn)
    build_dataset(conn, settings, allow_network=False)
    train(conn, settings, 252)
    model = load_model(conn, 252, allow_synthetic=True)
    assert model is not None
    panel = load_panel(conn, 252)
    labelled = next(row for row in panel if row["beat"] is not None)
    freeze_prediction(conn, model, 252, labelled, 0.61, 0.04)
    conn.commit()

    # Resolve by rebuilding; then change the underlying label and rebuild again.
    build_dataset(conn, settings, allow_network=False)
    resolved = conn.execute(
        "SELECT rec_id, outcome_alpha FROM predictions WHERE resolved_at IS NOT NULL LIMIT 1"
    ).fetchone()
    assert resolved is not None
    conn.execute("UPDATE labels SET alpha = alpha + 0.5 WHERE rec_id = ? AND horizon_days = 252", (resolved["rec_id"],))
    conn.commit()
    build_dataset(conn, settings, allow_network=False)
    after = conn.execute(
        "SELECT outcome_alpha FROM predictions WHERE rec_id = ? AND horizon_days = 252 LIMIT 1",
        (resolved["rec_id"],),
    ).fetchone()
    assert after["outcome_alpha"] == resolved["outcome_alpha"]


def test_decisions_are_unique_and_show_up_in_the_shadow_book(conn, settings):
    seed(conn)
    build_dataset(conn, settings, allow_network=False)
    train(conn, settings, 252)
    rank(conn, settings, horizon=252)
    rec_id = conn.execute("SELECT id FROM recommendations ORDER BY rec_date DESC LIMIT 1").fetchone()[0]
    conn.close()

    client = TestClient(create_app(settings))
    first = client.post(
        f"/decisions/{rec_id}",
        data={"action": "act", "size_pct": "3", "fill_price": "190.5", "fill_shares": "10", "note": "took it"},
        follow_redirects=False,
    )
    assert first.status_code == 303
    second = client.post(
        f"/decisions/{rec_id}",
        data={"action": "pass", "size_pct": "", "fill_price": "", "note": "changed mind"},
        follow_redirects=False,
    )
    assert second.status_code == 303

    with session(settings.db_path) as fresh:
        rows = fresh.execute("SELECT * FROM decisions").fetchall()
        assert len(rows) == 1
        assert rows[0]["action"] == "pass"
        book = scorecard(fresh, 252)
        assert book["decision_summary"]["passed"] == 1
        assert book["decision_summary"]["fills_recorded"] == 0


def test_comparables_prefer_the_same_service(conn, settings):
    seed(conn, count=20, service="stock_advisor")
    seed(conn, count=20, service="rule_breakers")
    build_dataset(conn, settings, allow_network=False)
    target = conn.execute(
        "SELECT r.id FROM recommendations r JOIN features f ON f.rec_id = r.id"
        " JOIN labels l ON l.rec_id = r.id AND l.horizon_days = 252"
        " WHERE r.service = 'stock_advisor' LIMIT 1"
    ).fetchone()
    rows = nearest_calls(conn, target["id"], horizon=252, k=5, same_service=True)
    assert rows
    assert all(row["service"] == "stock_advisor" for row in rows)


def test_pipeline_records_a_run(conn, settings):
    seed(conn)
    run_step("build", settings)
    with session(settings.db_path) as fresh:
        state = status(fresh)
    build_step = next(item for item in state["steps"] if item["id"] == "build")
    assert build_step["last"]["status"] == "ok"
    assert "with_features" in (build_step["last"]["counts"] or "")


def test_charts_return_svg_and_survive_empty_input():
    assert charts.interval_dots([], 0.5).startswith("<svg")
    assert charts.calibration([]).startswith("<svg")
    assert charts.fold_timeline([]).startswith("<svg")
    assert charts.waterfall([]).startswith("<svg")
    rows = [
        {"label": "high", "n": 20, "tickers": 8, "hit_rate": 0.65, "ci_low": 0.5, "ci_high": 0.8, "promotable": True},
    ]
    svg = charts.interval_dots(rows, 0.55)
    assert "<svg" in svg and "None" not in svg


def test_theme_toggle_is_present_and_pages_carry_data_theme(conn, settings):
    seed(conn, count=6)
    build_dataset(conn, settings, allow_network=False)
    client = TestClient(create_app(settings))
    page = client.get("/today").text
    assert "theme-toggle" in page
    assert "data-theme" in page
    assert "fool-lab-theme" in page  # the preference key the toggle writes
