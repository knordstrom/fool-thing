"""Local web UI: server-rendered screens over the pipeline.

Five destinations, each answering one question:

    /today       what needs a decision, and is the data fresh enough to trust?
    /outcomes    does anything actually separate from the base rate?
    /model       is the model any good out of sample?
    /pipeline    run the steps, see what failed
    /recommendations/{id}  one call in depth

Charts are generated as inline SVG (no CDN, no build step) and inherit the theme
through CSS variables. Every chart is paired with its numbers in a table.
"""

from __future__ import annotations

import json
import os
import re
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
from ..comparables import nearest_calls
from ..config import Settings
from ..config import settings as default_settings
from ..dataset import load_panel, unpriceable
from ..db import session
from ..ingest.csv_import import import_csv_text
from ..ingest.mbox_import import ingest_mbox
from ..market.store import get_bars
from ..model import MODEL_VERSION, latest_models, load_model, predict
from ..pipeline import STEP_IDS, PipelineBusy, start_step
from ..pipeline import status as pipeline_status
from ..ranking import FEATURE_LABELS, rank
from ..shadowbook import scorecard
from ..vault import (
    ImapCredentials,
    VaultError,
    delete_imap,
    describe,
    get_imap,
    put_imap,
    resolve_imap,
)
from . import charts

WEB_DIR = Path(__file__).resolve().parent
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
SYMBOL_RE = re.compile(r"^[A-Z](?:[A-Z0-9.\-]{0,8}[A-Z0-9])?$")
_CONTEXT_PATTERNS = (
    r"\${symbol}\b",
    r"\b(?:NASDAQ|NYSE|AMEX|NYSEARCA)\s*:\s*{symbol}\b",
    r"\b(?i:ticker)(?:\s+symbol)?\s*[:=]?\s*{symbol}\b",
    # No parenthetical form: "(A)" is far more often a list label ("Option (A)")
    # than a ticker, and the page must not surface unrelated mail.
)
TEMPLATES = Jinja2Templates(directory=str(WEB_DIR / "templates"))
TEMPLATES.env.globals.update(app_name=APP_NAME, version=__version__)


# ---------------------------------------------------------------- filters


def _fmt_pct(value, digits: int = 1) -> str:
    if value is None:
        return "—"
    return f"{float(value) * 100:.{digits}f}%"


def _short_time(value: str | None) -> str:
    """'2026-12-13T01:58:20+00:00' -> 'Dec 13 01:58' for tables and rails."""
    if not value:
        return "never"
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return str(value)[:16]
    return parsed.strftime("%b %d %H:%M")


def _safe_url(value: str | None) -> str:
    try:
        parsed = urlparse(value or "")
    except ValueError:
        return "#"
    return value if parsed.scheme in {"http", "https"} and parsed.netloc else "#"


TEMPLATES.env.filters["pct"] = _fmt_pct
TEMPLATES.env.filters["money"] = lambda value: "—" if value is None else f"${float(value):,.2f}"
TEMPLATES.env.filters["safe_url"] = _safe_url
TEMPLATES.env.filters["shorttime"] = _short_time


def _require_same_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    if not origin:
        return
    if urlparse(origin).netloc != request.headers.get("host", ""):
        raise HTTPException(status_code=403, detail="cross-origin POST refused")


# ---------------------------------------------------------------- queries

_SUMMARY_CACHE: dict = {}


def _stamp(settings: Settings) -> tuple[str, int, int]:
    path = Path(settings.db_path)
    stamps = []
    for candidate in (path, path.with_name(path.name + "-wal")):
        try:
            stamps.append(candidate.stat().st_mtime_ns)
        except OSError:
            stamps.append(0)
    return (str(path), stamps[0], stamps[1])


def summarize_cached(conn: sqlite3.Connection, settings: Settings, horizon: int) -> dict:
    key = (*_stamp(settings), horizon)
    cached = _SUMMARY_CACHE.get(key)
    if cached is not None:
        return cached
    result = summarize(load_panel(conn, horizon), settings, horizon)
    if len(_SUMMARY_CACHE) > 12:
        _SUMMARY_CACHE.clear()
    _SUMMARY_CACHE[key] = result
    return result


