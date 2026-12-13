"""Edge paths in the web layer and every chart branch."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from foollab.dataset import build_dataset
from foollab.db import session
from foollab.ingest.csv_import import import_csv_text
from foollab.model import train
from foollab.pipeline import PipelineBusy
from foollab.web import charts
from foollab.web.app import create_app


def seed(conn, count: int = 70, service: str = "stock_advisor") -> None:
    rows = ["date,ticker,action,company,service,analyst"]
    start = date(2021, 1, 4)
    for index in range(count):
        rows.append(
            f"{(start + timedelta(days=index * 18)).isoformat()},"
            f"{['AAPL', 'MSFT', 'NVDA', 'SHOP'][index % 4]},buy,X,{service},Ron Gross"
        )
    rows.append(f"{(date.today() - timedelta(days=8)).isoformat()},AAPL,buy,Apple,{service},Ron Gross")
    import_csv_text(conn, "\n".join(rows) + "\n")


@pytest.fixture
def client(conn, settings):
    seed(conn)
    build_dataset(conn, settings, allow_network=False)
    train(conn, settings, 252)
    return TestClient(create_app(settings))


# ---------------------------------------------------------------- routes


def test_root_and_legacy_routes_redirect(client):
    assert client.get("/", follow_redirects=False).status_code == 307
    for path in ["/analysis", "/ranking", "/import"]:
        assert client.get(path, follow_redirects=False).status_code == 307
    assert client.post("/actions/anything", follow_redirects=False).status_code == 303


def test_dashboard_pages_render_with_and_without_a_model(conn, settings):
    fresh = TestClient(create_app(settings))
    assert fresh.get("/today").status_code == 200
    assert fresh.get("/model").status_code == 200
    assert "No usable model" in fresh.get("/model").text


def test_model_page_shows_a_trained_artifact(client):
    page = client.get("/model").text
    assert "Walk-forward folds" in page
    assert "Shadow book" in page


def test_outcomes_accepts_filters_and_unknown_groups(client):
    page = client.get("/outcomes", params={"action": "buy", "service": "stock_advisor", "min_n": 5})
    assert page.status_code == 200
    fallback = client.get("/outcomes", params={"group": "not-a-group"})
    assert fallback.status_code == 200


def test_recommendations_filters_and_missing_detail(client):
    assert client.get("/recommendations", params={"q": "AA", "action": "buy", "service": "stock_advisor"}).status_code == 200
    assert client.get("/recommendations/424242").status_code == 200


def test_pipeline_page_and_status(client):
    assert client.get("/pipeline").status_code == 200
    payload = client.get("/api/pipeline/status").json()
    assert "steps" in payload and "active" in payload


def test_unknown_pipeline_step_is_a_404(client):
    assert client.post("/pipeline/run/nope").status_code == 404


def test_busy_pipeline_reports_instead_of_failing(client, monkeypatch):
    def busy(*args, **kwargs):
        raise PipelineBusy("build is already running")

    monkeypatch.setattr("foollab.web.app.start_step", busy)
    response = client.post("/pipeline/run/build", follow_redirects=False)
    assert response.status_code == 303
    assert "already%20running" in response.headers["location"]


def test_cross_origin_posts_are_refused(client):
    rec_id = 1
    response = client.post(
        f"/decisions/{rec_id}",
        data={"action": "act"},
        headers={"origin": "https://evil.example"},
    )
    assert response.status_code == 403


# ---------------------------------------------------------------- decisions


def test_decision_validation_and_updates(client, conn):
    rec_id = conn.execute("SELECT id FROM recommendations LIMIT 1").fetchone()[0]
    assert client.post(f"/decisions/{rec_id}", data={"action": "sideways"}).status_code == 400
    assert client.post("/decisions/999999", data={"action": "act"}).status_code == 404

    ok = client.post(
        f"/decisions/{rec_id}",
        data={"action": "act", "size_pct": "abc", "fill_price": "", "note": "text"},
        follow_redirects=False,
    )
    assert ok.status_code == 303
    row = conn.execute("SELECT * FROM decisions WHERE rec_id = ?", (rec_id,)).fetchone()
    assert row["action"] == "act"
    assert row["size_pct" if "size_pct" in row.keys() else "theoretical_size_pct"] is None
    assert row["fill_price"] is None

    again = client.post(f"/decisions/{rec_id}", data={"action": "pass"}, follow_redirects=False)
    assert again.status_code == 303
    assert conn.execute("SELECT COUNT(*) FROM decisions WHERE rec_id = ?", (rec_id,)).fetchone()[0] == 1


# ---------------------------------------------------------------- imports


def test_upload_rejects_oversized_files(client, monkeypatch):
    monkeypatch.setattr("foollab.web.app.MAX_UPLOAD_BYTES", 8)
    response = client.post(
        "/import/upload",
        files={"file": ("big.mbox", b"x" * 20)},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert "Upload+refused" in response.headers["location"]


def test_upload_failure_is_reported(client, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("bad mbox")

    monkeypatch.setattr("foollab.web.app.ingest_mbox", boom)
    response = client.post(
        "/import/upload",
        files={"file": ("x.mbox", b"From: a\n\nbody\n")},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert "Import%20failed" in response.headers["location"]


def test_csv_import_route_success_and_failure(client):
    ok = client.post(
        "/import/csv",
        data={"csv_text": "date,ticker,action\n2024-01-02,ZZZ,buy\n"},
        follow_redirects=False,
    )
    assert ok.status_code == 303
    bad = client.post("/import/csv", data={"csv_text": ""}, follow_redirects=False)
    assert bad.status_code == 303
    assert "CSV%20import%20failed" in bad.headers["location"]


# ---------------------------------------------------------------- charts


def test_interval_dots_edge_rows():
    rows = [
        {"label": "", "key": "keyed", "n": 12, "tickers": 5, "hit_rate": 0.5, "ci_low": 0.3, "ci_high": 0.7,
         "promotable": False},
        {"label": "no-rate", "key": "x", "n": 12, "tickers": 5, "hit_rate": None},
        {"label": "no-ci", "key": "y", "n": 12, "tickers": 5, "hit_rate": 0.4, "ci_low": None, "ci_high": None},
    ]
    svg = charts.interval_dots(rows, 0.5)
    assert "not promotable" in svg
    assert charts.interval_dots([], 0.5).count("<svg") == 1


def test_waterfall_branches():
    assert "No model contributions" in charts.waterfall([])
    svg = charts.waterfall(
        [
            {"label": "a very long feature label that must be truncated", "contribution": 5.0},
            {"label": "down", "contribution": -0.4},
            {"label": "tiny", "contribution": 0.0},
        ],
        width=200,
        height=60,
    )
    assert "…" in svg
    assert svg.count("<rect") >= 2


def test_fold_timeline_branches():
    assert "No scored folds" in charts.fold_timeline([])
    assert "No scored folds" in charts.fold_timeline([{"n_train": 1}])
    folds = [
        {"test_start": "2024-01-01", "test_end": "2024-03-01", "n_train": 30, "n_test": 5},
        {"test_start": "2024-03-01", "test_end": "2024-06-01"},
    ]
    assert "fold 1" in charts.fold_timeline(folds)


def test_calibration_and_funnel_branches():
    assert "No resolved predictions" in charts.calibration([])
    assert "No resolved predictions" in charts.calibration([{"mean_prediction": None}])
    assert "No data" in charts.funnel([])
    assert "pipeline funnel" in charts.funnel([("a", 0), ("b", 3)])
    assert "predicted" in charts.calibration([{"mean_prediction": 0.5, "hit_rate": 0.5, "n": 3}])


def test_price_timeline_branches():
    assert "No usable price history" in charts.price_timeline([], None)
    bars = [
        {"date": "2024-01-02", "close": 10, "adj_close": 10},
        {"date": "2024-01-03", "close": 11, "adj_close": 11},
        {"date": "2024-01-04", "close": 12, "adj_close": 12},
    ]
    assert "entry" not in charts.price_timeline(bars, None)
    assert "entry" in charts.price_timeline(bars, "2024-01-03")
    # an entry date beyond the series draws no marker
    assert "entry" not in charts.price_timeline(bars, "2030-01-01")
    # a benchmark is drawn as a second polyline
    assert charts.price_timeline(bars, "2024-01-03", benchmark=bars).count("polyline") == 2
