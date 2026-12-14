"""Encrypted-at-rest vault for mail credentials.

Credentials are stored as AES-GCM ciphertext in SQLite. The 32-byte key lives in
`data/vault.key` with 0600 permissions, or in `FOOL_LAB_VAULT_KEY` as base64 for
hosted and test runs. The password is write-only in the interface: it is never
rendered back, logged, or written in plaintext anywhere.

Honest boundary: the key sits beside the database, so this protects against the
accidental exposure that matters for a local app — a database copied into a
backup, a screenshot, a commit — not against someone who can already read the
whole data directory. The Vault screen and README say so.
"""

from __future__ import annotations

import base64
import json
import os
import secrets
import sqlite3
import stat
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .config import Settings

VAULT_KEY_ENV = "FOOL_LAB_VAULT_KEY"
IMAP_SECRET = "imap"
_AAD = b"foollab:vault:imap:v1"
_KEY_BYTES = 32


class VaultError(RuntimeError):
    """The vault cannot be opened or its contents cannot be trusted."""


@dataclass(frozen=True)
class ImapCredentials:
    host: str
    port: int
    user: str
    password: str = field(repr=False)
    folder: str = "INBOX"
    search: str = 'FROM "fool.com"'
    ssl: bool = True


@dataclass(frozen=True)
class StoredImap:
    """What the interface may show: everything except the password."""

    host: str
    port: int
    user: str
    folder: str
    search: str
    ssl: bool
    password_set: bool
    source: str
    key_path: str


def _decode_env_key(raw: str) -> bytes:
    try:
        padded = raw + "=" * (-len(raw) % 4)
        key = base64.urlsafe_b64decode(padded.encode())
    except Exception as exc:  # noqa: BLE001 - every decode failure is the same error
        raise VaultError("FOOL_LAB_VAULT_KEY must be URL-safe base64 of 32 bytes") from exc
    if len(key) != _KEY_BYTES:
        raise VaultError("FOOL_LAB_VAULT_KEY must decode to 32 bytes")
    return key


def key_path(settings: Settings) -> Path:
    return settings.data_dir / "vault.key"


def _load_or_create_key(settings: Settings) -> bytes:
    raw = os.environ.get(VAULT_KEY_ENV)
    if raw:
        return _decode_env_key(raw)

    path = key_path(settings)
    if path.exists():
        return _read_key(path)

    settings.data_dir.mkdir(parents=True, exist_ok=True)
    key = secrets.token_bytes(_KEY_BYTES)
    # O_EXCL + mode 0600 means the key is never briefly world-readable.
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        # Another thread or process won the first-write race; use its key.
        return _read_key(path)
    try:
        os.write(fd, key)
    finally:
        os.close(fd)
    return key


def _read_key(path: Path) -> bytes:
    key = path.read_bytes()
    if len(key) != _KEY_BYTES:
        raise VaultError(f"vault key at {path} is corrupt; restore it or add credentials again")
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode & 0o077:
        raise VaultError(f"vault key at {path} is readable by others ({oct(mode)}); run: chmod 600 {path}")
    return key


def _cipher(settings: Settings) -> AESGCM:
    return AESGCM(_load_or_create_key(settings))


def put_imap(conn: sqlite3.Connection, settings: Settings, credentials: ImapCredentials) -> None:
    """Encrypt and upsert the IMAP credentials."""
    payload = json.dumps({"version": 1, "imap": asdict(credentials)}).encode("utf-8")
    nonce = secrets.token_bytes(12)
    ciphertext = _cipher(settings).encrypt(nonce, payload, _AAD)
    conn.execute(
        "INSERT INTO vault_secrets(name, nonce, ciphertext, updated_at) VALUES(?,?,?,?)"
        " ON CONFLICT(name) DO UPDATE SET nonce=excluded.nonce, ciphertext=excluded.ciphertext,"
        " updated_at=excluded.updated_at",
        (IMAP_SECRET, nonce, ciphertext, datetime.now(tz=UTC).isoformat(timespec="seconds")),
    )
    conn.commit()


def get_imap(conn: sqlite3.Connection, settings: Settings) -> ImapCredentials | None:
    row = conn.execute(
        "SELECT nonce, ciphertext FROM vault_secrets WHERE name = ?", (IMAP_SECRET,)
    ).fetchone()
    if row is None:
        return None
    try:
        payload = _cipher(settings).decrypt(bytes(row["nonce"]), bytes(row["ciphertext"]), _AAD)
    except InvalidTag as exc:
        raise VaultError(
            "the vault key no longer matches the stored credentials; restore the old key "
            "or re-enter the credentials on the Vault page"
        ) from exc
    try:
        data = json.loads(payload.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("payload is not an object")
        if data.get("version") != 1:
            raise ValueError("unsupported payload version")
        return ImapCredentials(**data["imap"])
    except (UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        raise VaultError(
            "the vault payload is corrupt or from a newer version; re-enter the credentials"
        ) from exc


def delete_imap(conn: sqlite3.Connection) -> bool:
    cursor = conn.execute("DELETE FROM vault_secrets WHERE name = ?", (IMAP_SECRET,))
    conn.commit()
    return cursor.rowcount > 0


def resolve_imap(conn: sqlite3.Connection, settings: Settings) -> ImapCredentials | None:
    """Vault first, then environment; the vault is the explicit override."""
    stored = get_imap(conn, settings)
    if stored is not None:
        return stored
    if settings.imap_configured:
        return ImapCredentials(
            host=settings.imap_host or "",
            port=settings.imap_port,
            user=settings.imap_user or "",
            password=settings.imap_password or "",
            folder=settings.imap_folder,
            search=settings.imap_search,
            ssl=settings.imap_ssl,
        )
    return None


def source(conn: sqlite3.Connection, settings: Settings) -> str | None:
    if conn.execute("SELECT 1 FROM vault_secrets WHERE name = ?", (IMAP_SECRET,)).fetchone():
        return "vault"
    return "environment" if settings.imap_configured else None


def describe(conn: sqlite3.Connection, settings: Settings) -> StoredImap | None:
    """Safe display data for the Vault page; the password never leaves the vault."""
    credentials = get_imap(conn, settings)
    if credentials is not None:
        return StoredImap(
            host=credentials.host,
            port=credentials.port,
            user=credentials.user,
            folder=credentials.folder,
            search=credentials.search,
            ssl=credentials.ssl,
            password_set=bool(credentials.password),
            source="vault",
            key_path=str(key_path(settings)) if not os.environ.get(VAULT_KEY_ENV) else "environment",
        )
    if settings.imap_configured:
        return StoredImap(
            host=settings.imap_host or "",
            port=settings.imap_port,
            user=settings.imap_user or "",
            folder=settings.imap_folder,
            search=settings.imap_search,
            ssl=settings.imap_ssl,
            password_set=bool(settings.imap_password),
            source="environment",
            key_path="environment",
        )
    return None


def validate(host: str, port: int, user: str, password: str) -> None:
    if not host.strip():
        raise VaultError("host is required")
    if not user.strip():
        raise VaultError("user is required")
    if not password:
        raise VaultError("password is required")
    if not 1 <= port <= 65535:
        raise VaultError("port must be between 1 and 65535")
