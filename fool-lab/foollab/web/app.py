"""Local web UI: a thin server-rendered layer over the pipeline.

No build step, no CDN, no client-side state. Every page is a GET that reads the
database, and every action is a POST that runs one pipeline step and redirects
with a message — which makes the app usable from a phone on the same machine and
trivial to debug.
"""

from __future__ import annotations

import html
import json
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import quote, urlparse

from fastapi import FastAPI, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .. import APP_NAME, __version__
from ..analysis import summarize
from ..config import Settings
from ..config import settings as default_settings
from ..dataset import build_dataset, load_panel
from ..db import session
from ..ingest import reprocess
from ..ingest.csv_import import import_csv_text
from ..ingest.imap_sync import sync_imap
from ..ingest.mbox_import import ingest_mbox
from ..market.store import ensure_many, get_bars
from ..model import latest_models, train
from ..news import fetch_many
from ..ranking import rank

WEB_DIR = Path(__file__).resolve().parent
TEMPLATES = Jinja2Templates(directory=str(WEB_DIR / "templates"))
TEMPLATES.env.globals.update(app_name=APP_NAME, version=__version__)


def _fmt_pct(value: float | None, digits: int = 1) -> str:
    if value is None:
        return "—"
    return f"{value * 100:.{digits}f}%"


_SUMMARY_CACHE: dict = {}


def summarize_cached(conn: sqlite3.Connection, settings: Settings, horizon: int) -> dict:
    """Summarize with a cache keyed by the database's on-disk stamps.

    A permutation test is cheap but not free, and the dashboard and analysis page
    both render it; caching keeps the UI instant without ever serving a result
    computed before the last write.
    """
    path = Path(settings.db_path)
    stamps = []
    for candidate in (path, path.with_name(path.name + "-wal")):
        try:
            stamps.append(candidate.stat().st_mtime_ns)
        except OSError:
            stamps.append(0)
    key = (str(path), tuple(stamps), horizon)
    cached = _SUMMARY_CACHE.get(key)
    if cached is not None:
        return cached
    result = summarize(load_panel(conn, horizon), settings, horizon)
    if len(_SUMMARY_CACHE) > 8:
        _SUMMARY_CACHE.clear()
    _SUMMARY_CACHE[key] = result
    return result


TEMPLATES.env.filters["pct"] = _fmt_pct
TEMPLATES.env.filters["money"] = lambda value: "—" if value is None else f"${value:,.2f}"


def _safe_url(value: str | None) -> str:
    """Only http(s) links reach an anchor href; anything else becomes '#'."""
    try:
        parsed = urlparse(value or "")
    except ValueError:
        return "#"
    return value if parsed.scheme in {"http", "https"} and parsed.netloc else "#"


TEMPLATES.env.filters["safe_url"] = _safe_url


def _require_same_origin(request: Request) -> None:
    """Cheap CSRF guard: a cross-site form POST carries a foreign Origin.

    Local-only apps are still reachable from any page the browser visits, so a
    POST without a matching Origin/Host pair is refused rather than trusted.
    """
    origin = request.headers.get("origin")
    if not origin:
        return
    host = request.headers.get("host", "")
    if urlparse(origin).netloc != host:
        raise HTTPException(status_code=403, detail="cross-origin POST refused")


def _summary(conn: sqlite3.Connection, settings: Settings) -> dict:
    def scalar(sql: str, args: tuple = ()) -> int:
        row = conn.execute(sql, args).fetchone()
        return int(row[0] or 0) if row else 0

    horizon = settings.default_horizon
    labelled = scalar("SELECT COUNT(*) FROM labels WHERE horizon_days = ?", (horizon,))
    open_recs = scalar("SELECT COUNT(*) FROM recommendations WHERE status = 'open'")
    models = latest_models(conn)
    price_tickers = scalar("SELECT COUNT(DISTINCT ticker) FROM prices")
    synthetic = scalar("SELECT COUNT(DISTINCT ticker) FROM prices WHERE source = 'synthetic'")
    return {
        "emails": scalar("SELECT COUNT(*) FROM emails"),
        "unparsed": scalar("SELECT COUNT(*) FROM emails WHERE parsed <> 1"),
        "recommendations": scalar("SELECT COUNT(*) FROM recommendations"),
        "open": open_recs,
        "unpriceable": scalar("SELECT COUNT(*) FROM recommendations WHERE status = 'unpriceable'"),
        "labelled": labelled,
        "horizon": horizon,
        "price_tickers": price_tickers,
        "synthetic_tickers": synthetic,
        "model_horizons": sorted(models.keys()),
        "low_confidence": scalar("SELECT COUNT(*) FROM recommendations WHERE confidence < 0.6"),
    }


