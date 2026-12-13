"""Configuration: environment variables, with an optional .env file beside the project.

Precedence: real environment > .env file > defaults. Nothing here writes to disk.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA_DIR = PROJECT_ROOT / "data"


def _load_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            values[key] = value
    return values


def _as_bool(value: str | None, default: bool) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _as_int(value: str | None, default: int | None) -> int | None:
    if value is None or value.strip() == "":
        return default
    try:
        return int(value)
    except ValueError:
        return default


@dataclass
class Settings:
    """Runtime configuration for the app and CLI."""

    data_dir: Path = DEFAULT_DATA_DIR
    db_path: Path | None = None
    imap_host: str | None = None
    imap_port: int = 993
    imap_user: str | None = None
    imap_password: str | None = None
    imap_folder: str = "INBOX"
    imap_search: str = 'FROM "fool.com"'
    imap_ssl: bool = True
    benchmark: str = "SPY"
    price_source: str = "auto"
    news_enabled: bool = True
    horizons: tuple[int, ...] = (21, 63, 126, 252, 504)
    default_horizon: int = 252
    min_labels_for_model: int = 60
    min_labels_for_analysis: int = 20
    allow_synthetic_training: bool = False
    env: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.data_dir = Path(self.data_dir).expanduser()
        if self.db_path is None:
            self.db_path = self.data_dir / "fool_lab.db"
        else:
            self.db_path = Path(self.db_path).expanduser()
        self.data_dir.mkdir(parents=True, exist_ok=True)

    @property
    def imap_configured(self) -> bool:
        return bool(self.imap_host and self.imap_user and self.imap_password)

    @property
    def raw_mail_dir(self) -> Path:
        return self.data_dir / "raw"

    @classmethod
    def load(cls, env_file: Path | None = None) -> Settings:
        env = _load_env_file(env_file or PROJECT_ROOT / ".env")
        merged = {**env, **{k: v for k, v in os.environ.items() if k.startswith("FOOL_LAB_")}}

        def get(key: str, default: str | None = None) -> str | None:
            return merged.get(f"FOOL_LAB_{key}", default)

        horizons_raw = get("HORIZONS", "21,63,126,252,504") or ""
        horizons = tuple(
            int(part) for part in (h.strip() for h in horizons_raw.split(",")) if part.isdigit() and int(part) > 0
        ) or (21, 63, 126, 252, 504)
        data_dir = Path(get("DATA_DIR", str(DEFAULT_DATA_DIR)) or DEFAULT_DATA_DIR)

        return cls(
            data_dir=data_dir,
            db_path=Path(get("DB_PATH")) if get("DB_PATH") else None,
            imap_host=get("IMAP_HOST"),
            imap_port=_as_int(get("IMAP_PORT"), 993) or 993,
            imap_user=get("IMAP_USER"),
            imap_password=get("IMAP_PASSWORD"),
            imap_folder=get("IMAP_FOLDER", "INBOX") or "INBOX",
            imap_search=get("IMAP_SEARCH", 'FROM "fool.com"') or 'FROM "fool.com"',
            imap_ssl=_as_bool(get("IMAP_SSL"), True),
            benchmark=get("BENCHMARK", "SPY") or "SPY",
            price_source=get("PRICE_SOURCE", "auto") or "auto",
            news_enabled=_as_bool(get("NEWS_ENABLED"), True),
            horizons=horizons,
            default_horizon=_as_int(get("DEFAULT_HORIZON"), 252) or 252,
            min_labels_for_model=_as_int(get("MIN_LABELS_FOR_MODEL"), 60) or 60,
            allow_synthetic_training=_as_bool(get("ALLOW_SYNTHETIC_TRAINING"), False),
            min_labels_for_analysis=_as_int(get("MIN_LABELS_FOR_ANALYSIS"), 20) or 20,
            env=merged,
        )


def settings() -> Settings:
    """Load settings for a fresh process."""
    return Settings.load()
