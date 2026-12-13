"""Feature extraction, computed as of a recommendation date.

The one rule that matters: nothing here may use a bar dated on or after the
entry date. Trailing windows end at the last bar *before* entry, so a
recommendation cannot be scored with knowledge of its own outcome. Benchmark
statistics are date-aligned rather than index-aligned, because the two series
can have different holidays or missing days; index alignment would silently
read benchmark bars from after entry.

`tests/test_features.py` pins both properties down by tampering with future
prices on each series in turn and asserting the features do not move.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from statistics import mean, pstdev

TRADING_DAYS_52W = 252
TRADING_DAYS_60D = 60


@dataclass
class Bars:
    dates: list[str]
    close: list[float]
    adj: list[float]
    volume: list[float]

    def __len__(self) -> int:
        return len(self.dates)

    @classmethod
    def from_rows(cls, rows: list[dict]) -> Bars:
        dates, close, adj, volume = [], [], [], []
        for row in rows:
            if row.get("close") is None:
                continue
            dates.append(row["date"])
            value = float(row["close"])
            close.append(value)
            adj.append(float(row["adj_close"]) if row.get("adj_close") is not None else value)
            volume.append(float(row.get("volume") or 0.0))
        return cls(dates, close, adj, volume)

    def index_on_or_after(self, iso_date: str) -> int | None:
        for index, value in enumerate(self.dates):
            if value >= iso_date:
                return index
        return None

    def index_after(self, iso_date: str) -> int | None:
        """First index strictly after iso_date: the next trading day's close."""
        for index, value in enumerate(self.dates):
            if value > iso_date:
                return index
        return None

    def index_before(self, iso_date: str) -> int:
        """Highest index strictly before iso_date, or -1."""
        result = -1
        for index, value in enumerate(self.dates):
            if value < iso_date:
                result = index
            else:
                break
        return result


def _ret(values: list[float], end: int, window: int) -> float | None:
    start = end - window
    if start < 0 or end >= len(values):
        return None
    base = values[start]
    if base <= 0:
        return None
    return values[end] / base - 1.0


def _daily_returns(values: list[float], end: int, window: int) -> list[float]:
    start = max(1, end - window + 1)
    out = []
    for index in range(start, end + 1):
        prev = values[index - 1]
        if prev > 0:
            out.append(values[index] / prev - 1.0)
    return out


def _aligned_beta(asset: Bars, bench: Bars, entry_date: str, window: int) -> float | None:
    """Beta on dates both series share, all strictly before entry."""
    bench_returns: dict[str, float] = {}
    for index in range(1, len(bench.adj)):
        if bench.dates[index] >= entry_date:
            break
        previous = bench.adj[index - 1]
        if previous > 0:
            bench_returns[bench.dates[index]] = bench.adj[index] / previous - 1.0

    pairs: list[tuple[float, float]] = []
    for index in range(1, len(asset.adj)):
        if asset.dates[index] >= entry_date:
            break
        previous = asset.adj[index - 1]
        benchmark_return = bench_returns.get(asset.dates[index])
        if previous > 0 and benchmark_return is not None:
            pairs.append((asset.adj[index] / previous - 1.0, benchmark_return))
    pairs = pairs[-window:]
    if len(pairs) < 20:
        return None

    asset_returns = [pair[0] for pair in pairs]
    benchmark_returns = [pair[1] for pair in pairs]
    size = len(pairs)
    asset_mean = mean(asset_returns)
    bench_mean = mean(benchmark_returns)
    variance = sum((b - bench_mean) ** 2 for b in benchmark_returns) / (size - 1)
    if variance <= 0:
        return None
    covariance = sum((a - asset_mean) * (b - bench_mean) for a, b in zip(asset_returns, benchmark_returns, strict=True)) / (size - 1)
    return covariance / variance


def _max_drawdown(values: list[float], end: int, window: int) -> float | None:
    start = max(0, end - window + 1)
    if end - start < 5:
        return None
    peak = values[start]
    worst = 0.0
    for value in values[start : end + 1]:
        peak = max(peak, value)
        if peak > 0:
            worst = min(worst, value / peak - 1.0)
    return worst


