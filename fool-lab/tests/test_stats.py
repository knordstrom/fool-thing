"""Statistical helpers that keep the app from overstating a finding."""

from __future__ import annotations

from foollab.analysis import benjamini_hochberg, bucket_stats
from foollab.ranking import _nearest_band


def test_benjamini_hochberg_is_monotone_and_never_below_the_raw_value():
    adjusted = benjamini_hochberg({"a": 0.01, "b": 0.04, "c": 0.03})
    assert adjusted["a"] <= adjusted["c"] <= adjusted["b"]
    assert all(value >= 0.01 for value in adjusted.values())


def test_cluster_interval_is_wider_than_the_naive_one_for_correlated_rows():
    # 60 rows but only 5 tickers, each repeating the same outcome: the rows are
    # not independent, and a row-level interval would be far too confident.
    rows = []
    tickers = ["AAA", "BBB", "CCC", "DDD", "EEE"]
    for index in range(60):
        ticker = tickers[index % len(tickers)]
        beat = 1 if ticker != "AAA" else 0
        rows.append({"ticker": ticker, "beat": beat, "alpha": 0.10 if beat else -0.10, "fwd_return": 0.0, "max_drawdown": -0.1})
    stats = bucket_stats(rows)
    assert stats["ci_method"] == "ticker cluster bootstrap"
    assert stats["ci_high"] - stats["ci_low"] > 0.2


def test_nearest_band_never_invents_a_value_outside_the_observed_range():
    bands = [
        {"low": 0.3, "high": 0.4, "centre": 0.35, "n": 20, "mean_alpha": 0.05},
        {"low": 0.6, "high": 0.8, "centre": 0.7, "n": 20, "mean_alpha": 0.20},
    ]
    assert _nearest_band(0.0, bands)["mean_alpha"] == 0.05
    assert _nearest_band(0.99, bands)["mean_alpha"] == 0.20
    assert _nearest_band(0.52, bands)["mean_alpha"] == 0.05
