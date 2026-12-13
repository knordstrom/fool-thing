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


def test_a_bucket_of_one_ticker_can_never_promote_a_verdict(settings):
    from foollab.analysis import _verdict

    rows = []
    for index in range(50):
        rows.append(
            {
                "ticker": "AAA" if index < 25 else f"T{index}",
                "beat": 1 if index < 25 else (1 if index % 2 else 0),
                "alpha": 0.05,
                "fwd_return": 0.05,
                "max_drawdown": -0.1,
            }
        )
    groups = {
        "action": {
            "name": "action",
            "spread": 0.48,
            "p_value": 0.01,
            "p_adjusted": 0.01,
            "buckets": [
                {
                    "label": "buy",
                    "key": "buy",
                    "n": 25,
                    "tickers": 1,
                    "hit_rate": 1.0,
                    "ci_low": 0.87,
                    "ci_high": 1.0,
                },
                {
                    "label": "sell",
                    "key": "sell",
                    "n": 25,
                    "tickers": 25,
                    "hit_rate": 0.52,
                    "ci_low": 0.33,
                    "ci_high": 0.71,
                },
            ],
        }
    }
    verdict = _verdict(rows, groups, {"tickers": 26}, settings)
    assert verdict["level"] != "moderate"


def test_cluster_test_moves_whole_tickers_and_handles_uneven_sizes():
    from foollab.analysis import (
        _modal_key_per_ticker,
        _spread_with_ticker_keys,
        permutation_spread_test,
    )

    # MULTI contributes rows to both slices, and the tickers have very
    # different row counts. Both slices have at least ten rows, so the spread is
    # estimable and the randomization must move MULTI as one unit.
    plan = (
        [("MULTI", "buy", 1)] * 6
        + [("MULTI", "sell", 1)] * 6
        + [("B1", "buy", 1)] * 8
        + [("B2", "buy", 1)] * 4
        + [("S1", "sell", 0)] * 8
        + [("S2", "sell", 0)] * 6
    )
    rows = [
        {
            "ticker": ticker,
            "action": action,
            "beat": beat,
            "alpha": 0.01,
            "fwd_return": 0.01,
            "max_drawdown": -0.1,
        }
        for ticker, action, beat in plan
    ]

    modal = _modal_key_per_ticker(rows, lambda row: row["action"])
    assert set(modal) == {"MULTI", "B1", "B2", "S1", "S2"}
    assert modal["MULTI"] in {"buy", "sell"}

    # Every row of a ticker takes that ticker's single assignment.
    assigned = _spread_with_ticker_keys(rows, lambda row: row["action"], modal, modal)
    assert assigned is not None

    p_value = permutation_spread_test(rows, lambda row: row["action"], iterations=50)
    assert p_value is not None
    assert 0.0 < p_value <= 1.0
