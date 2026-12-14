"""Read-only IMAP sync: pull matching mail into the local store.

The connection is opened read-only (`select(..., readonly=True)`) and messages
are never marked seen, so the user's mailbox is left exactly as it was.
"""

from __future__ import annotations

import contextlib
import imaplib
import sqlite3
from datetime import date
from email import message_from_bytes
from pathlib import Path

from ..config import Settings
from ..vault import resolve_imap
from . import body_from_message, parse_date_header, parse_email_row, store_email


def _decode_header(value: bytes | str | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8", errors="replace")
        except Exception:
            return value.decode("latin-1", errors="replace")
    return value


_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def imap_date(value: date) -> str:
    """IMAP's locale-independent date form, e.g. 01-Jan-2020."""
    return f"{value.day:02d}-{_MONTHS[value.month - 1]}-{value.year}"


def sync_imap(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    limit: int = 2000,
    since: date | None = None,
) -> dict[str, object]:
    """Fetch messages matching FOOL_LAB_IMAP_SEARCH and store new ones.

    `since` narrows the IMAP search to messages on or after that date, which is
    how an older stretch of the mailbox is backfilled. A backfill fetches the
    whole window rather than the newest `limit` messages, otherwise the oldest
    interested messages would still be the ones left behind.
    """
    credentials = resolve_imap(conn, settings)
    if credentials is None:
        raise RuntimeError(
            "IMAP is not configured. Add credentials on the Vault page, or set "
            "FOOL_LAB_IMAP_HOST, FOOL_LAB_IMAP_USER and FOOL_LAB_IMAP_PASSWORD (an app password) in .env"
        )

    client: imaplib.IMAP4 | imaplib.IMAP4_SSL
    if credentials.ssl:
        client = imaplib.IMAP4_SSL(credentials.host, credentials.port)
    else:
        client = imaplib.IMAP4(credentials.host, credentials.port)

    stats: dict[str, object] = {"fetched": 0, "inserted": 0, "recommendations": 0}
    settings.raw_mail_dir.mkdir(parents=True, exist_ok=True)
    try:
        client.login(credentials.user, credentials.password)
        status, _ = client.select(credentials.folder, readonly=True)
        if status != "OK":
            raise RuntimeError(f"cannot select folder {credentials.folder!r}")

        search = credentials.search
        if since is not None:
            search = f"({search}) SINCE {imap_date(since)}"
        status, data = client.search(None, search)
        if status != "OK":
            raise RuntimeError(f"IMAP search failed: {search!r}")

        ids = (data[0] or b"").split()
        if since is None:
            ids = ids[-limit:]
        else:
            stats["since"] = since.isoformat()
        for num in ids:
            status, parts = client.fetch(num, "(RFC822)")
            if status != "OK" or not parts:
                continue
            raw = None
            for part in parts:
                if isinstance(part, tuple) and isinstance(part[1], bytes):
                    raw = part[1]
                    break
            if raw is None:
                continue
            stats["fetched"] += 1
            message = message_from_bytes(raw)
            message_id = (message.get("Message-ID") or "").strip() or None
            email_id, inserted = store_email(
                conn,
                message_id=message_id,
                received_at=parse_date_header(message.get("Date")),
                sender=message.get("From"),
                subject=message.get("Subject"),
                body=body_from_message(message),
                source="imap",
            )
            if inserted:
                stats["inserted"] += 1
                if message_id:
                    safe = "".join(c for c in message_id if c.isalnum() or c in "@.-_")[:180]
                    Path(settings.raw_mail_dir / f"{safe}.eml").write_bytes(raw)
                row = conn.execute("SELECT * FROM emails WHERE id = ?", (email_id,)).fetchone()
                stats["recommendations"] += len(parse_email_row(conn, row))
        conn.commit()
    finally:
        # Logging out must never mask the sync result.
        with contextlib.suppress(Exception):
            client.logout()
    return stats
