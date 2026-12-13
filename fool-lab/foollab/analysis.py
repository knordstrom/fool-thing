"""Descriptive analysis: which slices of history look different from the base rate.

The design goal is to make it hard to fool yourself:

* Every bucket reports its sample size and an interval around its hit rate.
* Intervals resample **tickers**, not rows, because recommendations for the same
  stock share a fate and overlapping holding windows are not independent
  observations. Treating them as independent produces intervals that are far too
  narrow.
* The spread of a slice is tested by permutation, and the family of tests is
  corrected with Benjamini-Hochberg. A slice is only promoted when its *adjusted*
  p-value survives.
* Calendar years stay descriptive: they are never tested or promoted, because a
  year bucket is data mining by construction.
"""

from __future__ import annotations

import math
import random
from datetime import UTC, datetime
from statistics import mean, median

from .config import Settings

Z_95 = 1.959963984540054
MIN_BUCKET_DISPLAY = 10
MIN_BUCKET_VERDICT = 20
MIN_BUCKET_TICKERS = 4
FDR_Q = 0.10


def wilson_interval(successes: int, total: int, z: float = Z_95) -> tuple[float, float]:
    if total <= 0:
        return (0.0, 1.0)
    phat = successes / total
    denominator = 1 + z * z / total
    centre = (phat + z * z / (2 * total)) / denominator
    margin = z * math.sqrt((phat * (1 - phat) + z * z / (4 * total)) / total) / denominator
    return (max(0.0, centre - margin), min(1.0, centre + margin))


def bootstrap_mean_ci(values: list[float], iterations: int = 500, seed: int = 7) -> tuple[float, float]:
    if not values:
        return (0.0, 0.0)
    if len(values) < 5:
        return (min(values), max(values))
    rng = random.Random(seed)
    means = []
    for _ in range(iterations):
        sample = [values[rng.randrange(len(values))] for _ in range(len(values))]
        means.append(sum(sample) / len(sample))
    means.sort()
    return (means[int(0.025 * len(means))], means[int(0.975 * len(means)) - 1])


def _ticker_groups(rows: list[dict]) -> dict[str, list[dict]]:
    groups: dict[str, list[dict]] = {}
    for index, row in enumerate(rows):
        groups.setdefault(row.get("ticker") or f"row-{index}", []).append(row)
    return groups


def cluster_bootstrap_ci(rows: list[dict], statistic, iterations: int = 400, seed: int = 13) -> tuple[float, float] | None:
    """Percentile interval from resampling whole tickers with replacement."""
    groups = _ticker_groups(rows)
    if len(groups) < 4:
        return None
    keys = list(groups)
    rng = random.Random(seed)
    values = []
    for _ in range(iterations):
        sample: list[dict] = []
        for _ in range(len(keys)):
            sample.extend(groups[keys[rng.randrange(len(keys))]])
        try:
            values.append(float(statistic(sample)))
        except (ValueError, ZeroDivisionError):
            continue
    if len(values) < 20:
        return None
    values.sort()
    return (values[int(0.025 * len(values))], values[int(0.975 * len(values)) - 1])


def bucket_stats(rows: list[dict], key: str | None = None, label: str | None = None) -> dict:
    hits = sum(1 for row in rows if row.get("beat") == 1)
    alphas = [row["alpha"] for row in rows if row.get("alpha") is not None]
    fwds = [row["fwd_return"] for row in rows if row.get("fwd_return") is not None]
    drawdowns = [row["max_drawdown"] for row in rows if row.get("max_drawdown") is not None]
    tickers = len({row.get("ticker") for row in rows if row.get("ticker")})

    rate = (hits / len(rows)) if rows else None
    hit_ci = cluster_bootstrap_ci(
        rows, lambda sample: sum(1 for row in sample if row.get("beat") == 1) / len(sample)
    )
    clustered = hit_ci is not None
    if hit_ci is None:
        # Too few tickers to resample: report Wilson, but a bucket like this is
        # never allowed to drive the verdict (see _verdict).
        hit_ci = wilson_interval(hits, len(rows))

    alpha_ci = None
    if len(alphas) >= 8:
        alpha_ci = cluster_bootstrap_ci(
            [row for row in rows if row.get("alpha") is not None],
            lambda sample: mean(row["alpha"] for row in sample),
        )
    if alpha_ci is None:
        alpha_ci = bootstrap_mean_ci(alphas)

    return {
        "key": key or "all",
        "label": label or (key if key and key != "all" else "All recommendations"),
        "n": len(rows),
        "tickers": tickers,
        "hits": hits,
        "hit_rate": rate,
        "ci_low": hit_ci[0],
        "ci_high": hit_ci[1],
        "ci_method": "ticker cluster bootstrap" if clustered else "Wilson (few tickers)",
        "mean_alpha": mean(alphas) if alphas else None,
        "median_alpha": median(alphas) if alphas else None,
        "alpha_ci_low": alpha_ci[0],
        "alpha_ci_high": alpha_ci[1],
        "mean_fwd": mean(fwds) if fwds else None,
        "mean_max_dd": mean(drawdowns) if drawdowns else None,
    }