def _imap_ready(conn: sqlite3.Connection, settings: Settings) -> bool:
    """Configured, and the vault decrypts; a broken key must not break the page."""
    try:
        return resolve_imap(conn, settings) is not None
    except VaultError:
        return False


def _usable_prediction_count(conn: sqlite3.Connection, settings: Settings, *, resolved: bool) -> int:
    """Count predictions made by model artifacts this installation would serve."""
    run_ids = []
    for row in conn.execute("SELECT id, artifact FROM runs WHERE kind = 'model'").fetchall():
        try:
            artifact = json.loads(row["artifact"] or "{}")
        except json.JSONDecodeError:
            continue
        if artifact.get("version") != MODEL_VERSION:
            continue
        synthetic_rows = artifact.get("synthetic_rows")
        if synthetic_rows is None or (synthetic_rows and not settings.allow_synthetic_training):
            continue
        run_ids.append(int(row["id"]))
    if not run_ids:
        return 0
    placeholders = ",".join("?" for _ in run_ids)
    clause = " AND resolved_at IS NOT NULL" if resolved else ""
    return int(
        conn.execute(
            f"SELECT COUNT(*) FROM predictions WHERE model_run_id IN ({placeholders}){clause}",
            tuple(run_ids),
        ).fetchone()[0]
    )


def _summary(conn: sqlite3.Connection, settings: Settings) -> dict:
    def scalar(sql: str, args: tuple = ()) -> int:
        row = conn.execute(sql, args).fetchone()
        return int(row[0] or 0) if row else 0

    horizon = settings.default_horizon
    return {
        "emails": scalar("SELECT COUNT(*) FROM emails"),
        "no_call": scalar("SELECT COUNT(*) FROM emails WHERE parsed <> 1"),
        "recommendations": scalar("SELECT COUNT(*) FROM recommendations"),
        "open": scalar("SELECT COUNT(*) FROM recommendations WHERE status = 'open'"),
        "unpriceable": scalar("SELECT COUNT(*) FROM recommendations WHERE status = 'unpriceable'"),
        "labelled": scalar("SELECT COUNT(*) FROM labels WHERE horizon_days = ?", (horizon,)),
        "horizon": horizon,
        "predictions": _usable_prediction_count(conn, settings, resolved=False),
        "resolved_predictions": _usable_prediction_count(conn, settings, resolved=True),
        "decisions": scalar("SELECT COUNT(*) FROM decisions"),
        "low_confidence": scalar("SELECT COUNT(*) FROM recommendations WHERE confidence < 0.6"),
    }


def _data_flags(conn: sqlite3.Connection, settings: Settings) -> dict:
    synthetic = conn.execute("SELECT COUNT(DISTINCT ticker) FROM prices WHERE source = 'synthetic'").fetchone()[0]
    synthetic_used = conn.execute(
        "SELECT COUNT(DISTINCT p.ticker) FROM prices p"
        " JOIN recommendations r ON r.ticker = p.ticker"
        " JOIN labels l ON l.rec_id = r.id"
        " WHERE p.source = 'synthetic'"
    ).fetchone()[0]
    benchmark = conn.execute(
        "SELECT source FROM prices WHERE ticker = ? GROUP BY source ORDER BY COUNT(*) DESC LIMIT 1",
        (settings.benchmark.upper(),),
    ).fetchone()
    unpriceable_count = conn.execute(
        "SELECT COUNT(*) FROM recommendations WHERE status = 'unpriceable'"
    ).fetchone()[0]
    return {
        "synthetic_tickers": int(synthetic or 0),
        "synthetic_used": int(synthetic_used or 0),
        "unpriceable": int(unpriceable_count or 0),
        "benchmark_source": benchmark[0] if benchmark else None,
    }


