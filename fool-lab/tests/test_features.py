"""Feature tests, including the one that matters: no lookahead."""

from __future__ import annotations

from datetime import date, timedelta

from foollab.market.features import Bars, compute_features


def make_bars(count: int = 400, start_price: float = 100.0, step: float = 0.4) -> Bars:
    dates = []
    close = []
    adj = []
    volume = []
    current = date(2021, 1, 4)
    price = start_price
    while len(dates) < count:
        if current.weekday() < 5:
            dates.append(current.isoformat())
            price = price + step
            close.append(price)
            adj.append(price)
            volume.append(1_000_000.0)
        current += timedelta(days=1)
    return Bars(dates, close, adj, volume)


def test_features_use_only_data_before_entry():
    bars = make_bars()
    bench = make_bars(start_price=300.0, step=0.7)
    entry = 300
    first = compute_features(
        ticker="TEST",
        entry_index=entry,
        bars=bars,
        bench=bench,
        bench_entry_index=entry,
        news=[],
        prior_rec_dates=None,
        rec_date=bars.dates[entry],
    )
    # A violent move after entry must not change any feature.
    tampered = Bars(bars.dates, list(bars.close), list(bars.adj), list(bars.volume))
    for index in range(entry, len(tampered.close)):
        tampered.close[index] *= 5
        tampered.adj[index] *= 5
    second = compute_features(
        ticker="TEST",
        entry_index=entry,
        bars=tampered,
        bench=bench,
        bench_entry_index=entry,
        news=[],
        prior_rec_dates=None,
        rec_date=bars.dates[entry],
    )
    assert first == second
    assert first["ret_12m"] is not None


def test_trailing_return_matches_manual_math():
    bars = make_bars(count=300, start_price=100.0, step=1.0)
    entry = 200
    features = compute_features(
        ticker="TEST",
        entry_index=entry,
        bars=bars,
        bench=bars,
        bench_entry_index=entry,
        news=[],
        prior_rec_dates=None,
        rec_date=bars.dates[entry],
    )
    end = entry - 1
    expected = bars.adj[end] / bars.adj[end - 63] - 1
    assert abs(features["ret_3m"] - expected) < 1e-12


def test_features_are_empty_when_there_is_too_little_history():
    bars = make_bars(count=300)
    assert compute_features(
        ticker="TEST",
        entry_index=5,
        bars=bars,
        bench=bars,
        bench_entry_index=5,
        news=[],
        prior_rec_dates=None,
        rec_date=bars.dates[5],
    ) == {}


def test_news_and_recency_features_are_optional():
    bars = make_bars()
    features = compute_features(
        ticker="TEST",
        entry_index=300,
        bars=bars,
        bench=bars,
        bench_entry_index=300,
        news=[{"sentiment": 0.4, "title": "good"}, {"sentiment": -0.2, "title": "bad"}],
        prior_rec_dates=["2022-01-03"],
        rec_date=bars.dates[300],
    )
    assert features["news_count_30d"] == 2
    assert features["news_sent_mean_30d"] is not None
    assert features["days_since_prior_rec"] is not None
