"""The CLI, exercised end to end on synthetic data (no network)."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from foollab.cli import main
from foollab.db import session

TICKERS = ["AAPL", "MSFT", "NVDA", "SHOP"]


def seed_csv(path) -> None:
    rows = ["date,ticker,action,company,service,analyst"]
    start = date(2021, 1, 4)
    for index in range(70):
        rec_date = start + timedelta(days=index * 18)
        rows.append(f"{rec_date.isoformat()},{TICKERS[index % 4]},buy,X,stock_advisor,Ron Gross")
    recent = date.today() - timedelta(days=10)
    rows.append(f"{recent.isoformat()},AAPL,buy,Apple,stock_advisor,Ron Gross")
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")


@pytest.fixture
def cli_env(monkeypatch, tmp_path):
    monkeypatch.setenv("FOOL_LAB_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("FOOL_LAB_PRICE_SOURCE", "synthetic")
    monkeypatch.setenv("FOOL_LAB_MIN_LABELS_FOR_MODEL", "20")
    # Tests use synthetic fixtures; production refuses this by default.
    monkeypatch.setenv("FOOL_LAB_ALLOW_SYNTHETIC_TRAINING", "1")
    csv_path = tmp_path / "calls.csv"
    seed_csv(csv_path)
    return tmp_path, csv_path


def test_version_and_init(cli_env, capsys):
    assert main(["version"]) == 0
    assert "0.1.0" in capsys.readouterr().out
    assert main(["init"]) == 0
    assert "database ready" in capsys.readouterr().out


def test_full_cli_pipeline(cli_env, capsys):
    tmp_path, csv_path = cli_env
    db = tmp_path / "cli.db"

    assert main(["--db", str(db), "ingest", str(csv_path)]) == 0
    assert "created" in capsys.readouterr().out

    # The fixture sets FOOL_LAB_PRICE_SOURCE=synthetic, so these stay offline
    # without the --offline flag (which would force CSV-only and find no prices).
    assert main(["--db", str(db), "prices"]) == 0
    assert main(["--db", str(db), "build"]) == 0
    assert main(["--db", str(db), "analyze", "--horizon", "252"]) == 0
    assert "verdict" in capsys.readouterr().out
    assert main(["--db", str(db), "train", "--horizon", "252"]) == 0
    assert main(["--db", str(db), "rank", "--horizon", "252"]) == 0
    assert "probability" in capsys.readouterr().out

    assert main(["--db", str(db), "reprocess"]) == 0
    with session(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM predictions").fetchone()[0] > 0


def test_ingest_rejects_a_missing_file(cli_env, capsys):
    tmp_path, _ = cli_env
    assert main(["--db", str(tmp_path / "x.db"), "ingest", str(tmp_path / "nope.csv")]) == 2
    assert "no such file" in capsys.readouterr().err


def test_unknown_command_is_a_usage_error(cli_env):
    with pytest.raises(SystemExit):
        main(["nonsense"])


def test_demo_cli_is_repeatable(cli_env, demo_prices, capsys):
    tmp_path, _ = cli_env
    db = tmp_path / "demo.db"
    assert main(["--db", str(db), "demo"]) == 0
    capsys.readouterr()

    def counts() -> dict:
        with session(db) as conn:
            return {
                table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in ("recommendations", "emails", "runs", "pipeline_runs")
            }

    first = counts()
    assert main(["--db", str(db), "demo"]) == 0
    assert counts() == first


def test_demo_cli_refuses_a_database_with_real_data(cli_env, demo_prices, capsys):
    tmp_path, csv_path = cli_env
    db = tmp_path / "mixed.db"
    assert main(["--db", str(db), "ingest", str(csv_path)]) == 0
    capsys.readouterr()

    with session(db) as conn:
        before = conn.execute("SELECT COUNT(*) FROM recommendations").fetchone()[0]

    assert main(["--db", str(db), "demo"]) == 1
    captured = capsys.readouterr()
    assert "own database" in captured.err
    assert "Traceback" not in captured.err
    with session(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM recommendations").fetchone()[0] == before


def test_sync_since_is_passed_to_imap(cli_env, monkeypatch):
    captured = {}

    def fake_sync(conn, settings, *, limit=2000, since=None):
        captured.update(limit=limit, since=since)
        return {"fetched": 0}

    monkeypatch.setattr("foollab.cli.sync_imap", fake_sync)
    assert main(["sync", "--since", "2020-01-02"]) == 0
    assert captured["since"] == date(2020, 1, 2)


def test_sync_since_rejects_a_future_date(cli_env, monkeypatch, capsys):
    def fake_sync(*args, **kwargs):
        raise AssertionError("sync must not run")

    monkeypatch.setattr("foollab.cli.sync_imap", fake_sync)
    future = (date.today() + timedelta(days=1)).isoformat()
    assert main(["sync", "--since", future]) == 2
    assert "future" in capsys.readouterr().err


def test_sync_since_rejects_a_malformed_date(cli_env):
    with pytest.raises(SystemExit):
        main(["sync", "--since", "not-a-date"])


def test_cli_reports_a_vault_error_instead_of_a_traceback(cli_env, monkeypatch, capsys):
    from foollab.cli import main
    from foollab.vault import VaultError

    def broken(*args, **kwargs):
        raise VaultError("the vault key no longer matches")

    monkeypatch.setattr("foollab.cli.sync_imap", broken)
    assert main(["sync"]) == 1
    assert "no longer matches" in capsys.readouterr().err




def test_cli_reports_missing_imap_configuration_without_a_traceback(cli_env, monkeypatch, capsys):
    def runtime_error(*args, **kwargs):
        raise RuntimeError("IMAP is not configured")

    monkeypatch.setattr("foollab.cli.sync_imap", runtime_error)
    assert main(["sync"]) == 1
    assert "not configured" in capsys.readouterr().err