def _recent(conn: sqlite3.Connection, horizon: int, limit: int = 20) -> list[dict]:
    rows = conn.execute(
        "SELECT r.*, l.alpha, l.beat FROM recommendations r"
        " LEFT JOIN labels l ON l.rec_id = r.id AND l.horizon_days = ?"
        " ORDER BY r.rec_date DESC LIMIT ?",
        (horizon, limit),
    ).fetchall()
    return [dict(row) for row in rows]


def _data_flags(conn: sqlite3.Connection, settings: Settings) -> dict:
    synthetic = conn.execute("SELECT COUNT(DISTINCT ticker) FROM prices WHERE source = 'synthetic'").fetchone()[0]
    # Synthetic prices that actually reached labels are different from synthetic
    # rows that were refused: the first makes the numbers a simulation.
    synthetic_used = conn.execute(
        "SELECT COUNT(DISTINCT p.ticker) FROM prices p"
        " JOIN recommendations r ON r.ticker = p.ticker"
        " JOIN labels l ON l.rec_id = r.id"
        " WHERE p.source = 'synthetic'"
    ).fetchone()[0]
    unpriceable = conn.execute("SELECT COUNT(*) FROM recommendations WHERE status = 'unpriceable'").fetchone()[0]
    benchmark_source = conn.execute(
        "SELECT source FROM prices WHERE ticker = ? GROUP BY source ORDER BY COUNT(*) DESC LIMIT 1",
        (settings.benchmark.upper(),),
    ).fetchone()
    return {
        "synthetic_tickers": int(synthetic or 0),
        "synthetic_used": int(synthetic_used or 0),
        "unpriceable": int(unpriceable or 0),
        "benchmark_source": benchmark_source[0] if benchmark_source else None,
    }