def _tercile_bucket(value: float | None) -> str | None:
    if value is None:
        return None
    if value < -0.10:
        return "low"
    if value > 0.10:
        return "high"
    return "mid"


def _vol_bucket(value: float | None) -> str | None:
    if value is None:
        return None
    if value < 0.25:
        return "calm"
    if value < 0.45:
        return "normal"
    return "turbulent"


def _dd_bucket(value: float | None) -> str | None:
    if value is None:
        return None
    if value > -0.05:
        return "at highs"
    if value > -0.20:
        return "mild dip"
    return "deep dip"


def _news_bucket(value: float | None) -> str | None:
    if value is None:
        return None
    if value < -0.05:
        return "negative"
    if value > 0.05:
        return "positive"
    return "neutral"


def _burst_bucket(value: float | None) -> str | None:
    if value is None:
        return None
    if value <= 0:
        return "first in 30d"
    if value == 1:
        return "second in 30d"
    return "cluster (3+)"


def _analyst_bucket(row: dict) -> str:
    return row.get("analyst") or "unknown"


def _group(rows: list[dict], name: str, key_fn) -> dict:
    buckets: dict[str, list[dict]] = {}
    for row in rows:
        key = key_fn(row)
        if key is None:
            continue
        buckets.setdefault(str(key), []).append(row)
    stats = [bucket_stats(group, key=key) for key, group in buckets.items()]
    stats.sort(key=lambda item: (-(item["hit_rate"] or 0), -item["n"]))
    usable = [item for item in stats if item["n"] >= MIN_BUCKET_DISPLAY]
    spread = None
    if len(usable) >= 2:
        spread = max(item["hit_rate"] for item in usable) - min(item["hit_rate"] for item in usable)
    return {"name": name, "buckets": stats, "spread": spread}


def _modal_key_per_ticker(rows: list[dict], key_fn) -> dict[str, str]:
    """One slice per ticker: the slice most of its rows belong to.

    Cluster inference needs a ticker to be a single unit. Recommendations for
    the same stock can fall into different slices (two analysts, a regime
    change), so each ticker is summarized by its modal slice and its rows move
    together.
    """
    counts: dict[str, dict[str, int]] = {}
    for row in rows:
        key = key_fn(row)
        if key is None:
            continue
        ticker = row.get("ticker") or "unknown"
        counts.setdefault(ticker, {})
        counts[ticker][str(key)] = counts[ticker].get(str(key), 0) + 1
    return {ticker: max(slices.items(), key=lambda item: item[1])[0] for ticker, slices in counts.items()}


def _spread_with_ticker_keys(rows: list[dict], key_fn, assignment: dict[str, str], fallback: dict[str, str]) -> float | None:
    assigned: list[dict] = []
    for row in rows:
        ticker = row.get("ticker") or "unknown"
        copy = dict(row)
        copy["_cluster_key"] = assignment.get(ticker, fallback.get(ticker))
        assigned.append(copy)
    return _spread_for(assigned, lambda item: item.get("_cluster_key"))


