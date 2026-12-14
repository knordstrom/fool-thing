"""Pipeline steps, their run records, and a tiny background runner.

The web UI needs three things the CLI never did: a record of what each step did
and when, a way to run a step without blocking the request, and a status the page
can poll. All three live here so the CLI and the browser exercise the same code.

A run is a row in `pipeline_runs`: inserted as `running`, updated to `ok` or
`failed` with its counts or error. Only one run may be active at a time; the
second request is told the pipeline is busy rather than being queued.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import UTC, date, datetime, timedelta

from .config import Settings
from .dataset import build_dataset
from .db import session
from .ingest import reprocess
from .ingest.imap_sync import sync_imap
from .market.store import ensure_many
from .model import train
from .news import fetch_many
from .ranking import rank

STEPS: list[tuple[str, str, str]] = [
    ("sync", "Sync mail", "Pull matching messages over read-only IMAP"),
    ("parse", "Parse emails", "Re-run the parser over every stored email"),
    ("prices", "Fetch prices", "Fill price history for recommendations and the benchmark"),
    ("news", "Fetch news", "Headlines for open recommendations"),
    ("build", "Build features", "Trailing features, forward labels, prediction resolution"),
    ("train", "Train models", "Purged walk-forward logistic model per horizon"),
    ("rank", "Score open calls", "Rank open calls and freeze their predictions"),
    ("demo", "Load demo data", "Fetch real historical prices and rebuild the demo recommendations"),
]
STEP_IDS = [step for step, _, _ in STEPS]
# The weekly job is one recorded run that executes the safe sequence in order.
SAFE_SEQUENCE = ["sync", "parse", "prices", "news", "build", "train", "rank"]

_LOCK = threading.Lock()
_ACTIVE: str | None = None


class PipelineBusy(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(tz=UTC).isoformat(timespec="seconds")


def run_step(step: str, settings: Settings, *, since: date | None = None) -> dict:
    """Execute one step synchronously and record it. Returns its counts.

    `since` only applies to the sync step: it backfills mail from that date.
    """
    if step not in [*STEP_IDS, "all"]:
        raise ValueError(f"unknown step {step!r}")

    with _LOCK:
        global _ACTIVE
        if _ACTIVE is not None:
            raise PipelineBusy(f"{_ACTIVE} is already running")
        _ACTIVE = step

    try:
        return _recorded(step, settings, since)
    finally:
        with _LOCK:
            _ACTIVE = None


def _recorded(step: str, settings: Settings, since: date | None = None) -> dict:
    """Run one step inside its own pipeline_runs row."""
    with session(settings.db_path) as conn:
        cursor = conn.execute(
            "INSERT INTO pipeline_runs(step, started_at, status) VALUES(?,?, 'running')",
            (step, _now()),
        )
        run_id = int(cursor.lastrowid)
        conn.commit()
    try:
        counts = _dispatch(step, settings, since)
    except Exception as exc:  # recorded, then re-raised to the caller
        _finish(settings, run_id, "failed", {}, str(exc)[:500])
        raise
    _finish(settings, run_id, "ok", counts, None)
    return counts


def _finish(settings: Settings, run_id: int, status: str, counts: dict, error: str | None) -> None:
    with session(settings.db_path) as conn:
        conn.execute(
            "UPDATE pipeline_runs SET finished_at = ?, status = ?, counts = ?, error = ? WHERE id = ?",
            (_now(), status, json.dumps(counts, default=str), error, run_id),
        )
        conn.commit()


def _dispatch(step: str, settings: Settings, since: date | None = None) -> dict:
    if step == "all":
        results: dict[str, dict] = {}
        for inner in SAFE_SEQUENCE:
            # A user who imports mbox/CSV instead of IMAP should still be able to
            # run the weekly job; only the sync step is skipped. Credentials may
            # come from the vault, so ask the database, not just the environment.
            if inner == "sync":
                from .vault import resolve_imap

                with session(settings.db_path) as conn:
                    if resolve_imap(conn, settings) is None:
                        results[inner] = {"skipped": "IMAP is not configured"}
                        continue
            results[inner] = _recorded(inner, settings)
        return results
    if step == "sync":
        with session(settings.db_path) as conn:
            return sync_imap(conn, settings, limit=2000, since=since)
    if step == "parse":
        with session(settings.db_path) as conn:
            return reprocess(conn, only_unparsed=False)
    if step == "prices":
        with session(settings.db_path) as conn:
            rows = conn.execute(
                "SELECT ticker, MIN(rec_date) AS first, MAX(rec_date) AS last"
                " FROM recommendations GROUP BY ticker"
            ).fetchall()
            if not rows:
                return {"tickers": 0, "note": "no recommendations yet"}
            start = date.fromisoformat(min(row["first"] for row in rows)) - timedelta(days=420)
            end = min(
                date.fromisoformat(max(row["last"] for row in rows)) + timedelta(days=int(max(settings.horizons) * 1.5)),
                date.today(),
            )
            reports = ensure_many(
                conn, [row["ticker"] for row in rows] + [settings.benchmark], start, end, settings
            )
        failed = [item.ticker for item in reports if item.error]
        return {
            "tickers": len(reports),
            "ok": len(reports) - len(failed),
            "failed": failed,
        }
    if step == "news":
        with session(settings.db_path) as conn:
            rows = conn.execute("SELECT DISTINCT ticker, company FROM recommendations WHERE status = 'open'").fetchall()
            return fetch_many(conn, [(row["ticker"], row["company"]) for row in rows])
    if step == "build":
        with session(settings.db_path) as conn:
            report = build_dataset(conn, settings)
        return report.as_dict()
    if step == "train":
        results = {}
        with session(settings.db_path) as conn:
            for horizon in settings.horizons:
                result = train(conn, settings, horizon)
                results[str(horizon)] = {"ok": result.ok, "n": result.n, "reason": result.reason}
        return results
    if step == "rank":
        with session(settings.db_path) as conn:
            result = rank(conn, settings, horizon=settings.default_horizon, limit=500)
            return {
                "open": result["total_open"],
                "scored": sum(1 for item in result["items"] if item["probability"] is not None),
                "model": result["model"]["available"],
            }
    if step == "demo":
        from .demo import load_demo

        with session(settings.db_path) as conn:
            stats = load_demo(conn, settings)
        return {
            "recommendations": stats["recommendations"],
            "open_calls": stats["open_calls"],
            "prices": stats["prices"],
            "models": stats["models"],
        }
    raise ValueError(f"unknown step {step!r}")


def run_all(settings: Settings) -> dict:
    """Run the weekly sequence synchronously (used by the CLI and the script)."""
    return run_step("all", settings)


def start_step(step: str, settings: Settings, *, since: date | None = None) -> threading.Thread:
    """Run a step in a daemon thread; the caller returns immediately."""
    thread = threading.Thread(
        target=_run_safely, args=(step, settings, since), daemon=True, name=f"pipeline-{step}"
    )
    thread.start()
    return thread


def _run_safely(step: str, settings: Settings, since: date | None = None) -> None:
    try:
        run_step(step, settings, since=since)
    except PipelineBusy:
        pass
    except Exception:
        # run_step already recorded the failure; the UI reads it from the table.
        pass


def status(conn: sqlite3.Connection) -> dict:
    """Latest run per step plus any active run."""
    latest: dict[str, dict] = {}
    for row in conn.execute("SELECT * FROM pipeline_runs ORDER BY id").fetchall():
        latest[row["step"]] = dict(row)
    active = next((item for item in latest.values() if item["status"] == "running"), None)
    if active and active.get("started_at"):
        started = datetime.fromisoformat(active["started_at"])
        if (datetime.now(tz=UTC) - started).total_seconds() > 1800:
            active = None  # a crashed process left the row behind
    return {
        "active": active,
        "steps": [
            {"id": step, "label": label, "detail": detail, "last": latest.get(step)}
            for step, label, detail in STEPS
        ],
        "busy": active is not None,
    }
