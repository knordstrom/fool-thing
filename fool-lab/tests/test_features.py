"""Feature tests, including the two properties that prevent lookahead."""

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


def features_at(bars: Bars, bench: Bars, entry: int, news=None, news_available: bool = False) -> dict:
    entry_date = bars.dates[entry]
    return compute_features(
        ticker="TEST",
        entry_date=entry_date,
        bars=bars,
        bench=bench,
        news=news or [],
        news_available=news_available,
        prior_rec_dates=None,
        rec_date=entry_date,
    )


def test_features_use_only_data_before_entry():
    bars = make_bars()
    bench = make_bars(start_price=300.0, step=0.7)
    entry = 300
    first = features_at(bars, bench, entry)

    tampered = Bars(bars.dates, list(bars.close), list(bars.adj), list(bars.volume))
    for index in range(entry, len(tampered.close)):
        tampered.close[index] *= 5
        tampered.adj[index] *= 5
    assert features_at(tampered, bench, entry) == first
    assert first["ret_12m"] is not None


def test_benchmark_tampering_after_entry_does_not_move_beta():
    bars = make_bars()
    bench = make_bars(start_price=300.0, step=0.7)
    entry = 300
    first = features_at(bars, bench, entry)

    tampered = Bars(bench.dates, list(bench.close), list(bench.adj), list(bench.volume))
    for index in range(entry, len(tampered.adj)):
        tampered.adj[index] *= 5
    assert features_at(bars, tampered, entry)["beta_252"] == first["beta_252"]


def test_trailing_return_matches_manual_math():
    bars = make_bars(count=300, start_price=100.0, step=1.0)
    entry = 200
    features = features_at(bars, bars, entry)
    end = entry - 1
    expected = bars.adj[end] / bars.adj[end - 63] - 1
    assert abs(features["ret_3m"] - expected) < 1e-12


def test_features_are_empty_when_there_is_too_little_history():
    bars = make_bars(count=300)
    assert features_at(bars, bars, 5) == {}


def test_news_features_distinguish_absent_from_empty():
    bars = make_bars()
    unavailable = features_at(bars, bars, 300, news_available=False)
    assert unavailable["news_count_30d"] is None

    available = features_at(
        bars,
        bars,
        300,
        news=[{"sentiment": 0.4, "title": "good"}, {"sentiment": -0.2, "title": "bad"}],
        news_available=True,
    )
    assert available["news_count_30d"] == 2
    assert available["news_sent_mean_30d"] is not None