def _price_spark(conn: sqlite3.Connection, ticker: str, center: str, width: int = 520, height: int = 120) -> str:
    """Inline SVG price line around a recommendation date. No chart library."""
    center_date = datetime.fromisoformat(center[:10]).date()
    start = center_date - timedelta(days=200)
    end = center_date + timedelta(days=400)
    bars = get_bars(conn, ticker, start, end)
    if len(bars) < 2:
        return ""
    values = [bar["adj_close"] or bar["close"] for bar in bars]
    lo, hi = min(values), max(values)
    span = (hi - lo) or 1.0
    pad = 6
    points = []
    for index, value in enumerate(values):
        x = pad + (width - 2 * pad) * index / (len(values) - 1)
        y = height - pad - (height - 2 * pad) * (value - lo) / span
        points.append(f"{x:.1f},{y:.1f}")
    entry_index = next((i for i, bar in enumerate(bars) if bar["date"] >= center), None)
    marker = ""
    if entry_index is not None:
        x = pad + (width - 2 * pad) * entry_index / (len(values) - 1)
        marker = (
            f'<line x1="{x:.1f}" y1="0" x2="{x:.1f}" y2="{height}" stroke="#b45309" stroke-dasharray="3 3" stroke-width="1"/>'
            f'<text x="{min(x + 4, width - 70):.1f}" y="12" fill="#b45309" font-size="10">recommendation</text>'
        )
    return (
        f'<svg viewBox="0 0 {width} {height}" width="100%" height="{height}" role="img" aria-label="{html.escape(ticker)} price">'
        f'<polyline points="{" ".join(points)}" fill="none" stroke="#2563eb" stroke-width="1.6"/>'
        f"{marker}</svg>"
    )


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or default_settings()
    app = FastAPI(title=APP_NAME, version=__version__)
    app.mount("/static", StaticFiles(directory=str(WEB_DIR / "static")), name="static")

    def render(request: Request, name: str, **context) -> HTMLResponse:
        return TEMPLATES.TemplateResponse(
            request=request,
            name=name,
            context={"request": request, "settings": settings, "message": request.query_params.get("msg"), **context},
        )

    @app.get("/", response_class=HTMLResponse)
    def dashboard(request: Request) -> HTMLResponse:
        with session(settings.db_path) as conn:
            summary = _summary(conn, settings)
            verdict = summarize_cached(conn, settings, settings.default_horizon)["verdict"]
            ranking = rank(conn, settings, limit=6)
            recent = _recent(conn, settings.default_horizon, 10)
            unparsed = conn.execute(
                "SELECT id, received_at, subject FROM emails WHERE parsed <> 1 ORDER BY received_at DESC LIMIT 5"
            ).fetchall()
            flags = _data_flags(conn, settings)
        return render(
            request,
            "index.html",
            summary=summary,
            verdict=verdict,
            ranking=ranking,
            recent=recent,
            flags=flags,
            unparsed=[dict(row) for row in unparsed],
        )

    @app.get("/recommendations", response_class=HTMLResponse)
    def recommendations(request: Request, service: str = "", action: str = "", q: str = "") -> HTMLResponse:
        sql = (
            "SELECT r.*, f.entry_date, f.feature_json AS feature_json, l.alpha, l.beat"
            " FROM recommendations r"
            " LEFT JOIN features f ON f.rec_id = r.id"
            " LEFT JOIN labels l ON l.rec_id = r.id AND l.horizon_days = ?"
            " WHERE 1=1"
        )
        args: list = [settings.default_horizon]
        if service:
            sql += " AND r.service = ?"
            args.append(service)
        if action:
            sql += " AND r.action = ?"
            args.append(action)
        if q:
            sql += " AND (r.ticker LIKE ? OR r.company LIKE ?)"
            args.extend([f"%{q.upper()}%", f"%{q}%"])
        sql += " ORDER BY r.rec_date DESC LIMIT 500"
        with session(settings.db_path) as conn:
            rows = [dict(row) for row in conn.execute(sql, args).fetchall()]
            services = [row[0] for row in conn.execute("SELECT DISTINCT service FROM recommendations").fetchall() if row[0]]
            actions = [row[0] for row in conn.execute("SELECT DISTINCT action FROM recommendations").fetchall() if row[0]]
        for row in rows:
            row["features"] = json.loads(row.get("feature_json") or "{}")
        return render(
            request,
            "recommendations.html",
            rows=rows,
            services=sorted(services),
            actions=sorted(actions),
            filters={"service": service, "action": action, "q": q},
        )

    @app.get("/recommendations/{rec_id}", response_class=HTMLResponse)
    def recommendation(request: Request, rec_id: int) -> HTMLResponse:
        with session(settings.db_path) as conn:
            row = conn.execute(
                "SELECT r.*, e.subject, e.sender, e.body, e.received_at, f.feature_json AS feature_json, f.entry_date"
                " FROM recommendations r LEFT JOIN emails e ON e.id = r.email_id"
                " LEFT JOIN features f ON f.rec_id = r.id WHERE r.id = ?",
                (rec_id,),
            ).fetchone()
            if row is None:
                return render(request, "missing.html", what=f"recommendation {rec_id}")
            item = dict(row)
            item["features"] = json.loads(item.get("feature_json") or "{}")
            labels = [dict(label) for label in conn.execute(
                "SELECT * FROM labels WHERE rec_id = ? ORDER BY horizon_days", (rec_id,)
            ).fetchall()]
            news = [dict(article) for article in conn.execute(
                "SELECT * FROM news WHERE ticker = ? ORDER BY published_at DESC LIMIT 8", (item["ticker"],)
            ).fetchall()]
            spark = _price_spark(conn, item["ticker"], item["entry_date"] or item["rec_date"])
            try:
                evidence = json.loads(item.get("evidence") or "[]")
            except json.JSONDecodeError:
                evidence = []
        return render(
            request,
            "recommendation.html",
            item=item,
            labels=labels,
            news=news,
            spark=spark,
            evidence=evidence,
        )

    @app.get("/ranking", response_class=HTMLResponse)
    def ranking_page(request: Request, horizon: int | None = None) -> HTMLResponse:
        with session(settings.db_path) as conn:
            result = rank(conn, settings, horizon=horizon, limit=100)
            flags = _data_flags(conn, settings)
        return render(request, "ranking.html", result=result, flags=flags)

    @app.get("/analysis", response_class=HTMLResponse)
    def analysis_page(request: Request, horizon: int | None = None) -> HTMLResponse:
        horizon = horizon or settings.default_horizon
        with session(settings.db_path) as conn:
            result = summarize_cached(conn, settings, horizon)
            models = latest_models(conn)
            flags = _data_flags(conn, settings)
        return render(
            request,
            "analysis.html",
            result=result,
            models=models,
            horizons=settings.horizons,
            flags=flags,
        )

    @app.get("/import", response_class=HTMLResponse)
    def import_page(request: Request) -> HTMLResponse:
        with session(settings.db_path) as conn:
            summary = _summary(conn, settings)
            unparsed = [dict(row) for row in conn.execute(
                "SELECT id, received_at, subject, sender FROM emails WHERE parsed <> 1 ORDER BY received_at DESC LIMIT 10"
            ).fetchall()]
        return render(
            request,
            "import.html",
            summary=summary,
            unparsed=unparsed,
            imap_ready=settings.imap_configured,
            imap_host=settings.imap_host,
            imap_user=settings.imap_user,
            imap_folder=settings.imap_folder,
            imap_search=settings.imap_search,
        )

    @app.post("/import/upload")
    async def import_upload(request: Request, file: UploadFile) -> RedirectResponse:
        _require_same_origin(request)
        limit = 50 * 1024 * 1024
        # Read at most one byte past the limit; nothing larger reaches memory.
        raw = await file.read(limit + 1)
        if len(raw) > limit:
            return RedirectResponse(url="/import?msg=Upload+refused%3A+larger+than+50+MB", status_code=303)
        name = (file.filename or "upload").lower()
        try:
            with session(settings.db_path) as conn:
                if name.endswith(".csv"):
                    stats = import_csv_text(conn, raw.decode("utf-8", errors="replace"))
                else:
                    temp = settings.data_dir / "uploads"
                    temp.mkdir(parents=True, exist_ok=True)
                    # Path(...).name strips any directory component a client sent.
                    path = temp / (Path(file.filename or "upload.mbox").name or "upload.mbox")
                    path.write_bytes(raw)
                    stats = ingest_mbox(conn, path, settings)
            message = f"Imported {name}: {json.dumps(stats, default=str)}"
        except Exception as exc:
            message = f"Import failed: {exc}"
        return RedirectResponse(url=f"/import?msg={quote(message)}", status_code=303)

    @app.post("/import/csv")
    def import_csv(request: Request, csv_text: str = Form("")) -> RedirectResponse:
        _require_same_origin(request)
        try:
            with session(settings.db_path) as conn:
                stats = import_csv_text(conn, csv_text)
            message = f"CSV rows: {json.dumps(stats)}"
        except Exception as exc:
            message = f"CSV import failed: {exc}"
        return RedirectResponse(url=f"/import?msg={quote(message)}", status_code=303)

    @app.post("/actions/{name}")
    def run_action(name: str, request: Request) -> RedirectResponse:
        _require_same_origin(request)
        try:
            message = _run_action(name, settings)
        except Exception as exc:
            message = f"{name} failed: {exc}"
        return RedirectResponse(url=f"/?msg={quote(message)}", status_code=303)

    @app.get("/api/summary")
    def api_summary() -> JSONResponse:
        with session(settings.db_path) as conn:
            return JSONResponse(_summary(conn, settings))

    @app.get("/api/recommendations")
    def api_recommendations(limit: int = 100) -> JSONResponse:
        with session(settings.db_path) as conn:
            return JSONResponse(_recent(conn, settings.default_horizon, limit))

    @app.get("/api/ranking")
    def api_ranking(horizon: int | None = None) -> JSONResponse:
        with session(settings.db_path) as conn:
            return JSONResponse(rank(conn, settings, horizon=horizon, limit=100))

    @app.get("/api/analysis")
    def api_analysis(horizon: int | None = None) -> JSONResponse:
        horizon = horizon or settings.default_horizon
        with session(settings.db_path) as conn:
            return JSONResponse(summarize_cached(conn, settings, horizon))

    return app


