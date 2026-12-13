"""Build the modelled dataset: features as of each recommendation, plus forward labels.

Every recommendation becomes one row with:
  - trailing features known before entry (see market/features.py)
  - forward returns for each configured horizon, benchmark return, alpha, beat flag
  - the worst drawdown inside the holding window, which is often the reason a
    "correct" recommendation still feels wrong to hold

Three deliberate rules:

* Entry is the first close *strictly after* the recommendation date. The email's
  time of day is unknown, so entering at the same day's close would be
  optimistic by up to one session.
* Synthetic prices never become a labelled observation unless the run explicitly
  asked for synthetic data. A failed fetch is reported, not filled in.
* Recommendations that cannot be priced are counted and listed; they are not
  dropped, because dropping them is exactly how survivorship bias starts.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

from .config import Settings
from .market.features import Bars, compute_features
from .market.store import ensure_many, get_bars


@dataclass
class BuildReport:
    recommendations: int = 0
    with_features: int = 0
    labelled: dict[int, int] = field(default_factory=dict)
    missing_prices: list[str] = field(default_factory=list)
    unpriceable: list[str] = field(default_factory=list)
    blocked: list[str] = field(default_factory=list)
    synthetic: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "recommendations": self.recommendations,
            "with_features": self.with_features,
            "labelled": {str(k): v for k, v in self.labelled.items()},
            "missing_prices": self.missing_prices,
            "unpriceable": self.unpriceable,
            "blocked": self.blocked,
            "synthetic": self.synthetic,
        }


def _date(value: str) -> date:
    return datetime.fromisoformat(value[:10]).date()


def _clear_derived(conn: sqlite3.Connection, rec_id: int) -> None:
    conn.execute("DELETE FROM labels WHERE rec_id = ?", (rec_id,))
    conn.execute("DELETE FROM features WHERE rec_id = ?", (rec_id,))


def build_dataset(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    allow_network: bool = True,
    tickers: list[str] | None = None,
) -> BuildReport:
    """Recompute features and labels for every recommendation."""
    recs = conn.execute(
        "SELECT r.*, e.subject AS email_subject, e.sender AS email_sender, e.body AS email_body"
        " FROM recommendations r LEFT JOIN emails e ON e.id = r.email_id"
        " ORDER BY r.rec_date"
    ).fetchall()
    report = BuildReport(recommendations=len(recs))
    if not recs:
        return report

    rec_dates = [_date(row["rec_date"]) for row in recs]
    start = min(rec_dates) - timedelta(days=420)
    max_horizon = max(settings.horizons)
    end = min(max(rec_dates) + timedelta(days=int(max_horizon * 1.5) + 10), date.today())
    synthetic_allowed = settings.price_source.lower() == "synthetic"

    universe = sorted({row["ticker"] for row in recs} | {settings.benchmark})
    if tickers:
        universe = sorted(set(universe) & ({t.upper() for t in tickers} | {settings.benchmark}))

    reports = ensure_many(conn, universe, start, end, settings, allow_network=allow_network)
    failed = {item.ticker: item.error for item in reports if item.error}
    if failed:
        report.missing_prices = sorted(failed)
        report.blocked = [f"{ticker}: {error}" for ticker, error in sorted(failed.items())]

    bars_by_ticker: dict[str, Bars] = {}
    synthetic_tickers: set[str] = set()
    refused: dict[str, str] = {}
    for ticker in universe:
        rows = get_bars(conn, ticker, start, end)
        if not rows:
            continue
        sources = {row["source"] for row in rows}
        if "synthetic" in sources and not synthetic_allowed:
            refused[ticker] = "only synthetic prices are available and this run did not ask for them"
            report.synthetic.append(ticker)
            continue
        bars_by_ticker[ticker] = Bars.from_rows(rows)
        if "synthetic" in sources:
            synthetic_tickers.add(ticker)
            report.synthetic.append(ticker)

    bench = bars_by_ticker.get(settings.benchmark)
    if bench is None or len(bench) == 0:
        report.blocked.append(f"benchmark {settings.benchmark} has no usable prices")

    prior_by_ticker: dict[str, list[str]] = {}
    for row in recs:
        prior_by_ticker.setdefault(row["ticker"], []).append(row["rec_date"])

    labels_by_horizon = {horizon: 0 for horizon in settings.horizons}

    for row in recs:
        rec_id = int(row["id"])
        ticker = row["ticker"]
        bars = bars_by_ticker.get(ticker)
        if bars is None or bench is None:
            reason = refused.get(ticker) or "no usable price history"
            report.unpriceable.append(f"{ticker} ({row['rec_date']}): {reason}")
            _clear_derived(conn, rec_id)
            conn.execute("UPDATE recommendations SET status = 'unpriceable' WHERE id = ?", (rec_id,))
            continue

        entry_index = bars.index_after(row["rec_date"])
        if entry_index is None or entry_index < 1:
            report.unpriceable.append(f"{ticker} ({row['rec_date']}): no trading day after the recommendation")
            _clear_derived(conn, rec_id)
            conn.execute("UPDATE recommendations SET status = 'unpriceable' WHERE id = ?", (rec_id,))
            continue

        entry_date = bars.dates[entry_index]
        bench_entry_index = bench.index_on_or_after(entry_date)
        if bench_entry_index is None:
            report.unpriceable.append(f"{ticker} ({row['rec_date']}): benchmark has no bar on {entry_date}")
            _clear_derived(conn, rec_id)
            conn.execute("UPDATE recommendations SET status = 'unpriceable' WHERE id = ?", (rec_id,))
            continue

        news_total = conn.execute(
            "SELECT COUNT(*) FROM news WHERE ticker = ? AND published_at < ?", (ticker, entry_date)
        ).fetchone()[0]
        news_rows = [
            dict(item)
            for item in conn.execute(
                "SELECT published_at, title, sentiment FROM news WHERE ticker = ? AND published_at < ?",
                (ticker, entry_date),
            ).fetchall()
        ]
        recent_news = [
            item for item in news_rows if (_date(entry_date) - _date(item["published_at"])).days <= 30
        ]

        features = compute_features(
            ticker=ticker,
            entry_date=entry_date,
            bars=bars,
            bench=bench,
            news=recent_news,
            news_available=news_total > 0,
            prior_rec_dates=prior_by_ticker.get(ticker),
            rec_date=row["rec_date"],
        )
        features["entry_price"] = bars.adj[entry_index]
        features["bench_entry"] = bench.adj[bench_entry_index]
        # Provenance travels with the row so training can refuse a model fitted
        # on generated prices, even if a caller overlooked the setting.
        features["_synthetic"] = ticker in synthetic_tickers or settings.benchmark in synthetic_tickers

        conn.execute(
            "INSERT INTO features(rec_id, as_of, entry_date, feature_json) VALUES(?,?,?,?)"
            " ON CONFLICT(rec_id) DO UPDATE SET as_of=excluded.as_of, entry_date=excluded.entry_date,"
            " feature_json=excluded.feature_json",
            (rec_id, row["rec_date"], entry_date, json.dumps(features, allow_nan=False)),
        )
        report.with_features += 1

        conn.execute("DELETE FROM labels WHERE rec_id = ?", (rec_id,))
        for horizon in settings.horizons:
            exit_index = entry_index + horizon
            if exit_index >= len(bars):
                continue
            exit_date = bars.dates[exit_index]
            bench_exit_index = bench.index_on_or_after(exit_date)
            if bench_exit_index is None:
                continue
            fwd = bars.adj[exit_index] / bars.adj[entry_index] - 1.0
            bench_fwd = bench.adj[bench_exit_index] / bench.adj[bench_entry_index] - 1.0
            alpha = fwd - bench_fwd
            path = bars.adj[entry_index : exit_index + 1]
            peak = path[0]
            worst = 0.0
            for value in path:
                peak = max(peak, value)
                if peak > 0:
                    worst = min(worst, value / peak - 1.0)
            # Resolve the frozen prediction for this horizon exactly once. The
            # probability is never rewritten; only the outcome is attached.
            conn.execute(
                "UPDATE predictions SET outcome_alpha = COALESCE(outcome_alpha, ?),"
                " resolved_at = COALESCE(resolved_at, ?)"
                " WHERE rec_id = ? AND horizon_days = ?",
                (alpha, datetime.now(tz=UTC).isoformat(timespec="seconds"), rec_id, horizon),
            )
            conn.execute(
                "INSERT INTO labels(rec_id, horizon_days, entry_date, exit_date, fwd_return, benchmark_return,"
                " alpha, beat, max_drawdown) VALUES(?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(rec_id, horizon_days) DO UPDATE SET entry_date=excluded.entry_date,"
                " exit_date=excluded.exit_date, fwd_return=excluded.fwd_return,"
                " benchmark_return=excluded.benchmark_return, alpha=excluded.alpha, beat=excluded.beat,"
                " max_drawdown=excluded.max_drawdown",
                (
                    rec_id,
                    horizon,
                    entry_date,
                    exit_date,
                    fwd,
                    bench_fwd,
                    alpha,
                    1 if alpha > 0 else 0,
                    worst,
                ),
            )
            labels_by_horizon[horizon] += 1

        closed = conn.execute(
            "SELECT 1 FROM labels WHERE rec_id = ? AND horizon_days = ?",
            (rec_id, settings.default_horizon),
        ).fetchone()
        conn.execute(
            "UPDATE recommendations SET status = ? WHERE id = ?",
            ("closed" if closed else "open", rec_id),
        )

    conn.commit()
    report.labelled = labels_by_horizon
    return report


def load_panel(conn: sqlite3.Connection, horizon: int) -> list[dict]:
    """Recommendations joined with features and one horizon's label."""
    rows = conn.execute(
        "SELECT r.id AS rec_id, r.ticker, r.company, r.service, r.action, r.analyst, r.rec_date,"
        " r.confidence, r.status, f.feature_json, f.entry_date,"
        " l.fwd_return, l.benchmark_return, l.alpha, l.beat, l.max_drawdown, l.exit_date"
        " FROM recommendations r"
        " JOIN features f ON f.rec_id = r.id"
        " LEFT JOIN labels l ON l.rec_id = r.id AND l.horizon_days = ?"
        " ORDER BY r.rec_date",
        (horizon,),
    ).fetchall()
    panel = []
    for row in rows:
        item = dict(row)
        item["features"] = json.loads(item.pop("feature_json") or "{}")
        panel.append(item)
    return panel


def labelled_rows(conn: sqlite3.Connection, horizon: int) -> list[dict]:
    return [item for item in load_panel(conn, horizon) if item.get("beat") is not None]


def feature_vector(features: dict) -> list[float | None]:
    from .market.features import NUMERIC_FEATURES

    return [features.get(name) for name in NUMERIC_FEATURES]


def unpriceable(conn: sqlite3.Connection) -> list[dict]:
    return [
        dict(row)
        for row in conn.execute(
            "SELECT id, ticker, rec_date, status FROM recommendations WHERE status = 'unpriceable'"
            " ORDER BY rec_date DESC LIMIT 50"
        ).fetchall()
    ]
