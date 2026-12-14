"""Models are shown again, but every screen states where their rows came from."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

from fastapi.testclient import TestClient

from foollab.dataset import build_dataset
from foollab.ingest.csv_import import import_csv_text
from foollab.model import MODEL_VERSION, train
from foollab.ranking import rank
from foollab.web.app import create_app

TICKERS = ("AAPL", "MSFT")


def seed(conn, count: int = 70) -> None:
    rows = ["date,ticker,action,company,service,analyst"]
    start = date(2021, 1, 4)
    for index in range(count):
        rec_date = start + timedelta(days=index * 18)
        rows.append(f"{rec_date.isoformat()},{TICKERS[index % 2]},buy,X,stock_advisor,Ron Gross")
    import_csv_text(conn, "\n".join(rows) + "\n")


def insert_historical_prices(conn) -> None:
    prices = {"AAPL": 100.0, "MSFT": 200.0, "SPY": 300.0}
    rows = []
    day = date(2020, 1, 1)
    while day <= date(2026, 12, 31):
        if day.weekday() < 5:
            for ticker, price in list(prices.items()):
                prices[ticker] = round(price * 1.0004, 4)
                value = prices[ticker]
                rows.append((ticker, day.isoformat(), value, value, value, value, value, 1_000_000.0, "csv"))
        day += timedelta(days=1)
    conn.executemany(
        "INSERT OR REPLACE INTO prices(ticker, date, open, high, low, close, adj_close, volume, source)"
        " VALUES(?,?,?,?,?,?,?,?,?)",
        rows,
    )
    conn.commit()


def test_the_model_page_labels_a_synthetic_model(conn, settings):
    seed(conn)
    build_dataset(conn, settings, allow_network=False)
    assert train(conn, settings, 252, minimum=10).ok
    page = TestClient(create_app(settings)).get("/model?horizon=252").text
    assert "Synthetic training data" in page
    assert "not evidence" in page
    assert "synthetic" in page


def test_today_marks_a_synthetic_model(conn, settings):
    seed(conn)
    build_dataset(conn, settings, allow_network=False)
    assert train(conn, settings, 252, minimum=10).ok
    page = TestClient(create_app(settings)).get("/today").text
    assert "synthetic model" in page


def test_the_model_page_labels_an_actual_data_model(conn, settings):
    seed(conn)
    insert_historical_prices(conn)
    actual = replace(settings, price_source="csv", allow_synthetic_training=False)
    build_dataset(conn, actual, allow_network=False)
    assert train(conn, actual, 252, minimum=10).ok
    page = TestClient(create_app(actual)).get("/model?horizon=252").text
    assert "Actual market data" in page
    assert "Synthetic training data" not in page


def test_today_marks_an_actual_data_model(conn, settings):
    seed(conn)
    insert_historical_prices(conn)
    actual = replace(settings, price_source="csv", allow_synthetic_training=False)
    build_dataset(conn, actual, allow_network=False)
    assert train(conn, actual, 252, minimum=10).ok
    page = TestClient(create_app(actual)).get("/today").text
    assert "actual-data model" in page


def test_the_model_page_labels_a_legacy_model(conn, settings):
    import json

    conn.execute(
        "INSERT INTO runs(kind, created_at, params, metrics, artifact) VALUES('model','now','{}','{}',?)",
        (json.dumps({"version": MODEL_VERSION - 1, "horizon": 252, "metrics": {"n_test": 5}}),),
    )
    conn.commit()
    page = TestClient(create_app(settings)).get("/model?horizon=252").text
    assert "Legacy model" in page
    assert "unverified" in page


def test_outcomes_flags_synthetic_model_predictions(conn, settings):
    seed(conn)
    recent = date.today() - timedelta(days=10)
    import_csv_text(conn, "date,ticker,action,company,service,analyst\n"
        f"{recent.isoformat()},AAPL,buy,Apple,stock_advisor,Ron Gross\n")
    build_dataset(conn, settings, allow_network=False)
    assert train(conn, settings, 252, minimum=10).ok
    rank(conn, settings, horizon=252, limit=500)
    page = TestClient(create_app(settings)).get("/outcomes?horizon=252").text
    assert "synthetic-trained model" in page
