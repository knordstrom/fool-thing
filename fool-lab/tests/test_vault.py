"""The IMAP credential vault: encrypted at rest and used by the mail client."""

from __future__ import annotations

import base64
import stat

import pytest
from fastapi.testclient import TestClient

from foollab import vault
from foollab.ingest.imap_sync import sync_imap
from foollab.vault import ImapCredentials, VaultError
from foollab.web.app import create_app

KEY = base64.urlsafe_b64encode(bytes(range(32))).decode()


@pytest.fixture(autouse=True)
def vault_key(monkeypatch):
    monkeypatch.setenv("FOOL_LAB_VAULT_KEY", KEY)


def _creds(**overrides) -> ImapCredentials:
    values = dict(host="imap.example.com", port=993, user="me@example.com", password="hunter2-secret")
    values.update(overrides)
    return ImapCredentials(**values)


def test_roundtrip_encrypts_and_never_exposes_the_password(conn, settings):
    creds = _creds(folder="Archive", search='FROM "fool.com"', ssl=True)
    vault.put_imap(conn, settings, creds)
    assert vault.get_imap(conn, settings) == creds

    row = conn.execute("SELECT ciphertext, nonce FROM vault_secrets").fetchone()
    assert b"hunter2-secret" not in bytes(row["ciphertext"])
    assert b"hunter2-secret" not in bytes(row["nonce"])

    info = vault.describe(conn, settings)
    assert info is not None
    assert info.password_set is True and info.source == "vault"
    assert "hunter2-secret" not in repr(info)
    assert vault.source(conn, settings) == "vault"


def test_vault_takes_precedence_over_the_environment(conn, settings):
    settings.imap_host = "env-host"
    settings.imap_user = "env-user"
    settings.imap_password = "env-pw"
    assert vault.resolve_imap(conn, settings).host == "env-host"

    vault.put_imap(conn, settings, _creds(host="vault-host", password="vault-pw"))
    assert vault.resolve_imap(conn, settings).host == "vault-host"
    assert vault.describe(conn, settings).source == "vault"


def test_a_different_key_cannot_decrypt_the_vault(conn, settings, monkeypatch):
    vault.put_imap(conn, settings, _creds())
    monkeypatch.setenv("FOOL_LAB_VAULT_KEY", base64.urlsafe_b64encode(bytes(range(1, 33))).decode())
    with pytest.raises(VaultError, match="no longer matches"):
        vault.get_imap(conn, settings)


def test_invalid_environment_key_is_rejected(conn, settings, monkeypatch):
    vault.put_imap(conn, settings, _creds())
    monkeypatch.setenv("FOOL_LAB_VAULT_KEY", "not-base64")
    with pytest.raises(VaultError, match="FOOL_LAB_VAULT_KEY"):
        vault.get_imap(conn, settings)


def test_key_file_is_created_with_owner_only_permissions(conn, settings, monkeypatch):
    monkeypatch.delenv("FOOL_LAB_VAULT_KEY")
    vault.put_imap(conn, settings, _creds())
    path = vault.key_path(settings)
    assert path.exists()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert vault.get_imap(conn, settings).password == "hunter2-secret"


def test_corrupt_key_file_is_rejected(conn, settings, monkeypatch):
    vault.put_imap(conn, settings, _creds())  # encrypted with the env key
    monkeypatch.delenv("FOOL_LAB_VAULT_KEY")
    vault.key_path(settings).write_bytes(b"too short")
    with pytest.raises(VaultError, match="corrupt"):
        vault.get_imap(conn, settings)


def test_delete_is_idempotent(conn, settings):
    vault.put_imap(conn, settings, _creds())
    assert vault.delete_imap(conn) is True
    assert vault.get_imap(conn, settings) is None
    assert vault.delete_imap(conn) is False


class _FakeIMAP:
    last: _FakeIMAP | None = None

    def __init__(self, host, port):
        self.host, self.port = host, port
        self.login_args = None
        _FakeIMAP.last = self

    def login(self, user, password):
        self.login_args = (user, password)
        return ("OK", [b"in"])

    def select(self, folder, readonly=True):
        self.selected = (folder, readonly)
        return ("OK", [b"1"])

    def search(self, charset, query):
        self.query = query
        return ("OK", [b""])

    def logout(self):
        return ("BYE", [b"bye"])