def _run_action(name: str, settings: Settings) -> str:
    """Run one pipeline step; used by the dashboard's action buttons."""
    if name == "sync":
        with session(settings.db_path) as conn:
            stats = sync_imap(conn, settings)
        return f"IMAP sync: {json.dumps(stats)}"
    if name == "reparse":
        with session(settings.db_path) as conn:
            stats = reprocess(conn, only_unparsed=True)
        return f"Parser: {json.dumps(stats)}"
    if name == "prices":
        with session(settings.db_path) as conn:
            recs = conn.execute("SELECT ticker, MIN(rec_date) AS first, MAX(rec_date) AS last FROM recommendations GROUP BY ticker").fetchall()
            if not recs:
                return "No recommendations to fetch prices for yet."
            start = datetime.fromisoformat(min(row["first"] for row in recs)).date() - timedelta(days=420)
            end = min(
                datetime.fromisoformat(max(row["last"] for row in recs)).date()
                + timedelta(days=int(max(settings.horizons) * 1.5)),
                date.today(),
            )
            reports = ensure_many(conn, [row["ticker"] for row in recs] + [settings.benchmark], start, end, settings)
        failed = [item.ticker for item in reports if item.error]
        suffix = f" ({', '.join(failed)})" if failed else ""
        return f"Prices: {len(reports) - len(failed)} ok, {len(failed)} failed{suffix}"
    if name == "news":
        with session(settings.db_path) as conn:
            rows = conn.execute("SELECT DISTINCT ticker, company FROM recommendations WHERE status = 'open'").fetchall()
            stats = fetch_many(conn, [(row["ticker"], row["company"]) for row in rows])
        return f"News: {json.dumps(stats)}"
    if name == "build":
        with session(settings.db_path) as conn:
            report = build_dataset(conn, settings)
        return (
            f"Features: {report.with_features}/{report.recommendations}; "
            f"unpriceable: {len(report.unpriceable)}; refused synthetic: {len(report.synthetic)}"
        )
    if name == "train":
        results = []
        with session(settings.db_path) as conn:
            for horizon in settings.horizons:
                result = train(conn, settings, horizon)
                results.append(f"{horizon}d: {'ok' if result.ok else result.reason}")
        return "Models — " + "; ".join(results)
    raise ValueError(f"unknown action {name}")
