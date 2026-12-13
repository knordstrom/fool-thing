"""The demo as a pipeline step, including the button on Today."""

from __future__ import annotations

import time

from fastapi.testclient import TestClient

from foollab.db import session
from foollab.pipeline import STEP_IDS, run_step, status
from foollab.web.app import create_app


def test_demo_is_a_pipeline_step(settings):
    with session(settings.db_path) as conn:
        ids = [step["id"] for step in status(conn)["steps"]]
    assert "demo" in STEP_IDS
    assert ids[-1] == "demo"


def test_demo_step_seeds_and_records_its_run(settings, demo_prices):
    counts = run_step("demo", settings)
    assert counts["recommendations"] == 120
    assert counts["prices"]["tickers"] == 13
    assert isinstance(counts["models"], dict)
    with session(settings.db_path) as conn:
        rows = conn.execute("SELECT status, counts FROM pipeline_runs WHERE step = 'demo'").fetchall()
        assert rows and rows[-1]["status"] == "ok"
        assert conn.execute("SELECT COUNT(*) FROM recommendations").fetchone()[0] == 120


def test_demo_step_survives_its_own_cleanup(settings, demo_prices):
    run_step("demo", settings)
    run_step("demo", settings)
    with session(settings.db_path) as conn:
        # the second run must not delete its own in-flight row, and cleanup keeps
        # the total stable instead of accumulating demo runs
        assert conn.execute("SELECT COUNT(*) FROM pipeline_runs WHERE step = 'demo'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM recommendations").fetchone()[0] == 120


def test_today_has_a_demo_button_and_it_runs(settings, demo_prices):
    client = TestClient(create_app(settings))
    page = client.get("/today").text
    assert 'action="/pipeline/run/demo"' in page
    assert "Load demo" in page

    response = client.post("/pipeline/run/demo", follow_redirects=False)
    assert response.status_code == 303

    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        with session(settings.db_path) as conn:
            row = conn.execute(
                "SELECT status FROM pipeline_runs WHERE step = 'demo' ORDER BY id DESC LIMIT 1"
            ).fetchone()
            count = conn.execute("SELECT COUNT(*) FROM recommendations").fetchone()[0]
        if row and row["status"] == "ok" and count:
            break
        time.sleep(0.5)
    assert row["status"] == "ok"
    assert count == 120