def test_sync_reads_credentials_from_the_vault(conn, settings, monkeypatch):
    vault.put_imap(conn, settings, _creds(host="vault.test", folder="Archive"))
    monkeypatch.setattr("foollab.ingest.imap_sync.imaplib.IMAP4_SSL", _FakeIMAP)
    stats = sync_imap(conn, settings)
    assert stats["fetched"] == 0
    assert _FakeIMAP.last.host == "vault.test"
    assert _FakeIMAP.last.login_args == ("me@example.com", "hunter2-secret")
    assert _FakeIMAP.last.selected == ("Archive", True)


def test_sync_still_falls_back_to_the_environment(conn, settings, monkeypatch):
    settings.imap_host, settings.imap_user, settings.imap_password = "env.test", "env@x", "env-pw"
    monkeypatch.setattr("foollab.ingest.imap_sync.imaplib.IMAP4_SSL", _FakeIMAP)
    sync_imap(conn, settings)
    assert _FakeIMAP.last.login_args == ("env@x", "env-pw")


def test_vault_page_saves_masks_and_removes(conn, settings):
    client = TestClient(create_app(settings))
    page = client.get("/vault").text
    assert "Vault" in page and 'action="/vault/imap"' in page

    response = client.post(
        "/vault/imap",
        data={
            "host": "imap.example.com",
            "port": "993",
            "user": "me@example.com",
            "password": "hunter2-secret",
            "folder": "INBOX",
            "search": 'FROM "fool.com"',
            "ssl": "on",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    stored = vault.get_imap(conn, settings)
    assert stored is not None and stored.password == "hunter2-secret"

    page = client.get("/vault").text
    assert "me@example.com" in page
    assert "hunter2-secret" not in page
    assert "stored, never displayed" in page

    response = client.post("/vault/imap/delete", follow_redirects=False)
    assert response.status_code == 303
    assert vault.get_imap(conn, settings) is None


def test_blank_password_keeps_the_saved_one(conn, settings):
    client = TestClient(create_app(settings))
    data = {"host": "old.example.com", "port": "993", "user": "me", "password": "kept-secret"}
    assert client.post("/vault/imap", data=data, follow_redirects=False).status_code == 303

    data = {"host": "new.example.com", "port": "993", "user": "me", "password": ""}
    assert client.post("/vault/imap", data=data, follow_redirects=False).status_code == 303

    stored = vault.get_imap(conn, settings)
    assert stored.host == "new.example.com"
    assert stored.password == "kept-secret"


def test_invalid_input_is_refused_without_storing(conn, settings):
    client = TestClient(create_app(settings))
    data = {"host": "h", "port": "0", "user": "u", "password": "p"}
    response = client.post("/vault/imap", data=data, follow_redirects=False)
    assert response.status_code == 303
    assert "port" in response.headers["location"]
    assert vault.get_imap(conn, settings) is None


def test_validate_rejects_missing_fields():
    with pytest.raises(VaultError, match="host"):
        vault.validate("", 993, "u", "p")
    with pytest.raises(VaultError, match="user"):
        vault.validate("h", 993, "", "p")
    with pytest.raises(VaultError, match="password"):
        vault.validate("h", 993, "u", "")
    with pytest.raises(VaultError, match="port"):
        vault.validate("h", 0, "u", "p")


def test_credentials_can_be_replaced_after_a_key_rotation(conn, settings, monkeypatch):
    vault.put_imap(conn, settings, _creds(password="old-secret"))
    monkeypatch.setenv(
        "FOOL_LAB_VAULT_KEY", base64.urlsafe_b64encode(bytes(range(1, 33))).decode()
    )
    client = TestClient(create_app(settings))
    page = client.get("/vault").text
    assert "no longer matches" in page

    # A supplied password overwrites the unreadable secret: recovery works.
    response = client.post(
        "/vault/imap",
        data={"host": "h", "port": "993", "user": "u", "password": "new-secret"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert vault.get_imap(conn, settings).password == "new-secret"


def test_blank_password_under_a_rotated_key_reports_the_error(conn, settings, monkeypatch):
    vault.put_imap(conn, settings, _creds(password="old-secret"))
    monkeypatch.setenv(
        "FOOL_LAB_VAULT_KEY", base64.urlsafe_b64encode(bytes(range(1, 33))).decode()
    )
    client = TestClient(create_app(settings))
    response = client.post(
        "/vault/imap",
        data={"host": "h", "port": "993", "user": "u", "password": ""},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert "no%20longer%20matches" in response.headers["location"]


def test_existing_key_file_must_be_owner_only(conn, settings, monkeypatch):
    monkeypatch.delenv("FOOL_LAB_VAULT_KEY")
    path = vault.key_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(range(32)))
    path.chmod(0o644)
    with pytest.raises(VaultError, match="readable by others"):
        vault.put_imap(conn, settings, _creds())


def test_a_pre_created_key_file_is_reused(conn, settings, monkeypatch):
    monkeypatch.delenv("FOOL_LAB_VAULT_KEY")
    path = vault.key_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    key = bytes(range(32))
    path.write_bytes(key)
    path.chmod(0o600)
    vault.put_imap(conn, settings, _creds())
    assert vault.get_imap(conn, settings).password == "hunter2-secret"


def test_each_write_uses_a_fresh_nonce(conn, settings):
    vault.put_imap(conn, settings, _creds(password="one"))
    first = conn.execute("SELECT nonce, ciphertext FROM vault_secrets").fetchone()
    vault.put_imap(conn, settings, _creds(password="two"))
    second = conn.execute("SELECT nonce, ciphertext FROM vault_secrets").fetchone()
    assert bytes(first["nonce"]) != bytes(second["nonce"])
    assert bytes(first["ciphertext"]) != bytes(second["ciphertext"])


def test_a_future_payload_version_is_refused(conn, settings):
    import json

    from foollab.vault import _AAD, _cipher

    nonce = b"n" * 12
    payload = json.dumps({"version": 2, "imap": {"host": "h", "port": 993, "user": "u", "password": "p"}})
    conn.execute(
        "INSERT INTO vault_secrets(name, nonce, ciphertext, updated_at) VALUES('imap', ?, ?, 'now')",
        (nonce, _cipher(settings).encrypt(nonce, payload.encode(), _AAD)),
    )
    conn.commit()
    with pytest.raises(VaultError, match="newer version"):
        vault.get_imap(conn, settings)


def test_the_dataclass_repr_hides_the_password():
    assert "hunter2-secret" not in repr(_creds())


def test_init_db_adds_the_vault_table_to_an_existing_database(conn):
    from foollab.db import init_db

    conn.execute("DROP TABLE vault_secrets")
    conn.commit()
    init_db(conn)
    assert conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='vault_secrets'"
    ).fetchone()


def test_a_non_object_payload_is_refused(conn, settings):
    import json

    from foollab.vault import _AAD, _cipher

    nonce = b"o" * 12
    conn.execute(
        "INSERT INTO vault_secrets(name, nonce, ciphertext, updated_at) VALUES('imap', ?, ?, 'now')",
        (nonce, _cipher(settings).encrypt(nonce, json.dumps(["not", "an", "object"]).encode(), _AAD)),
    )
    conn.commit()
    with pytest.raises(VaultError, match="corrupt"):
        vault.get_imap(conn, settings)


def test_first_write_race_reads_the_winner_key(conn, settings, monkeypatch):
    import pathlib

    monkeypatch.delenv("FOOL_LAB_VAULT_KEY")
    path = vault.key_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    key = bytes(range(32))
    path.write_bytes(key)
    path.chmod(0o600)

    monkeypatch.setattr(pathlib.Path, "exists", lambda self: False)

    def racing_open(*args, **kwargs):
        raise FileExistsError

    monkeypatch.setattr(vault.os, "open", racing_open)
    vault.put_imap(conn, settings, _creds())
    assert vault.get_imap(conn, settings).password == "hunter2-secret"
