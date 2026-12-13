"""SQLite storage: schema, connection helpers, and small query utilities.

The schema is intentionally boring and append-mostly so that re-running the
pipeline is cheap: emails are deduplicated by Message-ID, recommendations by
(email, ticker, action), prices by (ticker, date), and derived tables are
rebuilt on demand.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

SCHEMA_VERSION = 2

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS emails (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id TEXT UNIQUE,
    received_at TEXT NOT NULL,
    sender TEXT,
    subject TEXT,
    body TEXT,
    raw_path TEXT,
    source TEXT NOT NULL,
    parsed INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_emails_received ON emails(received_at);

CREATE TABLE IF NOT EXISTS recommendations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email_id INTEGER REFERENCES emails(id) ON DELETE CASCADE,
    ticker TEXT NOT NULL,
    company TEXT,
    service TEXT,
    action TEXT NOT NULL,
    rec_date TEXT NOT NULL,
    analyst TEXT,
    confidence REAL NOT NULL DEFAULT 0,
    evidence TEXT,
    status TEXT NOT NULL DEFAULT 'open',
    notes TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(email_id, ticker, action)
);

CREATE INDEX IF NOT EXISTS idx_recs_date ON recommendations(rec_date);
CREATE INDEX IF NOT EXISTS idx_recs_ticker ON recommendations(ticker);

CREATE TABLE IF NOT EXISTS prices (
    ticker TEXT NOT NULL,
    date TEXT NOT NULL,
    open REAL,
    high REAL,
    low REAL,
    close REAL,
    adj_close REAL,
    volume REAL,
    source TEXT,
    PRIMARY KEY (ticker, date)
);

CREATE TABLE IF NOT EXISTS features (
    rec_id INTEGER PRIMARY KEY REFERENCES recommendations(id) ON DELETE CASCADE,
    as_of TEXT NOT NULL,
    entry_date TEXT,
    feature_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS labels (
    rec_id INTEGER NOT NULL REFERENCES recommendations(id) ON DELETE CASCADE,
    horizon_days INTEGER NOT NULL,
    entry_date TEXT,
    exit_date TEXT,
    fwd_return REAL,
    benchmark_return REAL,
    alpha REAL,
    beat INTEGER,
    max_drawdown REAL,
    PRIMARY KEY (rec_id, horizon_days)
);

CREATE TABLE IF NOT EXISTS news (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker TEXT NOT NULL,
    published_at TEXT NOT NULL,
    title TEXT NOT NULL,
    url TEXT UNIQUE,
    source TEXT,
    sentiment REAL,
    fetched_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_news_ticker_date ON news(ticker, published_at);

CREATE TABLE IF NOT EXISTS predictions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rec_id INTEGER NOT NULL REFERENCES recommendations(id) ON DELETE CASCADE,
    horizon_days INTEGER NOT NULL,
    model_run_id INTEGER NOT NULL REFERENCES runs(id),
    probability REAL NOT NULL,
    expected_alpha REAL,
    base_rate REAL,
    calibration_gap REAL,
    features_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    outcome_alpha REAL,
    resolved_at TEXT,
    UNIQUE(rec_id, horizon_days, model_run_id)
);

CREATE INDEX IF NOT EXISTS idx_predictions_open ON predictions(resolved_at);

CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rec_id INTEGER NOT NULL UNIQUE REFERENCES recommendations(id) ON DELETE CASCADE,
    action TEXT NOT NULL,
    theoretical_size_pct REAL,
    fill_price REAL,
    fill_shares REAL,
    fill_date TEXT,
    note TEXT,
    decided_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pipeline_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    step TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,
    counts TEXT,
    error TEXT
);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    created_at TEXT NOT NULL,
    params TEXT,
    metrics TEXT,
    artifact TEXT
);

CREATE TABLE IF NOT EXISTS vault_secrets (
    name TEXT PRIMARY KEY,
    nonce BLOB NOT NULL,
    ciphertext BLOB NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def connect(db_path: Path | str) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.execute(
        "INSERT INTO meta(key, value) VALUES('schema_version', ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (str(SCHEMA_VERSION),),
    )
    conn.commit()


@contextmanager
def session(db_path: Path | str) -> Iterator[sqlite3.Connection]:
    """Open a connection, commit on success, roll back on error, always close."""
    conn = connect(db_path)
    try:
        init_db(conn)
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def rows(conn: sqlite3.Connection, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
    return list(conn.execute(sql, args).fetchall())


def one(conn: sqlite3.Connection, sql: str, args: tuple = ()) -> sqlite3.Row | None:
    return conn.execute(sql, args).fetchone()
