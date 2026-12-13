"""Demo data: fictional recommendations, real market prices.

The recommendation stream is fabricated so the interface can be explored
without handing over a mailbox, but every price comes from the configured
historical provider (Yahoo by default). There is no synthetic fallback: if a
ticker cannot be priced, the demo fails and names the ticker instead of
inventing history.

The demo owns its database. It refuses to run beside recommendations it did not
create, or beside price history for tickers outside its own universe, and it
clears its own rows before reseeding so repeated runs are stable.
"""

from __future__ import annotations

import random
import sqlite3
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

from .config import Settings
from .dataset import build_dataset
from .market.store import ensure_many
from .model import train
from .ranking import rank

DEMO_TICKERS = [
    ("AAPL", "Apple"),
    ("MSFT", "Microsoft"),
    ("NVDA", "Nvidia"),
    ("SHOP", "Shopify"),
    ("CRWD", "CrowdStrike"),
    ("MELI", "MercadoLibre"),
    ("AMZN", "Amazon"),
    ("GOOGL", "Alphabet"),
    ("NET", "Cloudflare"),
    ("DDOG", "Datadog"),
    ("ZS", "Zscaler"),
    ("TSLA", "Tesla"),
]
DEMO_ANALYSTS = ["David Gardner", "Tom Gardner", "Ron Gross", "Brian Feroldi", "Emily Flippen", "Jason Moser"]
DEMO_EVIDENCE = '[{"kind": "source", "detail": "demo recommendation"}]'
DEMO_SYMBOLS = [ticker for ticker, _ in DEMO_TICKERS]


class DemoError(RuntimeError):
    """Base class for demo refusals."""


class DemoDatabaseError(DemoError):
    """The database holds data the demo did not create."""


class DemoDataError(DemoError):
    """Real historical prices could not be fetched for every demo ticker."""


def _refuse_to_mix(conn: sqlite3.Connection, benchmark: str) -> None:
    """Never add demo rows beside real recommendations or foreign tickers.

    The recommendation check compares the whole evidence document, not a
    substring. Price rows for the demo's own tickers are expected: a repeated
    run refreshes them from the real provider.
    """
    foreign_recommendations = conn.execute(
        "SELECT COUNT(*) FROM recommendations WHERE evidence IS NULL OR evidence <> ?",
        (DEMO_EVIDENCE,),
    ).fetchone()[0]
    universe = [*DEMO_SYMBOLS, benchmark.upper()]
    placeholders = ",".join("?" for _ in universe)
    foreign_prices = conn.execute(
        f"SELECT COUNT(*) FROM prices WHERE ticker NOT IN ({placeholders})", tuple(universe)
    ).fetchone()[0]
    if foreign_recommendations or foreign_prices:
        raise DemoDatabaseError(
            "This database holds data that did not come from the demo "
            f"({foreign_recommendations} recommendation(s), {foreign_prices} foreign price row(s)). "
            "Run the demo against its own database instead, for example:\n"
            "  python -m foollab --db data/demo.db demo"
        )


def _clear_previous_demo(conn: sqlite3.Connection) -> None:
    """Remove only the demo's own artifacts so repeated runs are stable.

    Foreign keys cascade from recommendations to features, labels, and
    predictions. The demo owns the run history of its database; a row for a run
    that is still in flight is preserved.
    """
    conn.execute("DELETE FROM recommendations WHERE evidence = ?", (DEMO_EVIDENCE,))
    conn.execute("DELETE FROM emails WHERE source = 'demo'")
    placeholders = ",".join("?" for _ in DEMO_SYMBOLS)
    conn.execute(f"DELETE FROM prices WHERE ticker IN ({placeholders})", tuple(DEMO_SYMBOLS))
    conn.execute("DELETE FROM runs")
    conn.execute("DELETE FROM pipeline_runs WHERE status <> 'running'")
    conn.commit()


