"""Ingestion: store emails, parse them, and keep recommendations deduplicated."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

from ..parser import ParsedRecommendation, parse_email
from ..text import html_to_text


def _iso_date(value: datetime | None) -> str:
    if value is None:
        return datetime.now(tz=UTC).date().isoformat()
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).date().isoformat()


def parse_date_header(raw: str | None) -> str:
    if not raw:
        return _iso_date(None)
    try:
        return _iso_date(parsedate_to_datetime(raw))
    except (TypeError, ValueError):
        return _iso_date(None)


def store_email(
    conn: sqlite3.Connection,
    *,
    message_id: str | None,
    received_at: str,
    sender: str | None,
    subject: str | None,
    body: str | None,
    source: str,
    raw_path: str | None = None,
) -> tuple[int, bool]:
    """Insert an email unless its Message-ID is already known.

    Returns (email id, inserted?). Emails without a Message-ID still insert;
    re-running an mbox import then creates duplicates, which the CLI warns about.
    """
    now = datetime.now(tz=UTC).isoformat(timespec="seconds")
    if message_id:
        existing = conn.execute("SELECT id FROM emails WHERE message_id = ?", (message_id,)).fetchone()
        if existing:
            return int(existing["id"]), False
    cursor = conn.execute(
        "INSERT INTO emails(message_id, received_at, sender, subject, body, raw_path, source, parsed, created_at)"
        " VALUES(?,?,?,?,?,?,?,0,?)",
        (message_id, received_at, sender, subject, body, raw_path, source, now),
    )
    return int(cursor.lastrowid), True


def store_recommendation(
    conn: sqlite3.Connection,
    *,
    email_id: int,
    rec_date: str,
    parsed: ParsedRecommendation,
) -> int | None:
    now = datetime.now(tz=UTC).isoformat(timespec="seconds")
    existing = conn.execute(
        "SELECT id FROM recommendations WHERE email_id = ? AND ticker = ? AND action = ?",
        (email_id, parsed.ticker, parsed.action),
    ).fetchone()
    if existing:
        return None
    cursor = conn.execute(
        "INSERT INTO recommendations(email_id, ticker, company, service, action, rec_date, analyst,"
        " confidence, evidence, status, created_at) VALUES(?,?,?,?,?,?,?,?,?, 'open', ?)",
        (
            email_id,
            parsed.ticker,
            parsed.company,
            parsed.service,
            parsed.action,
            rec_date,
            parsed.analyst,
            parsed.confidence,
            json.dumps(parsed.evidence_dicts(), ensure_ascii=False),
            now,
        ),
    )
    return int(cursor.lastrowid)


def parse_email_row(conn: sqlite3.Connection, row: sqlite3.Row) -> list[int]:
    """Parse one stored email and insert its recommendation(s).

    `emails.parsed` is 0 (never processed), 1 (produced a recommendation), or
    2 (processed, nothing found). The UI uses that split to show the mail the
    parser could not turn into a call, which is the mail worth reviewing.
    """
    parsed = parse_email(row["subject"] or "", row["sender"] or "", row["body"] or "")
    created: list[int] = []
    if parsed is not None:
        rec_id = store_recommendation(conn, email_id=int(row["id"]), rec_date=row["received_at"], parsed=parsed)
        if rec_id:
            created.append(rec_id)
    has_recommendation = conn.execute(
        "SELECT COUNT(*) FROM recommendations WHERE email_id = ?", (row["id"],)
    ).fetchone()[0]
    conn.execute("UPDATE emails SET parsed = ? WHERE id = ?", (1 if has_recommendation else 2, row["id"]))
    return created


def reprocess(conn: sqlite3.Connection, *, only_unparsed: bool = False) -> dict[str, int]:
    sql = "SELECT * FROM emails"
    if only_unparsed:
        sql += " WHERE parsed = 0"
    rows = conn.execute(sql).fetchall()
    created = 0
    for row in rows:
        created += len(parse_email_row(conn, row))
    conn.commit()
    return {"emails": len(rows), "created": created}


def body_from_message(message) -> str:
    """Extract the best available text body from an email.message.Message."""
    plain: str | None = None
    html: str | None = None
    if message.is_multipart():
        for part in message.walk():
            content_type = part.get_content_type()
            disposition = str(part.get("Content-Disposition") or "")
            if "attachment" in disposition.lower():
                continue
            if content_type not in {"text/plain", "text/html"}:
                continue
            payload = part.get_payload(decode=True)
            if payload is None:
                continue
            charset = part.get_content_charset() or "utf-8"
            try:
                text = payload.decode(charset, errors="replace")
            except (LookupError, UnicodeError):
                text = payload.decode("utf-8", errors="replace")
            if content_type == "text/plain" and plain is None:
                plain = text
            elif content_type == "text/html" and html is None:
                html = text
    else:
        payload = message.get_payload(decode=True)
        if payload is not None:
            charset = message.get_content_charset() or "utf-8"
            text = payload.decode(charset, errors="replace")
            if message.get_content_type() == "text/html":
                html = text
            else:
                plain = text
    if plain and len(plain.strip()) >= 40:
        return plain.strip()
    if html:
        return html_to_text(html)
    return (plain or "").strip()
