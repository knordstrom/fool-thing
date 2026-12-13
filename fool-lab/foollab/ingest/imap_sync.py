"""Read-only IMAP sync: pull matching mail into the local store.

The connection is opened read-only (`select(..., readonly=True)`) and messages
are never marked seen, so the user's mailbox is left exactly as it was.
"""

from __future__ import annotations

import contextlib
import imaplib
import sqlite3
from email import message_from_bytes
from pathlib import Path

from ..config import Settings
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


def sync_imap(conn: sqlite3.Connection, settings: Settings, *, limit: int = 2000) -> dict[str, int]:
    """Fetch messages matching FOOL_LAB_IMAP_SEARCH and store new ones."""
    if not settings.imap_configured:
        raise RuntimeError(
            "IMAP is not configured. Set FOOL_LAB_IMAP_HOST, FOOL_LAB_IMAP_USER and "
            "FOOL_LAB_IMAP_PASSWORD (an app password) in .env"
        )

    client: imaplib.IMAP4 | imaplib.IMAP4_SSL
    if settings.imap_ssl:
        client = imaplib.IMAP4_SSL(settings.imap_host, settings.imap_port)
    else:
        client = imaplib.IMAP4(settings.imap_host, settings.imap_port)

    stats = {"fetched": 0, "inserted": 0, "recommendations": 0}
    settings.raw_mail_dir.mkdir(parents=True, exist_ok=True)
    try:
        client.login(settings.imap_user or "", settings.imap_password or "")
        status, _ = client.select(settings.imap_folder, readonly=True)
        if status != "OK":
            raise RuntimeError(f"cannot select folder {settings.imap_folder!r}")

        status, data = client.search(None, settings.imap_search)
        if status != "OK":
            raise RuntimeError(f"IMAP search failed: {settings.imap_search!r}")

        ids = (data[0] or b"").split()
        for num in ids[-limit:]:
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
