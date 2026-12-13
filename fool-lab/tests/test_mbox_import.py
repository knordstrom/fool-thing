"""mbox import and the parsed-flag semantics the UI depends on."""

from __future__ import annotations

import mailbox

from fastapi.testclient import TestClient

from foollab.ingest.mbox_import import ingest_mbox
from foollab.web.app import create_app

MESSAGES = [
    (
        "New Stock Recommendation: Shopify",
        "Our newest Stock Advisor recommendation is Shopify (NYSE: SHOP). We are buying shares today.",
    ),
    (
        "Sell Alert: MercadoLibre",
        "We're selling MercadoLibre (NASDAQ: MELI) from Stock Advisor today.",
    ),
    ("Weekly newsletter", "This week on Fool.com we look at three things in the market."),
]


def write_mbox(path) -> None:
    box = mailbox.mbox(str(path))
    box.lock()
    for index, (subject, body) in enumerate(MESSAGES):
        message = mailbox.mboxMessage()
        message["From"] = "fool@fool.com"
        message["To"] = "me@example.com"
        message["Subject"] = subject
        message["Message-ID"] = f"<msg-{index}@fool.com>"
        message["Date"] = "Mon, 11 Apr 2022 09:00:00 -0400"
        message.set_payload(body)
        box.add(message)
    box.flush()
    box.unlock()
    box.close()


def test_mbox_import_is_idempotent_and_marks_skips(conn, settings, tmp_path):
    path = tmp_path / "fool.mbox"
    write_mbox(path)

    first = ingest_mbox(conn, path, settings)
    assert first == {"seen": 3, "inserted": 3, "recommendations": 2}

    # 1 = produced a recommendation, 2 = processed but nothing found.
    statuses = sorted(row[0] for row in conn.execute("SELECT parsed FROM emails"))
    assert statuses == [1, 1, 2]

    second = ingest_mbox(conn, path, settings)
    assert second["inserted"] == 0
    assert second["recommendations"] == 0


def test_upload_cannot_escape_the_uploads_directory(conn, settings, tmp_path):
    path = tmp_path / "fool.mbox"
    write_mbox(path)
    client = TestClient(create_app(settings))
    with path.open("rb") as handle:
        response = client.post(
            "/import/upload",
            files={"file": ("../../escaped.mbox", handle.read())},
            follow_redirects=False,
        )
    assert response.status_code == 303
    uploads = settings.data_dir / "uploads"
    written = list(uploads.iterdir()) if uploads.exists() else []
    assert any(item.name == "escaped.mbox" for item in written), written
    assert not (settings.data_dir / "escaped.mbox").exists()
    assert not (settings.data_dir.parent / "escaped.mbox").exists()
    # The import itself still succeeded from the sanitized path.
    assert conn.execute("SELECT COUNT(*) FROM recommendations").fetchone()[0] == 2
