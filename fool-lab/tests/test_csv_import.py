"""CSV import: deduplication, validation, and the synthetic placeholder email."""

from __future__ import annotations

from foollab.ingest.csv_import import import_csv_text


def test_import_is_idempotent(conn):
    csv_text = (
        "date,ticker,action,company,service,analyst\n"
        "2022-01-05,SHOP,buy,Shopify,stock_advisor,David Gardner\n"
        "2022-02-10,NET,add,Cloudflare,stock_advisor,Tom Gardner\n"
    )
    first = import_csv_text(conn, csv_text)
    second = import_csv_text(conn, csv_text)
    assert first["created"] == 2
    assert second["created"] == 0
    assert second["skipped"] == 2
    assert conn.execute("SELECT COUNT(*) FROM recommendations").fetchone()[0] == 2
    # Each manual row gets a placeholder email so references and dedup work.
    assert conn.execute("SELECT COUNT(*) FROM emails WHERE source = 'manual'").fetchone()[0] == 2


def test_bad_rows_are_rejected_without_aborting(conn):
    csv_text = (
        "date,ticker,action\n"
        "not-a-date,SHOP,buy\n"
        "2022-01-05,,buy\n"
        "2022-01-06,SHOP,sideways\n"
        "2022-01-07,AAPL,buy\n"
    )
    stats = import_csv_text(conn, csv_text)
    assert stats["created"] == 1
    assert stats["errors"] >= 1
    assert stats["skipped"] >= 1


def test_missing_columns_raise(conn):
    import pytest

    with pytest.raises(ValueError):
        import_csv_text(conn, "date,ticker\n2022-01-05,SHOP\n")
