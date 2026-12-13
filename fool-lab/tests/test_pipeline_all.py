"""The weekly sequence, with the network steps stubbed out."""

from __future__ import annotations

import contextlib
from datetime import date, timedelta

from foollab.db import session
from foollab.ingest.csv_import import import_csv_text
from foollab.pipeline import STEP_IDS, run_step, status


def seed(conn) -> None:
    rows = ["date,ticker,action,company,service,analyst"]
    start = date(2022, 1, 3)
    for index in range(40):
        rows.append(f"{(start + timedelta(days=index * 21)).isoformat()},AAPL,buy,Apple,stock_advisor,Ron Gross")
    import_csv_text(conn, "\n".join(rows) + "\n")


def test_weekly_runs_every_step_and_records_it(monkeypatch, conn, settings):
    seed(conn)
    # News would call the network; the sequence only needs the step to run.
    monkeypatch.setattr(
        "foollab.pipeline.fetch_many",
        lambda conn, items: {"fetched": 0, "inserted": 0, "errors": 0},
    )
    counts = run_step("all", settings)
    assert set(counts) >= {"parse", "prices", "news", "build", "train", "rank"}
    assert counts["sync"]["skipped"]  # IMAP is not configured in the fixture

    with session(settings.db_path) as fresh:
        state = status(fresh)
    for step in STEP_IDS:
        if step in {"sync", "demo"}:  # sync is skipped without IMAP; demo is manual
            continue
        last = next(item["last"] for item in state["steps"] if item["id"] == step)
        assert last["status"] == "ok", (step, last)


def test_a_failing_step_is_recorded_with_its_error(conn, settings, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("provider exploded")

    monkeypatch.setattr("foollab.pipeline.sync_imap", boom)
    settings.imap_host = "imap.example.com"
    settings.imap_user = "user"
    settings.imap_password = "secret"
    with contextlib.suppress(RuntimeError):
        run_step("sync", settings)
    with session(settings.db_path) as fresh:
        row = fresh.execute(
            "SELECT * FROM pipeline_runs WHERE step = 'sync' ORDER BY id DESC LIMIT 1"
        ).fetchone()
    assert row["status"] == "failed"
    assert "provider exploded" in row["error"]
