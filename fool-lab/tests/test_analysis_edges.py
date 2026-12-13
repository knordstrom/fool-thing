"""Branch-level edges in the statistics: verdicts, intervals, buckets, helpers."""

from __future__ import annotations

import pytest

from foollab.analysis import (
    MIN_BUCKET_TICKERS,
    _burst_bucket,
    _dd_bucket,
    _group,
    _news_bucket,
    _tercile_bucket,
    _verdict,
    _vol_bucket,
    benjamini_hochberg,
    bucket_stats,
    cluster_bootstrap_ci,
    permutation_spread_test,
    summarize,
    wilson_interval,
)


def rows_for(n: int, *, tickers: int, beat_first: bool = True) -> list[dict]:
    out = []
    for index in range(n):
        beat = 1 if (index < n // 2) == beat_first else 0
        out.append(
            {
                "ticker": f"T{index % tickers}",
                "beat": beat,
                "alpha": 0.1 if beat else -0.1,
                "fwd_return": 0.05,
                "max_drawdown": -0.2,
                "action": "buy",
                "service": "stock_advisor",
                "rec_date": f"2024-{1 + index % 12:02d}-01",
                "features": {},
            }
        )
    return out


def test_verdict_levels():
    empty = _verdict([], {}, {}, type("S", (), {"min_labels_for_analysis": 10})())
    assert empty["level"] == "none"

    tiny = rows_for(5, tickers=5)
    short = _verdict(tiny, {}, {"tickers": 5}, type("S", (), {"min_labels_for_analysis": 10})())
    assert short["level"] == "insufficient"

    rows = rows_for(60, tickers=30)
    promoted = {
        "momentum": {
            "spread": 0.4,
            "p_adjusted": 0.01,
            "buckets": [{"label": "high", "n": 30, "tickers": 12, "hit_rate": 0.9, "ci_low": 0.75}],
        }
    }
    moderate = _verdict(rows, promoted, {"tickers": 30}, type("S", (), {"min_labels_for_analysis": 10})())
    assert moderate["level"] == "moderate"
    assert "high" in moderate["headline"]

    weak_groups = {
        "momentum": {
            "spread": 0.4,
            "p_adjusted": 0.60,
            "buckets": [{"label": "high", "n": 30, "tickers": 12, "hit_rate": 0.9, "ci_low": 0.75}],
        }
    }
    weak = _verdict(rows, weak_groups, {"tickers": 30}, type("S", (), {"min_labels_for_analysis": 10})())
    assert weak["level"] == "weak"
    assert "survives correction" in weak["headline"]

    no_tests = _verdict(rows, {"year": {"buckets": [], "p_adjusted": None}}, {"tickers": 30},
                        type("S", (), {"min_labels_for_analysis": 10})())
    assert no_tests["headline"] == "Not enough repeatable structure to test"


def test_thin_bucket_cannot_promote_even_with_a_tiny_p_value():
    rows = rows_for(60, tickers=30)
    groups = {
        "action": {
            "spread": 0.5,
            "p_adjusted": 0.01,
            "buckets": [{"label": "buy", "n": 40, "tickers": MIN_BUCKET_TICKERS - 1,
                         "hit_rate": 1.0, "ci_low": 0.9}],
        }
    }
    verdict = _verdict(rows, groups, {"tickers": 30}, type("S", (), {"min_labels_for_analysis": 10})())
    assert verdict["level"] == "weak"


def test_interval_and_bucket_fallbacks():
    assert wilson_interval(0, 0) == (0.0, 1.0)
    assert cluster_bootstrap_ci(rows_for(10, tickers=2), lambda sample: 0.5) is None
    assert cluster_bootstrap_ci(rows_for(20, tickers=6), lambda sample: 1 / 0) is None

    two_tickers = bucket_stats(rows_for(10, tickers=2))
    assert two_tickers["ci_method"] == "Wilson (few tickers)"

    no_alpha = bucket_stats([{"ticker": f"T{i}", "beat": 1} for i in range(6)])
    assert no_alpha["mean_alpha"] is None
    assert no_alpha["alpha_ci_low"] == 0.0
    assert bucket_stats([])["ci_method"] == "Wilson (few tickers)"


def test_permutation_guards_and_group_spread():
    assert permutation_spread_test(rows_for(20, tickers=2), lambda row: row["action"]) is None
    assert permutation_spread_test(rows_for(20, tickers=10), lambda row: "same") is None
    grouped = _group(rows_for(40, tickers=20), "action", lambda row: row["action"])
    assert grouped["spread"] is None  # a single bucket has no spread
    missing_keys = _group(rows_for(10, tickers=10), "x", lambda row: None)
    assert missing_keys["buckets"] == []


def test_bucket_helpers_cover_every_threshold():
    assert _tercile_bucket(None) is None
    assert sorted({_tercile_bucket(v) for v in (-0.5, 0.0, 0.5)}) == ["high", "low", "mid"]
    assert [_vol_bucket(v) for v in (None, 0.1, 0.3, 0.9)] == [None, "calm", "normal", "turbulent"]
    assert [_dd_bucket(v) for v in (None, 0.0, -0.1, -0.5)] == [None, "at highs", "mild dip", "deep dip"]
    assert [_news_bucket(v) for v in (None, -0.2, 0.0, 0.2)] == [None, "negative", "neutral", "positive"]
    assert [_burst_bucket(v) for v in (None, 0, 1, 5)] == [None, "first in 30d", "second in 30d", "cluster (3+)"]


def test_benjamini_hochberg_edges():
    assert benjamini_hochberg({}) == {}
    adjusted = benjamini_hochberg({"a": 0.2, "b": 0.01})
    assert adjusted["b"] <= adjusted["a"]


def test_summarize_handles_empty_and_partial_panels(settings):
    empty = summarize([], settings, 252)
    assert empty["n"] == 0 and empty["verdict"]["level"] == "none"

    partial = []
    for index in range(30):
        partial.append(
            {
                "rec_id": index,
                "ticker": f"T{index % 10}",
                "service": None,
                "action": "buy",
                "analyst": None,
                "rec_date": "2024-01-01",
                "beat": 1 if index % 2 else 0,
                "alpha": 0.1 if index % 2 else -0.1,
                "fwd_return": 0.05,
                "max_drawdown": -0.1,
                "features": {"ret_12m": None, "above_ma200": None, "vol_60d": None, "dd_52w": None,
                             "bench_above_ma200": None, "news_sent_mean_30d": None, "recs_last_30d": None},
            }
        )
    result = summarize(partial, settings, 252)
    assert result["n"] == 30
    assert result["groups"]["year"]["buckets"]
    assert result["thresholds"]["display"] > 0