def _funnel(conn: sqlite3.Connection, settings: Settings) -> list[tuple[str, int]]:
    emails = conn.execute("SELECT COUNT(*) FROM emails").fetchone()[0]
    recs = conn.execute("SELECT COUNT(*) FROM recommendations").fetchone()[0]
    priced = conn.execute("SELECT COUNT(*) FROM features").fetchone()[0]
    labelled = conn.execute(
        "SELECT COUNT(*) FROM labels WHERE horizon_days = ?", (settings.default_horizon,)
    ).fetchone()[0]
    return [("emails", emails), ("calls", recs), ("priced", priced), ("labelled", labelled), ("trainable", labelled)]


def _recent(conn: sqlite3.Connection, horizon: int, limit: int = 20) -> list[dict]:
    rows = conn.execute(
        "SELECT r.*, l.alpha, l.beat FROM recommendations r"
        " LEFT JOIN labels l ON l.rec_id = r.id AND l.horizon_days = ?"
        " ORDER BY r.rec_date DESC LIMIT ?",
        (horizon, limit),
    ).fetchall()
    return [dict(row) for row in rows]


def _decision(conn: sqlite3.Connection, rec_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM decisions WHERE rec_id = ?", (rec_id,)).fetchone()
    return dict(row) if row else None


def _preflight(conn: sqlite3.Connection, settings: Settings) -> list[dict]:
    last_sync = conn.execute(
        "SELECT finished_at FROM pipeline_runs WHERE step = 'sync' AND status = 'ok' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    emails_after = 0
    if last_sync and last_sync["finished_at"]:
        emails_after = conn.execute(
            "SELECT COUNT(*) FROM emails WHERE created_at > ?", (last_sync["finished_at"],)
        ).fetchone()[0]
    model_row = conn.execute(
        "SELECT finished_at FROM pipeline_runs WHERE step = 'train' AND status = 'ok' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return [
        {
            "label": "new emails",
            "value": emails_after,
            "detail": "since the last successful sync" if last_sync else "no sync has run yet",
            "tone": "warn" if not last_sync and not _imap_ready(conn, settings) else "ok",
        },
        {
            "label": "unpriceable calls",
            "value": conn.execute("SELECT COUNT(*) FROM recommendations WHERE status = 'unpriceable'").fetchone()[0],
            "detail": "no usable price history",
            "tone": "warn",
        },
        {
            "label": "emails with no call",
            "value": conn.execute("SELECT COUNT(*) FROM emails WHERE parsed <> 1").fetchone()[0],
            "detail": "newsletters are expected here",
            "tone": "ok",
        },
        {
            "label": "model age",
            "value": model_row["finished_at"] if model_row else None,
            "detail": "last successful training run",
            "tone": "warn" if not model_row else "ok",
        },
    ]


def _mention_pattern(symbol: str) -> re.Pattern[str]:
    """Case-sensitive ticker matching; short symbols need ticker context.

    "A" and "IT" are ordinary words too, so a one- or two-letter ticker only
    counts when the text marks it as a ticker ($A, (A), NYSE: A, "ticker A").
    Longer symbols match as a case-sensitive standalone token.
    """
    escaped = re.escape(symbol)
    if len(symbol) <= 2:
        return re.compile("|".join(pattern.replace("{symbol}", escaped) for pattern in _CONTEXT_PATTERNS))
    return re.compile(rf"\b{escaped}\b")


def _ticker_mentions(conn: sqlite3.Connection, symbol: str) -> list[dict]:
    """Emails that mention the symbol as a token, not as a substring.

    The LIKE prefilter only narrows candidates: short symbols occur inside
    ordinary words, and case-insensitive matching would turn "A" into the
    article. Linked emails are excluded in SQL before the cap, so a linked
    email can never be reclassified as a mention.
    """
    pattern = f"%{symbol}%"
    candidates = conn.execute(
        "SELECT * FROM emails e WHERE (e.subject LIKE ? OR e.body LIKE ?)"
        " AND e.id NOT IN (SELECT r.email_id FROM recommendations r"
        "                   WHERE r.ticker = ? AND r.email_id IS NOT NULL)"
        " ORDER BY e.received_at DESC LIMIT 500",
        (pattern, pattern, symbol),
    ).fetchall()
    boundary = _mention_pattern(symbol)
    matches = []
    for row in candidates:
        haystack = f"{row['subject'] or ''}\n{row['body'] or ''}"
        if boundary.search(haystack):
            matches.append(dict(row))
        if len(matches) >= 50:
            break
    return matches


# ---------------------------------------------------------------- app


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or default_settings()
    app = FastAPI(title=APP_NAME, version=__version__)
    app.mount("/static", StaticFiles(directory=str(WEB_DIR / "static")), name="static")

    def render(request: Request, name: str, **context) -> HTMLResponse:
        return TEMPLATES.TemplateResponse(
            request=request,
            name=name,
            context={
                "request": request,
                "settings": settings,
                "message": request.query_params.get("msg"),
                "theme": request.cookies.get("theme", "auto"),
                **context,
            },
        )

    # ---------- today ----------
    @app.get("/", include_in_schema=False)
    def root() -> RedirectResponse:
        return RedirectResponse(url="/today", status_code=307)

    @app.get("/today", response_class=HTMLResponse)
    def today(request: Request) -> HTMLResponse:
        with session(settings.db_path) as conn:
            summary = _summary(conn, settings)
            ranking = rank(conn, settings, limit=50)
            pipeline = pipeline_status(conn)
            flags = _data_flags(conn, settings)
            funnel = _funnel(conn, settings)
            verdict = summarize_cached(conn, settings, settings.default_horizon)["verdict"]
            recent_runs = [dict(row) for row in conn.execute(
                "SELECT * FROM pipeline_runs ORDER BY id DESC LIMIT 5"
            ).fetchall()]
        return render(
            request,
            "today.html",
            summary=summary,
            ranking=ranking,
            pipeline=pipeline,
            flags=flags,
            funnel=funnel,
            funnel_svg=charts.funnel(funnel),
            verdict=verdict,
            recent_runs=recent_runs,
        )

    # ---------- outcomes ----------
    @app.get("/outcomes", response_class=HTMLResponse)
    def outcomes(
        request: Request,
        horizon: int | None = None,
        action: str = "",
        service: str = "",
        min_n: int = 0,
        group: str = "momentum",
    ) -> HTMLResponse:
        horizon = horizon or settings.default_horizon
        with session(settings.db_path) as conn:
            panel = load_panel(conn, horizon)
            flags = _data_flags(conn, settings)
            shadow = scorecard(conn, horizon, allow_synthetic=settings.allow_synthetic_training)
            models = latest_models(conn, allow_synthetic=settings.allow_synthetic_training)
        if action:
            panel = [row for row in panel if row.get("action") == action]
        if service:
            panel = [row for row in panel if row.get("service") == service]
        result = summarize(panel, settings, horizon)
        groups = result["groups"]
        tested = {
            name: group["p_adjusted"]
            for name, group in groups.items()
            if group.get("p_adjusted") is not None
        }
        looks = {"tested": len(tested), "min_adjusted": min(tested.values()) if tested else None}
        selected = groups.get(group) or groups.get("momentum")
        dot_rows = []
        if selected:
            for bucket in selected["buckets"]:
                if bucket["n"] < max(min_n, result["thresholds"]["display"]):
                    continue
                dot_rows.append(
                    {
                        "label": bucket["label"],
                        "n": bucket["n"],
                        "tickers": bucket["tickers"],
                        "hit_rate": bucket["hit_rate"],
                        "ci_low": bucket["ci_low"],
                        "ci_high": bucket["ci_high"],
                        "promotable": bucket["tickers"] >= 4,
                    }
                )
        base_rate = result["overall"]["hit_rate"] or 0.0
        base_rate_50 = 0.5
        return render(
            request,
            "outcomes.html",
            result=result,
            horizon=horizon,
            horizons=settings.horizons,
            groups=[name for name, item in result["groups"].items() if item["buckets"] and name != "year"],
            selected_group=group if group in result["groups"] else "momentum",
            filters={"action": action, "service": service, "min_n": min_n, "group": group},
            flags=flags,
            shadow=shadow,
            models=models,
            looks=looks,
            dot_svg=charts.interval_dots(dot_rows, base_rate),
            calibration_svg=charts.calibration(shadow.get("bands") or []),
            base_line=base_rate,
            base_50=base_rate_50,
        )

    # ---------- model ----------
    @app.get("/model", response_class=HTMLResponse)
    def model_page(request: Request, horizon: int | None = None) -> HTMLResponse:
        horizon = horizon or settings.default_horizon
        with session(settings.db_path) as conn:
            models = latest_models(conn, allow_synthetic=settings.allow_synthetic_training)
            shadow = scorecard(conn, horizon, allow_synthetic=settings.allow_synthetic_training)
            artifact = load_model(conn, horizon, allow_synthetic=settings.allow_synthetic_training)
            flags = _data_flags(conn, settings)
        folds = []
        coefficients = []
        if artifact:
            folds = (artifact.get("metrics") or {}).get("fold_details") or []
            coefficients = sorted(
                (
                    {"feature": name, "label": FEATURE_LABELS.get(name, name), "value": value}
                    for name, value in artifact["coefficients"].items()
                    if value
                ),
                key=lambda item: -abs(item["value"]),
            )[:12]
        return render(
            request,
            "model.html",
            horizon=horizon,
            horizons=settings.horizons,
            models=models,
            artifact=artifact,
            shadow=shadow,
            folds=folds,
            coefficients=coefficients,
            fold_svg=charts.fold_timeline(folds),
            coefficient_svg=charts.waterfall(
                [{"label": row["label"], "contribution": row["value"]} for row in coefficients],
                width=470,
                height=260,
            ),
            calibration_svg=charts.calibration(shadow.get("bands") or []),
            flags=flags,
        )

    # ---------- pipeline ----------
    @app.get("/pipeline", response_class=HTMLResponse)
    def pipeline_page(request: Request) -> HTMLResponse:
        with session(settings.db_path) as conn:
            pipeline = pipeline_status(conn)
            flags = _data_flags(conn, settings)
            summary = _summary(conn, settings)
            preflight = _preflight(conn, settings)
            unpriceable_rows = unpriceable(conn)
            no_call = [dict(row) for row in conn.execute(
                "SELECT id, received_at, subject, sender FROM emails WHERE parsed <> 1"
                " ORDER BY received_at DESC LIMIT 15"
            ).fetchall()]
            schedule_line = (
                f'0 7 * * * cd {Path.cwd()} && ./scripts/weekly.sh'
            )
            imap_ready = _imap_ready(conn, settings)
        return render(
            request,
            "pipeline.html",
            imap_configured=imap_ready,
            pipeline=pipeline,
            flags=flags,
            summary=summary,
            preflight=preflight,
            unpriceable_rows=unpriceable_rows,
            no_call=no_call,
            schedule_line=schedule_line,
            steps=pipeline["steps"],
        )

    @app.post("/pipeline/run/{step}")
    async def pipeline_run(step: str, request: Request) -> RedirectResponse:
        _require_same_origin(request)
        if step not in [*STEP_IDS, "all"]:
            raise HTTPException(status_code=404, detail="unknown step")

        since: date | None = None
        if step == "sync":
            form = await request.form()
            raw = str(form.get("since") or "").strip()
            if raw:
                try:
                    since = date.fromisoformat(raw)
                except ValueError:
                    return RedirectResponse(
                        url=f"/pipeline?msg={quote('invalid since date; use YYYY-MM-DD')}", status_code=303
                    )
                if since > date.today():
                    return RedirectResponse(
                        url=f"/pipeline?msg={quote('since must be a past date')}", status_code=303
                    )
        try:
            start_step(step, settings, since=since)
            message = f"{step} started" + (f" since {since.isoformat()}" if since else "")
        except PipelineBusy as exc:
            message = str(exc)
        return RedirectResponse(url=f"/pipeline?msg={quote(message)}", status_code=303)

    @app.get("/api/pipeline/status")
    def api_pipeline_status() -> JSONResponse:
        with session(settings.db_path) as conn:
            return JSONResponse(pipeline_status(conn))

    # ---------- vault ----------
    @app.get("/vault", response_class=HTMLResponse)
    def vault_page(request: Request, msg: str | None = None) -> HTMLResponse:
        with session(settings.db_path) as conn:
            try:
                info = describe(conn, settings)
                ready = resolve_imap(conn, settings) is not None
            except VaultError as exc:
                info, ready, msg = None, False, str(exc)
            key_env = "environment" if os.environ.get("FOOL_LAB_VAULT_KEY") else None
        return render(
            request,
            "vault.html",
            info=info,
            ready=ready,
            msg=msg,
            key_env=key_env,
            key_path=str(settings.data_dir / "vault.key"),
        )

    @app.post("/vault/imap")
    async def vault_save(request: Request) -> RedirectResponse:
        _require_same_origin(request)
        form = await request.form()
        host = str(form.get("host") or "").strip()
        user = str(form.get("user") or "").strip()
        password = str(form.get("password") or "")
        folder = str(form.get("folder") or "INBOX").strip() or "INBOX"
        search = str(form.get("search") or 'FROM "fool.com"').strip() or 'FROM "fool.com"'
        ssl_on = bool(form.get("ssl"))
        try:
            port = int(str(form.get("port") or "993"))
        except ValueError:
            return RedirectResponse(url=f"/vault?msg={quote('port must be a number')}", status_code=303)

        with session(settings.db_path) as conn:
            existing = get_imap(conn, settings)
            if not password and existing is not None:
                password = existing.password
            try:
                if not password:
                    raise VaultError("password is required")
                if not 1 <= port <= 65535:
                    raise VaultError("port must be between 1 and 65535")
                if not host:
                    raise VaultError("host is required")
                if not user:
                    raise VaultError("user is required")
                put_imap(
                    conn,
                    settings,
                    ImapCredentials(
                        host=host, port=port, user=user, password=password,
                        folder=folder, search=search, ssl=ssl_on,
                    ),
                )
            except VaultError as exc:
                return RedirectResponse(url=f"/vault?msg={quote(str(exc))}", status_code=303)
        return RedirectResponse(url=f"/vault?msg={quote('IMAP credentials saved')}", status_code=303)

    @app.post("/vault/imap/delete")
    def vault_delete(request: Request) -> RedirectResponse:
        _require_same_origin(request)
        with session(settings.db_path) as conn:
            removed = delete_imap(conn)
        message = "vault credentials removed" if removed else "nothing stored in the vault"
        return RedirectResponse(url=f"/vault?msg={quote(message)}", status_code=303)

    # ---------- recommendations ----------
    @app.get("/recommendations", response_class=HTMLResponse)
    def recommendations(request: Request, service: str = "", action: str = "", q: str = "") -> HTMLResponse:
        sql = (
            "SELECT r.*, f.entry_date, f.feature_json, l.alpha, l.beat,"
            " e.subject AS email_subject, e.received_at AS email_received"
            " FROM recommendations r"
            " LEFT JOIN features f ON f.rec_id = r.id"
            " LEFT JOIN labels l ON l.rec_id = r.id AND l.horizon_days = ?"
            " LEFT JOIN emails e ON e.id = r.email_id"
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
            decisions = {row["rec_id"]: dict(row) for row in conn.execute("SELECT * FROM decisions").fetchall()}
        for row in rows:
            row["decision"] = decisions.get(row["id"])
        return render(
            request,
            "recommendations.html",
            rows=rows,
            services=sorted(services),
            actions=sorted(actions),
            filters={"service": service, "action": action, "q": q},
        )

    @app.get("/tickers/{ticker}", response_class=HTMLResponse)
    def ticker_page(request: Request, ticker: str) -> HTMLResponse:
        symbol = ticker.upper()
        if not SYMBOL_RE.match(symbol):
            return render(request, "missing.html", what=f"history for {ticker}")

        with session(settings.db_path) as conn:
            # Left joins throughout: a call without features or a label must
            # still appear, exactly as it does on the calls page.
            calls = [
                dict(row)
                for row in conn.execute(
                    "SELECT r.*, r.id AS rec_id, f.entry_date, l.alpha, l.beat,"
                    " e.subject AS email_subject, e.received_at AS email_received"
                    " FROM recommendations r"
                    " LEFT JOIN features f ON f.rec_id = r.id"
                    " LEFT JOIN labels l ON l.rec_id = r.id AND l.horizon_days = ?"
                    " LEFT JOIN emails e ON e.id = r.email_id"
                    " WHERE r.ticker = ? ORDER BY r.rec_date DESC",
                    (settings.default_horizon, symbol),
                ).fetchall()
            ]
            linked = [
                dict(row)
                for row in conn.execute(
                    "SELECT DISTINCT e.* FROM emails e JOIN recommendations r ON r.email_id = e.id"
                    " WHERE r.ticker = ? ORDER BY e.received_at DESC LIMIT 100",
                    (symbol,),
                ).fetchall()
            ]
            mentions = _ticker_mentions(conn, symbol)
            decisions = {row["rec_id"]: dict(row) for row in conn.execute("SELECT * FROM decisions").fetchall()}
            if not calls and not linked and not mentions:
                return render(request, "missing.html", what=f"history for {symbol}")

        company = next((row.get("company") for row in calls if row.get("company")), None)
        labelled = [row for row in calls if row.get("alpha") is not None]
        return render(
            request,
            "ticker.html",
            ticker=symbol,
            company=company,
            calls=calls,
            decisions=decisions,
            linked=linked,
            mentions=mentions,
            labelled=labelled,
            horizon=settings.default_horizon,
        )

    @app.get("/recommendations/{rec_id}", response_class=HTMLResponse)
    def recommendation(request: Request, rec_id: int) -> HTMLResponse:
        with session(settings.db_path) as conn:
            row = conn.execute(
                "SELECT r.*, e.subject, e.sender, e.body, f.feature_json, f.entry_date"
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
            flags = _data_flags(conn, settings)
            decisions_row = _decision(conn, rec_id)
            comparables = nearest_calls(conn, rec_id, horizon=settings.default_horizon, k=5, same_service=True)
            artifact = load_model(conn, settings.default_horizon, allow_synthetic=settings.allow_synthetic_training)
            contributions = []
            probability = None
            if artifact and item["features"]:
                probability, raw = predict(artifact, item["features"])
                contributions = [
                    {
                        "label": FEATURE_LABELS.get(entry["feature"], entry["feature"]),
                        "contribution": entry["contribution"],
                    }
                    for entry in raw
                ]
            entry_date = item.get("entry_date") or item.get("rec_date")
            start = datetime.fromisoformat(entry_date[:10]).date() - timedelta(days=120)
            end = datetime.fromisoformat(entry_date[:10]).date() + timedelta(days=420)
            bars = get_bars(conn, item["ticker"], start, end)
            benchmark = get_bars(conn, settings.benchmark, start, end)
            evidence = json.loads(item.get("evidence") or "[]")
        return render(
            request,
            "recommendation.html",
            item=item,
            labels=labels,
            news=news,
            evidence=evidence,
            flags=flags,
            decision=decisions_row,
            comparables=comparables,
            contributions=contributions,
            probability=probability,
            waterfall_svg=charts.waterfall(contributions),
            timeline_svg=charts.price_timeline(bars, entry_date, benchmark=benchmark),
        )

    @app.post("/decisions/{rec_id}")
    def record_decision(
        rec_id: int,
        request: Request,
        action: str = Form("act"),
        size_pct: str = Form(""),
        fill_price: str = Form(""),
        fill_shares: str = Form(""),
        fill_date: str = Form(""),
        note: str = Form(""),
    ) -> RedirectResponse:
        _require_same_origin(request)
        if action not in {"act", "pass"}:
            raise HTTPException(status_code=400, detail="action must be act or pass")

        def number(value: str) -> float | None:
            try:
                return float(value) if value.strip() else None
            except ValueError:
                return None

        with session(settings.db_path) as conn:
            if conn.execute("SELECT 1 FROM recommendations WHERE id = ?", (rec_id,)).fetchone() is None:
                raise HTTPException(status_code=404, detail="no such recommendation")
            conn.execute(
                "INSERT INTO decisions(rec_id, action, theoretical_size_pct, fill_price, fill_shares, fill_date, note, decided_at)"
                " VALUES(?,?,?,?,?,?,?,?)"
                " ON CONFLICT(rec_id) DO UPDATE SET action=excluded.action,"
                " theoretical_size_pct=excluded.theoretical_size_pct, fill_price=excluded.fill_price,"
                " fill_shares=excluded.fill_shares, fill_date=excluded.fill_date, note=excluded.note,"
                " decided_at=excluded.decided_at",
                (
                    rec_id,
                    action,
                    number(size_pct),
                    number(fill_price),
                    number(fill_shares),
                    fill_date.strip() or None,
                    note.strip() or None,
                    datetime.now().astimezone().isoformat(timespec="seconds"),
                ),
            )
            conn.commit()
        target = request.headers.get("referer") or "/today"
        return RedirectResponse(url=target, status_code=303)

    # ---------- import (kept inside pipeline) ----------
    @app.post("/import/upload")
    async def import_upload(request: Request, file: UploadFile) -> RedirectResponse:
        _require_same_origin(request)
        raw = await file.read(MAX_UPLOAD_BYTES + 1)
        if len(raw) > MAX_UPLOAD_BYTES:
            return RedirectResponse(url="/pipeline?msg=Upload+refused", status_code=303)
        name = (file.filename or "upload").lower()
        try:
            with session(settings.db_path) as conn:
                if name.endswith(".csv"):
                    stats = import_csv_text(conn, raw.decode("utf-8", errors="replace"))
                else:
                    temp = settings.data_dir / "uploads"
                    temp.mkdir(parents=True, exist_ok=True)
                    path = temp / (Path(file.filename or "upload.mbox").name or "upload.mbox")
                    path.write_bytes(raw)
                    stats = ingest_mbox(conn, path, settings)
            message = f"Imported {file.filename}: {json.dumps(stats, default=str)}"
        except Exception as exc:
            message = f"Import failed: {exc}"
        return RedirectResponse(url=f"/pipeline?msg={quote(message)}", status_code=303)

    @app.post("/import/csv")
    def import_csv(request: Request, csv_text: str = Form("")) -> RedirectResponse:
        _require_same_origin(request)
        try:
            with session(settings.db_path) as conn:
                stats = import_csv_text(conn, csv_text)
            message = f"CSV rows: {json.dumps(stats)}"
        except Exception as exc:
            message = f"CSV import failed: {exc}"
        return RedirectResponse(url=f"/pipeline?msg={quote(message)}", status_code=303)

    # ---------- legacy redirects ----------
    @app.get("/analysis", include_in_schema=False)
    def legacy_analysis() -> RedirectResponse:
        return RedirectResponse(url="/outcomes", status_code=307)

    @app.get("/ranking", include_in_schema=False)
    def legacy_ranking() -> RedirectResponse:
        return RedirectResponse(url="/outcomes", status_code=307)

    @app.get("/import", include_in_schema=False)
    def legacy_import() -> RedirectResponse:
        return RedirectResponse(url="/pipeline", status_code=307)

    @app.post("/actions/{name}", include_in_schema=False)
    def legacy_action(name: str, request: Request) -> RedirectResponse:
        _require_same_origin(request)
        return RedirectResponse(url="/pipeline", status_code=303)

    # ---------- json ----------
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

    @app.get("/api/shadowbook")
    def api_shadowbook(horizon: int | None = None) -> JSONResponse:
        with session(settings.db_path) as conn:
            result = scorecard(conn, horizon or settings.default_horizon, allow_synthetic=settings.allow_synthetic_training)
        result.pop("recent", None)
        return JSONResponse(result)

    return app
