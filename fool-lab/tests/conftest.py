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