def compute_features(
    *,
    ticker: str,
    entry_date: str,
    bars: Bars,
    bench: Bars,
    news: list[dict] | None = None,
    news_available: bool = False,
    prior_rec_dates: list[str] | None = None,
    rec_date: str,
) -> dict[str, float | None]:
    """Trailing features available at the close before `entry_date`."""
    end = bars.index_before(entry_date)
    if end < 20:
        return {}

    close = bars.close
    adj = bars.adj

    features: dict[str, float | None] = {}
    features["ret_1m"] = _ret(adj, end, 21)
    features["ret_3m"] = _ret(adj, end, 63)
    features["ret_6m"] = _ret(adj, end, 126)
    features["ret_12m"] = _ret(adj, end, 252)

    daily = _daily_returns(adj, end, TRADING_DAYS_60D)
    features["vol_60d"] = pstdev(daily) * math.sqrt(252) if len(daily) >= 20 else None

    window_52 = close[max(0, end - TRADING_DAYS_52W + 1) : end + 1]
    features["dd_52w"] = (close[end] / max(window_52) - 1.0) if window_52 and max(window_52) > 0 else None
    features["max_dd_60d"] = _max_drawdown(adj, end, TRADING_DAYS_60D)

    features["above_ma50"] = _above_ma(close, end, 50)
    features["above_ma200"] = _above_ma(close, end, 200)

    bench_end = bench.index_before(entry_date)
    features["beta_252"] = _aligned_beta(bars, bench, entry_date, 252)
    features["bench_ret_3m"] = _ret(bench.adj, bench_end, 63) if bench_end >= 20 else None
    features["bench_above_ma200"] = _above_ma(bench.close, bench_end, 200) if bench_end >= 0 else None

    # Slices are the same length by construction; zero-volume days are filtered
    # after multiplying so prices and volumes cannot drift out of alignment.
    window_close = close[max(0, end - 59) : end + 1]
    window_volume = bars.volume[max(0, end - 59) : end + 1]
    dollar = [c * v for c, v in zip(window_close, window_volume, strict=True) if v]
    features["log_dollar_vol_60d"] = math.log10(mean(dollar)) if dollar and mean(dollar) > 0 else None

    if news_available:
        window = [item for item in (news or []) if item.get("sentiment") is not None]
        features["news_count_30d"] = float(len(news or []))
        features["news_sent_mean_30d"] = mean(item["sentiment"] for item in window) if window else None
        features["news_sent_std_30d"] = pstdev(item["sentiment"] for item in window) if len(window) > 1 else None
    else:
        # None means "not available", which is different from "there was no news".
        features["news_count_30d"] = None
        features["news_sent_mean_30d"] = None
        features["news_sent_std_30d"] = None

    if prior_rec_dates:
        prior = [d for d in prior_rec_dates if d < rec_date]
        features["days_since_prior_rec"] = (
            float((datetime.fromisoformat(rec_date) - datetime.fromisoformat(max(prior))).days) if prior else None
        )
        features["recs_last_30d"] = float(
            sum(1 for d in prior if (datetime.fromisoformat(rec_date) - datetime.fromisoformat(d)).days <= 30)
        )
    else:
        features["days_since_prior_rec"] = None
        features["recs_last_30d"] = 0.0

    return features


def _above_ma(values: list[float], end: int, window: int) -> float | None:
    if end + 1 < window:
        return None
    window_values = values[end - window + 1 : end + 1]
    average = mean(window_values)
    return 1.0 if values[end] > average else 0.0


NUMERIC_FEATURES = [
    "ret_1m",
    "ret_3m",
    "ret_6m",
    "ret_12m",
    "vol_60d",
    "dd_52w",
    "max_dd_60d",
    "above_ma50",
    "above_ma200",
    "beta_252",
    "bench_ret_3m",
    "bench_above_ma200",
    "log_dollar_vol_60d",
    "news_count_30d",
    "news_sent_mean_30d",
    "news_sent_std_30d",
    "days_since_prior_rec",
    "recs_last_30d",
]
