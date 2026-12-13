"""Descriptive analysis: which slices of history look different from the base rate.

The design goal is to make it hard to fool yourself. Every bucket reports its
sample size, a Wilson interval around its hit rate, and the spread against the
overall base rate is tested by permutation. A "pattern" is only promoted when it
survives that, and the verdict string says plainly when the data cannot support
one.
"""

from __future__ import annotations

import math
import random
from datetime import datetime, timezone
from statistics import mean, median

from .config import Settings

Z_95 = 1.959963984540054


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
    low = means[int(0.025 * len(means))]
    high = means[int(0.975 * len(means)) - 1]
    return (low, high)


def bucket_stats(rows: list[dict], key: str | None = None, label: str | None = None) -> dict:
    hits = sum(1 for row in rows if row.get("beat") == 1)
    alphas = [row["alpha"] for row in rows if row.get("alpha") is not None]
    fwds = [row["fwd_return"] for row in rows if row.get("fwd_return") is not None]
    drawdowns = [row["max_drawdown"] for row in rows if row.get("max_drawdown") is not None]
    low, high = wilson_interval(hits, len(rows))
    # The bootstrap is for display only; the permutation test below uses plain
    # hit rates so a page load stays fast.
    alpha_low, alpha_high = bootstrap_mean_ci(alphas) if len(alphas) >= 8 else (
        (min(alphas), max(alphas)) if alphas else (0.0, 0.0)
    )
    return {
        "key": key or "all",
        "label": label or (key if key and key != "all" else "All recommendations"),
        "n": len(rows),
        "hits": hits,
        "hit_rate": (hits / len(rows)) if rows else None,
        "ci_low": low,
        "ci_high": high,
        "mean_alpha": mean(alphas) if alphas else None,
        "median_alpha": median(alphas) if alphas else None,
        "alpha_ci_low": alpha_low,
        "alpha_ci_high": alpha_high,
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
    usable = [item for item in stats if item["n"] >= 8]
    spread = None
    if len(usable) >= 2:
        spread = (max(item["hit_rate"] for item in usable) - min(item["hit_rate"] for item in usable))
    return {"name": name, "buckets": stats, "spread": spread}


def permutation_spread_test(rows: list[dict], key_fn, iterations: int = 200, seed: int = 11) -> float | None:
    """Probability of seeing this hit-rate spread if labels were random."""
    real = _spread_for(rows, key_fn)
    if real is None:
        return None
    rng = random.Random(seed)
    beats = [row.get("beat") for row in rows]
    count = 0
    for _ in range(iterations):
        shuffled = beats[:]
        rng.shuffle(shuffled)
        synthetic = []
        for row, beat in zip(rows, shuffled):
            copy = dict(row)
            copy["beat"] = beat
            synthetic.append(copy)
        spread = _spread_for(synthetic, key_fn)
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
        if len(group) >= 8
    ]
    if len(rates) < 2:
        return None
    return max(rates) - min(rates)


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
    groups = {}
    for name, key_fn in GROUP_DEFINITIONS.items():
        group = _group(rows, name, key_fn)
        # Only pre-registered slices are tested, and a calendar year is never
        # one of them: year buckets are pure data mining, so they stay
        # descriptive.
        if name in PROMOTABLE_GROUPS and len(rows) >= settings.min_labels_for_analysis:
            group["p_value"] = permutation_spread_test(rows, key_fn)
        else:
            group["p_value"] = None
        groups[name] = group

    verdict = _verdict(rows, groups, settings)
    return {
        "horizon": horizon,
        "generated_at": datetime.now(tz=timezone.utc).isoformat(timespec="seconds"),
        "n": len(rows),
        "overall": overall,
        "groups": groups,
        "verdict": verdict,
        "censored": len(panel) - len(rows),
    }


def _verdict(rows: list[dict], groups: dict, settings: Settings) -> dict:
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

    base_rate = sum(1 for row in rows if row.get("beat") == 1) / n
    candidates = []
    for name, group in groups.items():
        p_value = group.get("p_value")
        if p_value is None or p_value > 0.10:
            continue
        for bucket in group["buckets"]:
            if bucket["n"] < 20:
                continue
            if bucket["ci_low"] > base_rate:
                candidates.append((name, bucket, p_value))
    candidates.sort(key=lambda item: (-(item[1]["hit_rate"] - base_rate), -item[1]["n"]))

    best = candidates[0] if candidates else None
    strongest = max((group["spread"] or 0.0) for group in groups.values())
    caveats = [
        f"Base rate is {base_rate:.0%}: {sum(1 for r in rows if r.get('beat') == 1)} of {n} recommendations beat the benchmark.",
        "Slices with fewer than 15 outcomes are hidden from this verdict on purpose.",
        "Every comparison you look at costs statistical power; a single interesting slice among dozens is expected by chance.",
    ]

    if best and strongest >= 0.15 and (best[2] is None or best[2] <= 0.10):
        name, bucket, p_value = best
        return {
            "level": "moderate",
            "headline": f"{bucket['label']} beat the benchmark {bucket['hit_rate']:.0%} of the time ({bucket['n']} cases)",
            "detail": (
                f"That is {bucket['hit_rate'] - base_rate:+.0%} against the {base_rate:.0%} base rate, in the "
                f"'{name}' slice. Seen in-sample; it still needs to hold up on recommendations the model has not "
                "seen yet."
            ),
            "caveats": caveats,
        }
    if best:
        name, bucket, p_value = best
        return {
            "level": "weak",
            "headline": "Some slices differ, but not enough to rely on",
            "detail": (
                f"The strongest usable slice was '{bucket['label']}' at {bucket['hit_rate']:.0%} "
                f"({bucket['n']} cases) against a {base_rate:.0%} base rate. The difference is inside what "
                "chance produces at this sample size."
            ),
            "caveats": caveats,
        }
    return {
        "level": "weak",
        "headline": "No slice separates from the base rate",
        "detail": (
            f"Across {n} completed recommendations, every usable slice sits within noise of the {base_rate:.0%} "
            "base rate. That is a real finding: so far, these features do not tell good recommendations from bad."
        ),
        "caveats": caveats,
    }
