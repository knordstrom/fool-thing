"""Import a mail archive exported as mbox from any mail client."""

from __future__ import annotations

import mailbox
import sqlite3
from email import message_from_bytes
from pathlib import Path

from ..config import Settings
from . import body_from_message, parse_date_header, parse_email_row, store_email


def ingest_mbox(conn: sqlite3.Connection, mbox_path: str | Path, settings: Settings) -> dict[str, int]:
    path = Path(mbox_path).expanduser()
    if not path.is_file():
        raise FileNotFoundError(f"mbox not found: {path}")

    box = mailbox.mbox(str(path), create=False)
    inserted = 0
    seen = 0
    parsed = 0
    settings.raw_mail_dir.mkdir(parents=True, exist_ok=True)

    for key in box.keys():  # noqa: SIM118
        seen += 1
        raw = box.get_bytes(key)
        message = message_from_bytes(raw)
        message_id = (message.get("Message-ID") or "").strip() or None
        email_id, was_inserted = store_email(
            conn,
            message_id=message_id,
            received_at=parse_date_header(message.get("Date")),
            sender=message.get("From"),
            subject=message.get("Subject"),
            body=body_from_message(message),
            source="mbox",
        )
        if was_inserted:
            inserted += 1
            if message_id:
                safe = "".join(c for c in message_id if c.isalnum() or c in "@.-_")[:180]
                (settings.raw_mail_dir / f"{safe}.eml").write_bytes(raw)
            row = conn.execute("SELECT * FROM emails WHERE id = ?", (email_id,)).fetchone()
            parsed += len(parse_email_row(conn, row))
    conn.commit()
    return {"seen": seen, "inserted": inserted, "recommendations": parsed}
