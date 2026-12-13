"""CSV import and manual entry.

Accepted columns (case-insensitive, extra columns ignored):
    date, ticker, action, company, service, analyst

`date` accepts YYYY-MM-DD or an ISO timestamp. This is the escape hatch for
anything the email parser cannot handle, and the way to add history when the
mailbox no longer has the original messages.
"""

from __future__ import annotations

import csv
import io
import sqlite3
from datetime import UTC, date, datetime

from ..parser import Evidence, ParsedRecommendation
from . import store_email, store_recommendation

REQUIRED = {"date", "ticker", "action"}
ACTIONS = {"buy", "add", "sell", "trim", "hold"}


def _normalize_date(value: str) -> str:
    value = (value or "").strip()
    if not value:
        raise ValueError("empty date")
    # Only unambiguous forms: 04/05/2024 could be April or May, and guessing
    # silently moves a recommendation by months.
    for fmt in ("%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(value[:10], fmt).date().isoformat()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC).date().isoformat()
    except ValueError as exc:
        raise ValueError(f"unrecognized date: {value!r}") from exc


def import_rows(conn: sqlite3.Connection, rows: list[dict[str, str]]) -> dict[str, int]:
    """Import normalized rows (dicts) as manual recommendations."""
    stats = {"rows": 0, "created": 0, "skipped": 0, "errors": 0}
    for row in rows:
        stats["rows"] += 1
        try:
            ticker = (row.get("ticker") or "").strip().upper()
            action = (row.get("action") or "").strip().lower()
            if not ticker or action not in ACTIONS:
                stats["skipped"] += 1
                continue
            rec_date = _normalize_date(row.get("date", ""))
            parsed = ParsedRecommendation(
                ticker=ticker,
                action=action,
                service=(row.get("service") or "").strip() or None,
                company=(row.get("company") or "").strip() or None,
                analyst=(row.get("analyst") or "").strip() or None,
                confidence=1.0,
                evidence=[Evidence("source", "manual CSV import")],
            )
            # Manual rows get a synthetic placeholder email so the foreign key
            # holds and re-importing the same CSV stays idempotent.
            email_id, _ = store_email(
                conn,
                message_id=f"manual:{rec_date}:{ticker}:{action}",
                received_at=rec_date,
                sender="manual",
                subject=f"Manual entry: {ticker} {action}",
                body="",
                source="manual",
            )
            created = store_recommendation(conn, email_id=email_id, rec_date=rec_date, parsed=parsed)
            if created:
                stats["created"] += 1
            else:
                stats["skipped"] += 1
        except Exception:
            stats["errors"] += 1
    conn.commit()
    return stats


def import_csv_text(conn: sqlite3.Connection, text: str) -> dict[str, int]:
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise ValueError("CSV has no header row")
    fields = {name.lower().strip(): name for name in reader.fieldnames if name}
    missing = REQUIRED - set(fields)
    if missing:
        raise ValueError(f"CSV is missing required columns: {', '.join(sorted(missing))}")
    rows = []
    for raw in reader:
        rows.append({str(k).lower().strip(): (v or "") for k, v in raw.items() if k})
    return import_rows(conn, rows)


def sample_csv() -> str:
    today = date.today().isoformat()
    return (
        "date,ticker,action,company,service,analyst\n"
        f"{today},AAPL,buy,Apple,stock_advisor,Ron Gross\n"
    )
