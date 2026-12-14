"""Command line interface: the pipeline in the order it is meant to run.

    python -m foollab sync           # pull new mail over IMAP
    python -m foollab ingest FILE    # import an .mbox or a .csv
    python -m foollab prices         # fetch history for every ticker
    python -m foollab news           # fetch headlines
    python -m foollab build          # features + labels
    python -m foollab analyze        # descriptive slices and verdict
    python -m foollab train          # walk-forward model
    python -m foollab rank           # priority list
    python -m foollab serve          # local web UI
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

from . import __version__
from .analysis import summarize
from .config import Settings
from .config import settings as load_settings
from .dataset import build_dataset, load_panel
from .db import session
from .ingest import reprocess
from .ingest.csv_import import import_csv_text
from .ingest.imap_sync import sync_imap
from .ingest.mbox_import import ingest_mbox
from .market.store import ensure_many
from .model import train as train_model
from .news import fetch_many
from .pipeline import run_all
from .ranking import rank
from .vault import VaultError


def _print_json(payload: dict) -> None:
    print(json.dumps(payload, indent=2, default=str))


def cmd_init(args, settings: Settings) -> int:
    with session(settings.db_path) as conn:
        count = conn.execute("SELECT COUNT(*) AS n FROM recommendations").fetchone()["n"]
    print(f"database ready at {settings.db_path} ({count} recommendations)")
    return 0


def _iso_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("expected YYYY-MM-DD") from exc


def cmd_sync(args, settings: Settings) -> int:
    if args.since is not None and args.since > date.today():
        print("sync: --since cannot be in the future", file=sys.stderr)
        return 2
    try:
        with session(settings.db_path) as conn:
            stats = sync_imap(conn, settings, limit=args.limit, since=args.since)
    except (VaultError, RuntimeError) as exc:
        print(f"sync: {exc}", file=sys.stderr)
        return 1
    _print_json(stats)
    return 0


def cmd_ingest(args, settings: Settings) -> int:
    path = Path(args.path).expanduser()
    if not path.is_file():
        print(f"no such file: {path}", file=sys.stderr)
        return 2
    with session(settings.db_path) as conn:
        if path.suffix.lower() in {".csv", ".txt"} and args.format in {"auto", "csv"}:
            stats = import_csv_text(conn, path.read_text(encoding="utf-8"))
        else:
            stats = ingest_mbox(conn, path, settings)
    _print_json(stats)
    return 0


def cmd_reprocess(args, settings: Settings) -> int:
    with session(settings.db_path) as conn:
        stats = reprocess(conn, only_unparsed=not args.all)
    _print_json(stats)
    return 0


def cmd_prices(args, settings: Settings) -> int:
    with session(settings.db_path) as conn:
        recs = conn.execute("SELECT ticker, MIN(rec_date) AS first, MAX(rec_date) AS last FROM recommendations GROUP BY ticker").fetchall()
        if not recs:
            print("no recommendations yet", file=sys.stderr)
            return 1
        settings_horizon = max(settings.horizons)
        from datetime import date, datetime, timedelta

        start = datetime.fromisoformat(min(row["first"] for row in recs)).date() - timedelta(days=420)
        end = min(
            datetime.fromisoformat(max(row["last"] for row in recs)).date() + timedelta(days=int(settings_horizon * 1.5)),
            date.today(),
        )
        reports = ensure_many(
            conn,
            [row["ticker"] for row in recs] + [settings.benchmark],
            start,
            end,
            settings,
            allow_network=not args.offline,
        )
    _print_json(
        {
            "tickers": len(reports),
            "failed": [{"ticker": item.ticker, "error": item.error} for item in reports if item.error],
            "synthetic": [item.ticker for item in reports if item.source == "synthetic"],
        }
    )
    return 0


def cmd_news(args, settings: Settings) -> int:
    with session(settings.db_path) as conn:
        rows = conn.execute(
            "SELECT DISTINCT ticker, company FROM recommendations WHERE status = 'open'"
        ).fetchall()
        stats = fetch_many(conn, [(row["ticker"], row["company"]) for row in rows])
    _print_json(stats)
    return 0


def cmd_build(args, settings: Settings) -> int:
    with session(settings.db_path) as conn:
        report = build_dataset(conn, settings, allow_network=not args.offline)
    _print_json(report.as_dict())
    return 0


def cmd_analyze(args, settings: Settings) -> int:
    with session(settings.db_path) as conn:
        panel = load_panel(conn, args.horizon)
        result = summarize(panel, settings, args.horizon)
    _print_json(result)
    return 0


def cmd_train(args, settings: Settings) -> int:
    with session(settings.db_path) as conn:
        result = train_model(conn, settings, args.horizon, minimum=args.min_labels)
    _print_json(
        {
            "ok": result.ok,
            "horizon": result.horizon,
            "n": result.n,
            "reason": result.reason,
            "metrics": result.metrics,
        }
    )
    return 0 if result.ok else 1


def cmd_rank(args, settings: Settings) -> int:
    with session(settings.db_path) as conn:
        result = rank(conn, settings, horizon=args.horizon, limit=args.limit)
    _print_json(result)
    return 0


def cmd_serve(args, settings: Settings) -> int:
    import uvicorn

    from .web.app import create_app

    app = create_app(settings)
    print(f"Fool Lab on http://{args.host}:{args.port}")
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


def cmd_weekly(args, settings: Settings) -> int:
    """Sync, rebuild, retrain, and re-score in one recorded run."""
    stats = run_all(settings)
    _print_json(stats)
    return 0


def cmd_version(args, settings: Settings) -> int:
    print(__version__)
    return 0


def cmd_demo(args, settings: Settings) -> int:
    """Load a synthetic dataset so the UI is explorable without mail or network."""
    from .demo import DemoError, load_demo

    try:
        with session(settings.db_path) as conn:
            stats = load_demo(conn, settings)
    except DemoError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    _print_json(stats)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="foollab", description="Research and validate Motley Fool recommendations.")
    parser.add_argument("--db", help="database path (default: data/fool_lab.db)")
    parser.add_argument("--no-network", action="store_true", help="never call out to the network")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="create the database").set_defaults(func=cmd_init)
    sub.add_parser("version", help="print the version").set_defaults(func=cmd_version)
    sub.add_parser("weekly", help="sync, rebuild, retrain, and re-score").set_defaults(func=cmd_weekly)

    p = sub.add_parser("sync", help="pull new mail over IMAP")
    p.add_argument("--limit", type=int, default=2000, help="newest messages to fetch when no --since is given")
    p.add_argument(
        "--since",
        type=_iso_date,
        metavar="YYYY-MM-DD",
        help="fetch every matching message on or after this date (backfills older recommendations)",
    )
    p.set_defaults(func=cmd_sync)

    p = sub.add_parser("ingest", help="import an mbox or CSV file")
    p.add_argument("path")
    p.add_argument("--format", choices=["auto", "mbox", "csv"], default="auto")
    p.set_defaults(func=cmd_ingest)

    p = sub.add_parser("reprocess", help="re-run the parser over stored emails")
    p.add_argument("--all", action="store_true", help="reparse every email, not just unparsed ones")
    p.set_defaults(func=cmd_reprocess)

    p = sub.add_parser("prices", help="fetch price history")
    p.add_argument("--offline", action="store_true", help="use only cached/CSV data")
    p.set_defaults(func=cmd_prices)

    p = sub.add_parser("news", help="fetch headlines for open recommendations")
    p.set_defaults(func=cmd_news)

    p = sub.add_parser("build", help="compute features and forward labels")
    p.add_argument("--offline", action="store_true")
    p.set_defaults(func=cmd_build)

    p = sub.add_parser("analyze", help="describe slices of completed recommendations")
    p.add_argument("--horizon", type=int, default=None)
    p.set_defaults(func=cmd_analyze)

    p = sub.add_parser("train", help="fit the walk-forward model")
    p.add_argument("--horizon", type=int, default=None)
    p.add_argument("--min-labels", type=int, default=None)
    p.set_defaults(func=cmd_train)

    p = sub.add_parser("rank", help="rank open recommendations")
    p.add_argument("--horizon", type=int, default=None)
    p.add_argument("--limit", type=int, default=25)
    p.set_defaults(func=cmd_rank)

    p = sub.add_parser("serve", help="run the local web UI")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    p.set_defaults(func=cmd_serve)

    sub.add_parser("demo", help="load synthetic demo data").set_defaults(func=cmd_demo)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    settings = load_settings()
    if args.db:
        settings.db_path = Path(args.db).expanduser()
    if getattr(args, "horizon", None):
        settings.default_horizon = args.horizon
    if getattr(args, "no_network", False):
        settings.price_source = "csv"
    if getattr(args, "offline", False) and args.command in {"prices", "build"}:
        settings.price_source = "csv"
    try:
        return int(args.func(args, settings) or 0)
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
