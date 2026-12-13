"""Analysis and web smoke tests."""

from __future__ import annotations

from datetime import date, timedelta

from fastapi.testclient import TestClient

from foollab.analysis import bucket_stats, summarize, wilson_interval
from foollab.dataset import build_dataset, load_panel
from foollab.ingest.csv_import import import_csv_text
from foollab.web.app import create_app

TICKERS = ["AAPL", "MSFT", "NVDA", "SHOP", "NET"]


def seed(conn, count: int = 30) -> None:
    rows = ["date,ticker,action,company,service,analyst"]
    start = date(2021, 6, 1)
    for index in range(count):
        rec_date = start + timedelta(days=int(index * 30))
        rows.append(f"{rec_date.isoformat()},{TICKERS[index % len(TICKERS)]},buy,X,stock_advisor,Ron Gross")
    import_csv_text(conn, "\n".join(rows) + "\n")


def test_wilson_interval_brackets_the_rate():
    low, high = wilson_interval(30, 100)
    assert low < 0.30 < high
    assert 0 <= low <= high <= 1


def test_bucket_stats_handle_empty_groups():
    stats = bucket_stats([], key="empty")
    assert stats["n"] == 0
    assert stats["hit_rate"] is None


def test_summarize_reports_insufficient_data(conn, settings):
    seed(conn, count=6)
    build_dataset(conn, settings, allow_network=False)
    result = summarize(load_panel(conn, 252), settings, 252)
    assert result["verdict"]["level"] in {"insufficient", "none"}


def test_web_pages_render(conn, settings):
    seed(conn, count=30)
    build_dataset(conn, settings, allow_network=False)
    from foollab.model import train

    train(conn, settings, 252, minimum=20)
    client = TestClient(create_app(settings))
    for path in [
        "/today",
        "/recommendations",
        "/outcomes",
        "/model",
        "/pipeline",
        "/api/summary",
        "/api/shadowbook",
    ]:
        response = client.get(path)
        assert response.status_code == 200, path
    rec_id = conn.execute("SELECT id FROM recommendations LIMIT 1").fetchone()[0]
    assert client.get(f"/recommendations/{rec_id}").status_code == 200
    assert client.get("/recommendations/999999").status_code == 200
    assert client.get("/api/ranking").status_code == 200
    assert client.get("/api/pipeline/status").status_code == 200
    # Legacy routes redirect rather than 404.
    assert client.get("/analysis", follow_redirects=False).status_code == 307
