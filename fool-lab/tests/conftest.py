"""Shared pytest fixtures: an isolated database and a synthetic-data settings object."""

from __future__ import annotations

import pytest

from foollab.config import Settings
from foollab.db import connect, init_db


@pytest.fixture
def settings(tmp_path):
    return Settings(
        data_dir=tmp_path,
        price_source="synthetic",
        horizons=(21, 63, 252),
        default_horizon=252,
        min_labels_for_model=20,
        min_labels_for_analysis=10,
        allow_synthetic_training=True,
    )


@pytest.fixture
def conn(settings):
    connection = connect(settings.db_path)
    init_db(connection)
    try:
        yield connection
    finally:
        connection.close()


class StubYahooProvider:
    """Deterministic stand-in for the real price API, used only in tests."""

    name = "yahoo"

    def fetch_daily(self, ticker, start, end):
        import zlib
        from datetime import timedelta

        from foollab.market.providers import Bar

        seed = zlib.crc32(ticker.encode()) % 200
        price = 40.0 + seed
        bars = []
        current = start
        while current <= end:
            if current.weekday() < 5:
                price = round(price * 1.0003, 4)
                bars.append(
                    Bar(ticker.upper(), current.isoformat(), price, price, price, price, price, 1_000_000.0, self.name)
                )
            current += timedelta(days=1)
        return bars


@pytest.fixture
def demo_prices(monkeypatch):
    """Make the demo fetch from the stub API instead of the network."""
    from foollab.market.store import ensure_many as real_ensure_many

    provider = StubYahooProvider()

    def fake_ensure_many(conn, tickers, start, end, settings, *, allow_network=True, providers=None):
        return real_ensure_many(
            conn, tickers, start, end, settings, allow_network=True, providers=[provider]
        )

    monkeypatch.setattr("foollab.demo.ensure_many", fake_ensure_many)
    return provider
