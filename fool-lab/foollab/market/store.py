"""Price storage: fetch through the provider chain, cache in SQLite, read back."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from ..config import Settings
from .providers import Bar, Provider, ProviderError, provider_chain


@dataclass
class FetchReport:
    ticker: str
    source: str | None
    inserted: int
    error: str | None = None


def upsert_bars(conn: sqlite3.Connection, bars: list[Bar]) -> int:
    if not bars:
        return 0
    before = conn.total_changes
    conn.executemany(
        "INSERT INTO prices(ticker, date, open, high, low, close, adj_close, volume, source)"
        " VALUES(?,?,?,?,?,?,?,?,?)"
        " ON CONFLICT(ticker, date) DO UPDATE SET"
        " open=excluded.open, high=excluded.high, low=excluded.low, close=excluded.close,"
        " adj_close=excluded.adj_close, volume=excluded.volume, source=excluded.source",
        [bar.as_tuple() for bar in bars],
    )
    return conn.total_changes - before


def coverage(conn: sqlite3.Connection, ticker: str) -> tuple[str | None, str | None, int]:
    row = conn.execute(
        "SELECT MIN(date) AS lo, MAX(date) AS hi, COUNT(*) AS n FROM prices WHERE ticker = ?",
        (ticker.upper(),),
    ).fetchone()
    return row["lo"], row["hi"], row["n"]


def get_bars(conn: sqlite3.Connection, ticker: str, start: date | None = None, end: date | None = None) -> list[dict]:
    sql = "SELECT * FROM prices WHERE ticker = ?"
    args: list = [ticker.upper()]
    if start:
        sql += " AND date >= ?"
        args.append(start.isoformat())
    if end:
        sql += " AND date <= ?"
        args.append(end.isoformat())
    sql += " ORDER BY date"
    return [dict(row) for row in conn.execute(sql, args).fetchall()]


def ensure_history(
    conn: sqlite3.Connection,
    ticker: str,
    start: date,
    end: date,
    settings: Settings,
    *,
    allow_network: bool = True,
    providers: list[Provider] | None = None,
) -> FetchReport:
    """Make sure `ticker` has bars in [start, end], fetching only if not covered.

    Coverage is judged loosely (a week of slack) because the market has holidays
    and providers differ by a day at the edges. A provider failure is reported,
    not raised, so one bad ticker cannot stop a whole refresh.
    """
    ticker = ticker.upper()
    allow_synthetic = settings.price_source.lower() == "synthetic"
    sources = {
        row["source"] for row in conn.execute(
            "SELECT DISTINCT source FROM prices WHERE ticker = ?", (ticker,)
        ).fetchall()
    }
    lo, hi, count = coverage(conn, ticker)
    slack = timedelta(days=7)
    cached_is_useable = count > 0 and (allow_synthetic or sources != {"synthetic"})
    if lo and hi and cached_is_useable:
        lo_date = datetime.strptime(lo, "%Y-%m-%d").date()
        hi_date = datetime.strptime(hi, "%Y-%m-%d").date()
        if lo_date <= start + slack and hi_date >= end - slack:
            return FetchReport(ticker, "cache", 0)

    chain = providers or provider_chain(source=settings.price_source, csv_dir=settings.data_dir / "prices", allow_network=allow_network)
    errors: list[str] = []
    for provider in chain:
        try:
            bars = provider.fetch_daily(ticker, start, end)
        except ProviderError as exc:
            errors.append(str(exc))
            continue
        except Exception as exc:  # defensive: a provider bug must not abort the run
            errors.append(f"{provider.name}: {exc}")
            continue
        if provider.name != "synthetic":
            # Synthetic rows must not survive beside real ones: a mixed series
            # would be refused by the dataset and never refetched.
            conn.execute("DELETE FROM prices WHERE ticker = ? AND source = 'synthetic'", (ticker,))
        inserted = upsert_bars(conn, bars)
        conn.commit()
        return FetchReport(ticker, provider.name, inserted)
    return FetchReport(ticker, None, 0, error="; ".join(errors) or "no provider supplied data")


def ensure_many(
    conn: sqlite3.Connection,
    tickers: list[str],
    start: date,
    end: date,
    settings: Settings,
    *,
    allow_network: bool = True,
    providers: list[Provider] | None = None,
) -> list[FetchReport]:
    reports = []
    for ticker in sorted({t.upper() for t in tickers if t}):
        reports.append(
            ensure_history(
                conn, ticker, start, end, settings, allow_network=allow_network, providers=providers
            )
        )
    return reports


def latest_date(conn: sqlite3.Connection, ticker: str) -> str | None:
    row = conn.execute("SELECT MAX(date) AS d FROM prices WHERE ticker = ?", (ticker.upper(),)).fetchone()
    return row["d"] if row else None


def is_synthetic(conn: sqlite3.Connection, ticker: str) -> bool:
    row = conn.execute(
        "SELECT source, COUNT(*) AS n FROM prices WHERE ticker = ? GROUP BY source ORDER BY n DESC LIMIT 1",
        (ticker.upper(),),
    ).fetchone()
    return bool(row and row["source"] == "synthetic")