def _fetch_real_prices(
    conn: sqlite3.Connection,
    settings: Settings,
    start: date,
    end: date,
) -> dict[str, int]:
    """Fetch historical prices for every demo ticker or fail loudly."""
    reports = ensure_many(conn, [*DEMO_SYMBOLS, settings.benchmark], start, end, settings)
    failed = [f"{report.ticker}: {report.error}" for report in reports if report.error]
    if failed:
        raise DemoDataError(
            "Could not fetch real historical prices for the demo; no synthetic fallback is used.\n"
            + "\n".join(f"  {item}" for item in failed)
        )

    counts: dict[str, int] = {}
    for ticker in [*DEMO_SYMBOLS, settings.benchmark.upper()]:
        rows = conn.execute(
            "SELECT source, COUNT(*) AS n FROM prices WHERE ticker = ? AND date >= ? AND date <= ?"
            " GROUP BY source",
            (ticker, start.isoformat(), end.isoformat()),
        ).fetchall()
        if not rows:
            raise DemoDataError(f"no historical prices for {ticker}; no synthetic fallback is used")
        sources = {row["source"] for row in rows}
        if "synthetic" in sources:
            raise DemoDataError(f"refusing synthetic prices for {ticker}")
        counts[ticker] = sum(int(row["n"]) for row in rows)
    return counts


def load_demo(conn: sqlite3.Connection, settings: Settings, count: int = 120) -> dict:
    """Seed fictional recommendations against real historical prices."""
    _refuse_to_mix(conn, settings.benchmark)
    _clear_previous_demo(conn)

    rng = random.Random(2024)
    today = date.today()
    start = today - timedelta(days=1500)
    latest_rec = today - timedelta(days=140)

    rows = []
    for index in range(count):
        offset = int((latest_rec - start).days * (index / max(1, count - 1)))
        rec_date = start + timedelta(days=offset)
        ticker, company = DEMO_TICKERS[rng.randrange(len(DEMO_TICKERS))]
        action = "buy" if rng.random() < 0.85 else "add"
        rows.append(
            (
                ticker,
                company,
                action,
                rec_date.isoformat(),
                rng.choice(DEMO_ANALYSTS),
                round(rng.uniform(0.55, 0.95), 2),
            )
        )

    # Real prices only, from the trusted provider itself: no FRED substitution,
    # no CSV fallback, and never synthetic data. A failed ticker aborts below.
    price_start = start - timedelta(days=420)
    price_settings = replace(settings, price_source="yahoo")
    price_counts = _fetch_real_prices(conn, price_settings, price_start, today)

    now = datetime.now(tz=UTC).isoformat(timespec="seconds")
    for ticker, company, action, rec_date, analyst, confidence in rows:
        conn.execute(
            "INSERT INTO recommendations(ticker, company, service, action, rec_date, analyst, confidence,"
            " evidence, status, created_at) VALUES(?,?,?,?,?,?,?,?, 'open', ?)",
            (ticker, company, "stock_advisor", action, rec_date, analyst, confidence, DEMO_EVIDENCE, now),
        )

    for offset, step in enumerate(["sync", "parse", "prices", "news", "build", "rank"]):
        when = (datetime.now(tz=UTC) - timedelta(minutes=60 - offset * 7)).isoformat(timespec="seconds")
        conn.execute(
            "INSERT INTO pipeline_runs(step, started_at, finished_at, status, counts) VALUES(?,?,?, 'ok', ?)",
            (step, when, when, "{}"),
        )
    for index in range(2):
        conn.execute(
            "INSERT INTO emails(message_id, received_at, sender, subject, body, source, parsed, created_at)"
            " VALUES(?,?,?,?,?, 'demo', 2, ?)",
            (
                f"<demo-{index}@fool.com>",
                (today - timedelta(days=3 + index * 4)).isoformat(),
                "fool@fool.com",
                "Motley Fool Weekly News: What to Watch",
                "A newsletter with no call in it.",
                now,
            ),
        )
    conn.commit()

    demo_settings = replace(settings, price_source="yahoo")
    report = build_dataset(conn, demo_settings, allow_network=False)

    models: dict[str, dict] = {}
    for horizon in demo_settings.horizons:
        result = train(conn, demo_settings, horizon)
        models[str(horizon)] = {"ok": result.ok, "n": result.n, "reason": result.reason}

    frozen = rank(conn, demo_settings, horizon=demo_settings.default_horizon, limit=500)

    return {
        "recommendations": len(rows),
        "tickers": len(DEMO_SYMBOLS) + 1,
        "prices": {"tickers": len(price_counts), "rows": sum(price_counts.values())},
        "dataset": report.as_dict(),
        "models": models,
        "open_calls": frozen["total_open"],
        "predictions": conn.execute("SELECT COUNT(*) FROM predictions").fetchone()[0],
        "warning": "recommendations are fictional; every price is real historical market data",
    }
