"""Synthetic demo data.

This exists so the interface can be explored without handing over a mailbox or
waiting for a network. Every price it writes is tagged `synthetic`, the UI says
so, and the analysis it produces is deliberately not a claim about the Motley
Fool: it is a claim about a random walk.
"""

from __future__ import annotations

import random
import sqlite3
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

from .config import Settings
from .dataset import build_dataset
from .market.providers import SyntheticProvider
from .market.store import upsert_bars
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
DEMO_EVIDENCE = '[{"kind": "source", "detail": "synthetic demo row"}]'


class DemoDatabaseError(RuntimeError):
    """The database holds data the demo did not create; synthetic rows must not mix."""


def _refuse_to_mix(conn: sqlite3.Connection) -> None:
    """Never add demo rows beside real recommendations or real prices.

    The recommendation check compares the whole evidence document, not a
    substring: a real row that merely mentions the demo in a note must not be
    mistaken for one of ours.
    """
    foreign_recommendations = conn.execute(
        "SELECT COUNT(*) FROM recommendations WHERE evidence IS NULL OR evidence <> ?",
        (DEMO_EVIDENCE,),
    ).fetchone()[0]
    foreign_prices = conn.execute(
        "SELECT COUNT(*) FROM prices WHERE source IS NULL OR source <> 'synthetic'"
    ).fetchone()[0]
    if foreign_recommendations or foreign_prices:
        raise DemoDatabaseError(
            "This database holds data that did not come from the demo "
            f"({foreign_recommendations} recommendation(s), {foreign_prices} price row(s)). "
            "Run the demo against its own database instead, for example:\n"
            "  python -m foollab --db data/demo.db demo"
        )


def _clear_previous_demo(conn: sqlite3.Connection) -> None:
    """Make the demo repeatable by removing only its own artifacts.

    Foreign keys cascade from recommendations to features, labels, and
    predictions. The demo also owns the run history of its database, which is
    why both run tables are cleared here.
    """
    conn.execute("DELETE FROM recommendations WHERE evidence = ?", (DEMO_EVIDENCE,))
    conn.execute("DELETE FROM emails WHERE source = 'demo'")
    conn.execute("DELETE FROM prices WHERE source = 'synthetic'")
    conn.execute("DELETE FROM runs")
    # Never remove the row of a run that is in flight: when the demo is launched
    # from the pipeline, its own "running" record must survive cleanup.
    conn.execute("DELETE FROM pipeline_runs WHERE status <> 'running'")
    conn.commit()


def load_demo(conn: sqlite3.Connection, settings: Settings, count: int = 120) -> dict:
    _refuse_to_mix(conn)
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

    provider = SyntheticProvider()
    price_start = start - timedelta(days=420)
    price_end = today
    for ticker, _ in DEMO_TICKERS + [("SPY", "S&P 500")]:
        bars = provider.fetch_daily(ticker, price_start, price_end)
        upsert_bars(conn, bars)

    now = datetime.now(tz=UTC).isoformat(timespec="seconds")
    for ticker, company, action, rec_date, analyst, confidence in rows:
        conn.execute(
            "INSERT INTO recommendations(ticker, company, service, action, rec_date, analyst, confidence,"
            " evidence, status, created_at) VALUES(?,?,?,?,?,?,?,?, 'open', ?)",
            (
                ticker,
                company,
                "stock_advisor",
                action,
                rec_date,
                analyst,
                confidence,
                DEMO_EVIDENCE,
                now,
            ),
        )
    conn.commit()

    # The demo's prices are synthetic, so the run must explicitly ask for them;
    # a normal run would (correctly) refuse to label anything from them.
    demo_settings = replace(settings, price_source="synthetic")
    report = build_dataset(conn, demo_settings, allow_network=False)
    # Recent pipeline runs and a couple of no-call emails, so the demo shows
    # what a live installation looks like rather than an empty rail.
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

    frozen = rank(conn, demo_settings, horizon=demo_settings.default_horizon, limit=500)

    return {
        "open_calls": frozen["total_open"],
        "predictions": conn.execute("SELECT COUNT(*) FROM predictions").fetchone()[0],
        "recommendations": len(rows),
        "tickers": len(DEMO_TICKERS) + 1,
        "dataset": report.as_dict(),
        "models": "skipped: synthetic prices are never used for modeling",
        "warning": "prices are synthetic; do not read these results as evidence about real recommendations",
    }