def permutation_spread_test(rows: list[dict], key_fn, iterations: int = 400, seed: int = 11) -> float | None:
    """Cluster-randomization test of the hit-rate spread between slices.

    The randomization unit is the ticker, not the row: a ticker's slice label is
    shuffled onto another ticker and all of its rows move together. That keeps
    within-ticker correlation intact, which a row-level shuffle (or a
    bucket-key bijection) would destroy.
    """
    modal = _modal_key_per_ticker(rows, key_fn)
    if len(modal) < MIN_BUCKET_TICKERS or len(set(modal.values())) < 2:
        return None
    real = _spread_with_ticker_keys(rows, key_fn, modal, modal)
    if real is None:
        return None

    tickers = list(modal)
    labels = [modal[ticker] for ticker in tickers]
    rng = random.Random(seed)
    count = 0
    for _ in range(iterations):
        shuffled = labels[:]
        rng.shuffle(shuffled)
        spare = dict(zip(tickers, shuffled, strict=True))
        spread = _spread_with_ticker_keys(rows, key_fn, spare, modal)
        if spread is not None and spread >= real:
            count += 1
    return (count + 1) / (iterations + 1)


def _spread_for(rows: list[dict], key_fn) -> float | None:
    buckets: dict[str, list[dict]] = {}
    for row in rows:
        key = key_fn(row)
        if key is None:
            continue
        buckets.setdefault(str(key), []).append(row)
    rates = [
        sum(1 for row in group if row.get("beat") == 1) / len(group)
        for group in buckets.values()
        if len(group) >= MIN_BUCKET_DISPLAY
    ]
    if len(rates) < 2:
        return None
    return max(rates) - min(rates)


def benjamini_hochberg(p_values: dict[str, float], q: float = FDR_Q) -> dict[str, float]:
    """Adjusted p-values; a slice is a finding only when its adjusted value <= q."""
    items = sorted(p_values.items(), key=lambda item: item[1])
    count = len(items)
    adjusted: dict[str, float] = {}
    running = 1.0
    for rank in range(count, 0, -1):
        name, p_value = items[rank - 1]
        running = min(running, p_value * count / rank)
        adjusted[name] = min(1.0, running)
    return adjusted


GROUP_DEFINITIONS = {
    "action": lambda row: row.get("action"),
    "service": lambda row: row.get("service") or "unknown",
    "analyst": _analyst_bucket,
    "momentum": lambda row: _tercile_bucket(row["features"].get("ret_12m")),
    "trend": lambda row: (
        None
        if row["features"].get("above_ma200") is None
        else ("above 200d" if row["features"]["above_ma200"] else "below 200d")
    ),
    "volatility": lambda row: _vol_bucket(row["features"].get("vol_60d")),
    "drawdown": lambda row: _dd_bucket(row["features"].get("dd_52w")),
    "market_regime": lambda row: (
        None
        if row["features"].get("bench_above_ma200") is None
        else ("bull (SPY>200d)" if row["features"]["bench_above_ma200"] else "bear (SPY<200d)")
    ),
    "news_tone": lambda row: _news_bucket(row["features"].get("news_sent_mean_30d")),
    "rec_burst": lambda row: _burst_bucket(row["features"].get("recs_last_30d")),
    # Descriptive only: never tested, never promoted.
    "year": lambda row: row["rec_date"][:4],
}

PROMOTABLE_GROUPS = {
    "action",
    "service",
    "analyst",
    "momentum",
    "trend",
    "volatility",
    "market_regime",
    "news_tone",
    "rec_burst",
    "drawdown",
}


def summarize(panel: list[dict], settings: Settings, horizon: int) -> dict:
    rows = [row for row in panel if row.get("beat") is not None and row.get("alpha") is not None]
    overall = bucket_stats(rows)
    tickers = sorted({row.get("ticker") for row in rows if row.get("ticker")})
    overall["tickers"] = len(tickers)
    overall["effective_n"] = len(tickers)
    base_ci = cluster_bootstrap_ci(
        rows, lambda sample: sum(1 for row in sample if row.get("beat") == 1) / len(sample)
    )
    overall["base_rate_ci_low"] = base_ci[0] if base_ci else overall["ci_low"]
    overall["base_rate_ci_high"] = base_ci[1] if base_ci else overall["ci_high"]
    if base_ci:
        if base_ci[0] > 0.5:
            overall["vs_50"] = "above"
        elif base_ci[1] < 0.5:
            overall["vs_50"] = "below"
        else:
            overall["vs_50"] = "indistinguishable"

    groups: dict[str, dict] = {}
    p_values: dict[str, float] = {}
    for name, key_fn in GROUP_DEFINITIONS.items():
        group = _group(rows, name, key_fn)
        group["p_value"] = None
        group["p_adjusted"] = None
        if name in PROMOTABLE_GROUPS and len(rows) >= settings.min_labels_for_analysis:
            p_value = permutation_spread_test(rows, key_fn)
            group["p_value"] = p_value
            if p_value is not None:
                p_values[name] = p_value
        groups[name] = group

    adjusted = benjamini_hochberg(p_values)
    for name, value in adjusted.items():
        groups[name]["p_adjusted"] = value

    verdict = _verdict(rows, groups, overall, settings)
    return {
        "horizon": horizon,
        "generated_at": datetime.now(tz=UTC).isoformat(timespec="seconds"),
        "n": len(rows),
        "overall": overall,
        "groups": groups,
        "verdict": verdict,
        "censored": len(panel) - len(rows),
        "thresholds": {"display": MIN_BUCKET_DISPLAY, "verdict": MIN_BUCKET_VERDICT, "fdr_q": FDR_Q},
    }


