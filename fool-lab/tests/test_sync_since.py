"""Backfilling older mail from a past date."""

from __future__ import annotations

from datetime import date, timedelta
from urllib.parse import unquote

from fastapi.testclient import TestClient

from foollab import pipeline
from foollab.db import session
from foollab.web.app import create_app


def test_sync_step_passes_since_and_records_the_backfill(settings, monkeypatch):
    captured = {}

    def fake_sync(conn, settings, *, limit=2000, since=None):
        captured["since"] = since
        return {"fetched": 3, "inserted": 2, "recommendations": 1, "since": since.isoformat()}

    monkeypatch.setattr(pipeline, "sync_imap", fake_sync)
    counts = pipeline.run_step("sync", settings, since=date(2020, 1, 2))
    assert captured["since"] == date(2020, 1, 2)
    assert counts["since"] == "2020-01-02"
    with session(settings.db_path) as conn:
        row = conn.execute(
            "SELECT status, counts FROM pipeline_runs WHERE step = 'sync' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        assert row["status"] == "ok"
        assert "2020-01-02" in row["counts"]


def test_sync_step_without_since_keeps_the_newest_limit(settings, monkeypatch):
    captured = {}

    def fake_sync(conn, settings, *, limit=2000, since=None):
        captured.update(limit=limit, since=since)
        return {"fetched": 0}

    monkeypatch.setattr(pipeline, "sync_imap", fake_sync)
    pipeline.run_step("sync", settings)
    assert captured == {"limit": 2000, "since": None}


def test_pipeline_page_offers_a_backfill_form(settings):
    page = TestClient(create_app(settings)).get("/pipeline").text
    assert "Backfill older mail" in page
    assert 'action="/pipeline/run/sync"' in page
    assert 'name="since"' in page


def test_sync_since_starts_a_background_run(settings, monkeypatch):
    import foollab.web.app as web_app

    captured = {}

    def fake_start(step, settings, *, since=None):
        captured.update(step=step, since=since)

    monkeypatch.setattr(web_app, "start_step", fake_start)
    response = TestClient(create_app(settings)).post(
        "/pipeline/run/sync", data={"since": "2020-01-02"}, follow_redirects=False
    )
    assert response.status_code == 303
    assert captured == {"step": "sync", "since": date(2020, 1, 2)}


def test_sync_since_rejects_invalid_and_future_dates(settings, monkeypatch):
    import foollab.web.app as web_app

    def fake_start(*args, **kwargs):
        raise AssertionError("a rejected date must not start a run")

    monkeypatch.setattr(web_app, "start_step", fake_start)
    client = TestClient(create_app(settings))
    cases = [
        ("2020-13-01", "invalid"),
        ((date.today() + timedelta(days=1)).isoformat(), "past"),
    ]
    for value, needle in cases:
        response = client.post("/pipeline/run/sync", data={"since": value}, follow_redirects=False)
        assert response.status_code == 303
        assert needle in unquote(response.headers["location"])