def _verdict(rows: list[dict], groups: dict, overall: dict, settings: Settings) -> dict:
    n = len(rows)
    if n == 0:
        return {
            "level": "none",
            "headline": "No completed recommendations yet",
            "detail": "Import history or wait for holding windows to close; nothing can be validated from zero outcomes.",
            "caveats": [],
        }
    if n < settings.min_labels_for_analysis:
        return {
            "level": "insufficient",
            "headline": f"Only {n} completed recommendations",
            "detail": (
                f"Below the {settings.min_labels_for_analysis} needed for even a rough read. "
                "Treat every number here as noise and do not size positions from it."
            ),
            "caveats": ["Too few outcomes to distinguish skill from luck."],
        }

    base_rate = (sum(1 for row in rows if row.get("beat") == 1) / n) if n else 0.0
    caveats = [
        f"Base rate is {base_rate:.0%} ({sum(1 for r in rows if r.get('beat') == 1)} of {n} recommendations).",
        f"{overall.get('tickers', 0)} distinct tickers carry these {n} outcomes. Intervals resample tickers when at "
        f"least {MIN_BUCKET_TICKERS} are present; smaller slices show a Wilson interval and are never promoted.",
        f"Slices under {MIN_BUCKET_DISPLAY} outcomes are hidden, and a slice is only promoted when its "
        f"Benjamini-Hochberg adjusted p-value is at most {FDR_Q}.",
        "Calendar-year slices are descriptive only and never promoted.",
    ]

    candidates = []
    for name, group in groups.items():
        adjusted = group.get("p_adjusted")
        spread = group.get("spread")
        if adjusted is None or adjusted > FDR_Q or spread is None or spread < 0.15:
            continue
        for bucket in group["buckets"]:
            if bucket["n"] < MIN_BUCKET_VERDICT:
                continue
            # A bucket made of one or two stocks cannot be distinguished from a
            # single company's luck; only clustered intervals may promote.
            if bucket["tickers"] < MIN_BUCKET_TICKERS:
                continue
            if bucket["ci_low"] > base_rate:
                candidates.append((name, bucket, adjusted))
    candidates.sort(key=lambda item: (-(item[1]["hit_rate"] - base_rate), -item[1]["n"]))

    if candidates:
        name, bucket, adjusted = candidates[0]
        return {
            "level": "moderate",
            "headline": f"{bucket['label']} beat the benchmark {bucket['hit_rate']:.0%} of the time ({bucket['n']} cases)",
            "detail": (
                f"That is {bucket['hit_rate'] - base_rate:+.0%} against the {base_rate:.0%} base rate, in the "
                f"'{name}' slice, with a Benjamini-Hochberg adjusted p-value of {adjusted:.2f}. It was measured "
                "out-of-sample only in the sense that the split is historical; it still needs to hold up on "
                "future recommendations."
            ),
            "caveats": caveats,
        }

    tested = [group for group in groups.values() if group.get("p_adjusted") is not None]
    if not tested:
        return {
            "level": "weak",
            "headline": "Not enough repeatable structure to test",
            "detail": (
                f"Across {n} recommendations there was no slice with enough outcomes in every bucket to run a "
                "permutation test. That is a sample-size limit, not a finding."
            ),
            "caveats": caveats,
        }
    return {
        "level": "weak",
        "headline": "No slice survives correction",
        "detail": (
            f"Across {n} recommendations, no slice both cleared the Benjamini-Hochberg threshold and separated "
            f"from the {base_rate:.0%} base rate. That is a real finding: so far these features do not tell good "
            "recommendations from bad."
        ),
        "caveats": caveats,
    }
