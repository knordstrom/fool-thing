"""Supporting modules: providers, storage, news, shadow book, config, charts, demo."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date, datetime, timedelta
from email.message import EmailMessage

import pytest

from foollab.config import Settings
from foollab.demo import load_demo
from foollab.ingest import body_from_message, reprocess, store_email
from foollab.market.providers import (
    CsvProvider,
    FredProvider,
    ProviderError,
    SyntheticProvider,
    _as_date,
    provider_chain,
)
from foollab.market.store import ensure_history, get_bars
from foollab.news import _parse_date, _parse_rss, fetch_news, score_text
from foollab.shadowbook import _bands, scorecard
from foollab.web import charts

# ---------------------------------------------------------------- providers


def test_synthetic_provider_is_deterministic_and_weekday_only():
    provider = SyntheticProvider()
    first = provider.fetch_daily("AAPL", date(2024, 1, 1), date(2024, 1, 31))
    second = provider.fetch_daily("AAPL", date(2024, 1, 1), date(2024, 1, 31))
    assert [bar.close for bar in first] == [bar.close for bar in second]
    assert all(datetime.fromisoformat(bar.date).weekday() < 5 for bar in first)


def test_auto_chain_never_contains_synthetic():
    names = [provider.name for provider in provider_chain(source="auto", csv_dir=__import__("pathlib").Path("."))]
    assert "synthetic" not in names
    assert names[:2] == ["yahoo", "fred"]
    assert [provider.name for provider in provider_chain(source="synthetic", csv_dir=__import__("pathlib").Path("."))] == ["synthetic"]


def test_csv_provider_reads_a_local_series(tmp_path):
    (tmp_path / "TEST.csv").write_text(
        "date,close,adj_close,volume\n2024-01-02,10,10,1000\n2024-01-03,11,11,1200\n", encoding="utf-8"
    )
    bars = CsvProvider(tmp_path).fetch_daily("TEST", date(2024, 1, 1), date(2024, 1, 5))
    assert [bar.close for bar in bars] == [10.0, 11.0]


def test_fred_provider_rejects_a_ticker_it_cannot_map():
    with pytest.raises(ProviderError):
        FredProvider().fetch_daily("AAPL", date(2024, 1, 1), date(2024, 1, 5))


def test_as_date_handles_datetime_and_string():
    assert _as_date(datetime(2024, 3, 4, 15, 30)).isoformat() == "2024-03-04"
    assert _as_date("2024-03-04").isoformat() == "2024-03-04"


def test_ensure_history_caches_and_refuses_synthetic_for_a_real_run(conn, settings):
    first = ensure_history(conn, "AAPL", date(2022, 1, 1), date(2022, 6, 1), settings)
    assert first.source == "synthetic"
    assert get_bars(conn, "AAPL")

    cached = ensure_history(conn, "AAPL", date(2022, 1, 1), date(2022, 6, 1), settings)
    assert cached.source == "cache"

    real = replace(settings, price_source="auto")
    refused = ensure_history(conn, "AAPL", date(2022, 1, 1), date(2022, 6, 1), real, allow_network=False)
    assert refused.source is None
    assert refused.error


# ---------------------------------------------------------------- news


def test_sentiment_is_signed_and_bounded():
    assert score_text("Shares surge on record profit and an upgrade") > 0
    assert score_text("Stock plunges after fraud probe and lawsuit") < 0
    assert score_text("The company scheduled a meeting") == 0.0
    assert -1.0 <= score_text("surge plunge crash record") <= 1.0


RSS = b"""<?xml version="1.0"?><rss><channel>
<item><title>Apple shares rise</title><link>https://example.com/a</link>
<pubDate>Mon, 08 Jan 2024 10:00:00 GMT</pubDate></item>
<item><title>Apple downgraded</title><link>https://example.com/b</link>
<pubDate>Tue, 09 Jan 2024 11:00:00 GMT</pubDate></item>
</channel></rss>"""


def test_rss_parsing_and_dates():
    items = _parse_rss(RSS)
    assert [item["title"] for item in items] == ["Apple shares rise", "Apple downgraded"]
    assert _parse_date("Mon, 08 Jan 2024 10:00:00 GMT") == "2024-01-08"
    assert _parse_date("not a date")


class _FakeResponse:
    def __init__(self, payload: bytes) -> None:
        self.payload = payload

    def read(self) -> bytes:
        return self.payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_fetch_news_stores_headlines(conn, monkeypatch):
    monkeypatch.setattr("foollab.news.urllib.request.urlopen", lambda *a, **k: _FakeResponse(RSS))
    result = fetch_news(conn, "AAPL", company="Apple")
    assert result["fetched"] == 2 and result["inserted"] == 2
    assert conn.execute("SELECT COUNT(*) FROM news WHERE ticker='AAPL'").fetchone()[0] == 2


def test_fetch_news_reports_network_failure(conn, monkeypatch):
    def boom(*args, **kwargs):
        raise OSError("no network")

    monkeypatch.setattr("foollab.news.urllib.request.urlopen", boom)
    result = fetch_news(conn, "MSFT")
    assert result["fetched"] == 0
    assert "no network" in result["error"]


# ---------------------------------------------------------------- shadow book


def test_bands_need_enough_pairs():
    assert _bands([]) == []
    assert _bands([(0.6, 0.1)] * 5) == []
    bands = _bands([(0.5 + i / 100, 0.1 if i % 2 else -0.1) for i in range(20)])
    assert bands and sum(band["n"] for band in bands) == 20


def _seed_predictions(conn):
    conn.execute(
        "INSERT INTO runs(kind, created_at, params, metrics, artifact) VALUES('model','now','{}','{}',?)",
        (json.dumps({"version": 4, "synthetic_rows": 0, "trained_until": "2024-01-01"}),),
    )
    run_id = conn.execute("SELECT id FROM runs").fetchone()[0]
    rec_ids = []
    for index in range(6):
        conn.execute(
            "INSERT INTO recommendations(ticker, action, rec_date, status, created_at)"
            " VALUES(?, 'buy', '2024-01-02', 'closed', 'now')",
            (f"T{index}",),
        )
        rec_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        rec_ids.append(rec_id)
        conn.execute(
            "INSERT INTO predictions(rec_id, horizon_days, model_run_id, probability, expected_alpha,"
            " base_rate, calibration_gap, features_hash, created_at, outcome_alpha, resolved_at)"
            " VALUES(?,252,?,?,0.05,0.6,0.02,'h','now',?, 'now')",
            (rec_id, run_id, 0.5 + index / 100, 0.1 if index % 2 else -0.1),
        )
    conn.execute(
        "INSERT INTO features(rec_id, as_of, entry_date, feature_json) VALUES(?,?,?,?)",
        (rec_ids[0], "2024-01-02", "2024-01-03", json.dumps({"entry_price": 100.0})),
    )
    conn.execute(
        "INSERT INTO decisions(rec_id, action, theoretical_size_pct, fill_price, fill_shares, fill_date, note, decided_at)"
        " VALUES(?, 'act', 3.0, 101.0, 10, '2024-01-03', 'note', 'now')",
        (rec_ids[0],),
    )
    conn.commit()
    return rec_ids[0]


def test_scorecard_scores_frozen_predictions_and_fills(conn):
    _seed_predictions(conn)
    book = scorecard(conn, 252)
    assert book["n_predictions"] == 6
    assert book["n_resolved"] == 6
    assert book["hit_rate"] == pytest.approx(0.5)
    assert book["decision_summary"]["acted"] == 1
    assert book["decision_summary"]["mean_slippage"] == pytest.approx(0.01)
    assert book["by_model"][0]["resolved"] == 6


# ---------------------------------------------------------------- ingest / config / charts / demo


def test_store_email_deduplicates_by_message_id(conn):
    first = store_email(conn, message_id="<a@b>", received_at="2024-01-02", sender="x", subject="s", body="b", source="test")
    second = store_email(conn, message_id="<a@b>", received_at="2024-01-02", sender="x", subject="s", body="b", source="test")
    assert first[1] is True and second[1] is False
    assert first[0] == second[0]


def test_body_from_message_prefers_plain_text():
    message = EmailMessage()
    message["Subject"] = "hi"
    message.set_content("plain body that is long enough to be chosen by the extractor")
    message.add_alternative("<p>html body</p>", subtype="html")
    assert body_from_message(message).startswith("plain body")


def test_reprocess_reports_counts(conn):
    store_email(conn, message_id="<c@d>", received_at="2024-01-02", sender="x", subject="Weekly news",
                body="Nothing to do here.", source="test")
    stats = reprocess(conn, only_unparsed=True)
    assert stats["emails"] == 1
    assert conn.execute("SELECT parsed FROM emails").fetchone()[0] == 2


def test_settings_load_from_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("FOOL_LAB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FOOL_LAB_IMAP_HOST", "imap.example.com")
    monkeypatch.setenv("FOOL_LAB_IMAP_USER", "me")
    monkeypatch.setenv("FOOL_LAB_IMAP_PASSWORD", "pw")
    monkeypatch.setenv("FOOL_LAB_HORIZONS", "21,63")
    monkeypatch.setenv("FOOL_LAB_IMAP_SSL", "false")
    loaded = Settings.load()
    assert loaded.imap_configured is True
    assert loaded.horizons == (21, 63)
    assert loaded.imap_ssl is False
    assert (tmp_path / "data").is_dir()


def test_charts_extra_rendering():
    bars = [
        {"date": "2024-01-02", "close": 10, "adj_close": 10},
        {"date": "2024-01-03", "close": 12, "adj_close": 12},
        {"date": "2024-01-04", "close": 11, "adj_close": 11},
    ]
    assert "<svg" in charts.price_timeline(bars, "2024-01-03", benchmark=bars)
    assert "<svg" in charts.funnel([("emails", 3), ("calls", 2)])
    assert "<svg" in charts.calibration([{"mean_prediction": 0.6, "hit_rate": 0.55, "n": 12}])
    assert "<svg" in charts.waterfall([{"label": "x", "contribution": 0.2}])


def test_demo_loads_real_prices_not_synthetic_ones(conn, settings, demo_prices):
    stats = load_demo(conn, settings, count=20)
    assert stats["recommendations"] == 20
    assert stats["dataset"]["with_features"] > 0
    assert stats["prices"]["tickers"] == 13
    assert conn.execute("SELECT COUNT(*) FROM prices WHERE source = 'synthetic'").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(DISTINCT ticker) FROM prices").fetchone()[0] == 13


def _demo_counts(conn) -> dict:
    return {
        table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in ("recommendations", "emails", "prices", "features", "labels", "predictions", "runs", "pipeline_runs")
    }


def test_demo_is_repeatable_and_does_not_duplicate(conn, settings, demo_prices):
    first = load_demo(conn, settings, count=15)
    snapshot = _demo_counts(conn)
    second = load_demo(conn, settings, count=15)
    assert first["recommendations"] == second["recommendations"] == 15
    assert _demo_counts(conn) == snapshot
    assert conn.execute("SELECT COUNT(*) FROM emails WHERE source = 'demo'").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(DISTINCT ticker) FROM prices").fetchone()[0] == 13
    assert conn.execute("SELECT COUNT(*) FROM prices WHERE source = 'synthetic'").fetchone()[0] == 0


def test_demo_does_not_confuse_a_real_row_mentioning_the_demo(conn, settings, demo_prices):
    from foollab.demo import DemoDatabaseError
    from foollab.ingest import store_email, store_recommendation
    from foollab.parser import Evidence, ParsedRecommendation

    email_id, _ = store_email(
        conn, message_id="<mention@x>", received_at="2024-01-02", sender="f", subject="s", body="b", source="imap"
    )
    parsed = ParsedRecommendation(
        ticker="AAPL",
        action="buy",
        service="stock_advisor",
        company="Apple",
        analyst=None,
        confidence=1.0,
        evidence=[Evidence("quote", "we talked about the synthetic demo row in the notes")],
    )
    rec_id = store_recommendation(conn, email_id=email_id, rec_date="2024-01-02", parsed=parsed)
    conn.commit()

    with pytest.raises(DemoDatabaseError):
        load_demo(conn, settings, count=5)
    assert conn.execute("SELECT COUNT(*) FROM recommendations WHERE id = ?", (rec_id,)).fetchone()[0] == 1


def test_demo_refuses_foreign_ticker_prices(conn, settings, demo_prices):
    from foollab.demo import DemoDatabaseError

    conn.execute(
        "INSERT INTO prices(ticker, date, close, adj_close, source) VALUES('IBM','2024-01-02',999,999,'real')"
    )
    conn.commit()
    with pytest.raises(DemoDatabaseError):
        load_demo(conn, settings, count=5)
    row = conn.execute("SELECT close, source FROM prices WHERE ticker = 'IBM'").fetchone()
    assert row["close"] == 999 and row["source"] == "real"


def test_demo_refreshes_prices_for_its_own_tickers(conn, settings, demo_prices):
    conn.execute(
        "INSERT INTO prices(ticker, date, close, adj_close, source) VALUES('AAPL','2024-01-02',999,999,'yahoo')"
    )
    conn.commit()
    stats = load_demo(conn, settings, count=5)
    assert stats["recommendations"] == 5
    assert conn.execute("SELECT COUNT(*) FROM prices WHERE source = 'synthetic'").fetchone()[0] == 0


def test_demo_refuses_to_mix_with_real_recommendations(conn, settings):
    from foollab.ingest.csv_import import import_csv_text

    import_csv_text(conn, "date,ticker,action\n2024-01-02,AAPL,buy\n")
    with pytest.raises(RuntimeError, match="own database"):
        load_demo(conn, settings, count=5)
    # the real row is untouched
    assert conn.execute("SELECT COUNT(*) FROM recommendations").fetchone()[0] == 1


def test_demo_trains_only_on_real_prices(conn, settings, demo_prices):
    from dataclasses import replace

    stats = load_demo(conn, replace(settings, allow_synthetic_training=False), count=70)
    assert isinstance(stats["models"], dict)
    artifacts = [
        json.loads(row["artifact"])
        for row in conn.execute("SELECT artifact FROM runs WHERE kind = 'model'").fetchall()
    ]
    assert artifacts, "the demo should train with real prices"
    assert all(artifact["synthetic_rows"] == 0 for artifact in artifacts)
    assert conn.execute("SELECT COUNT(*) FROM prices WHERE source = 'synthetic'").fetchone()[0] == 0
    steps = {row[0] for row in conn.execute("SELECT DISTINCT step FROM pipeline_runs").fetchall()}
    assert "train" not in steps  # the demo does not seed a fake training row


def test_scorecard_labels_synthetic_and_legacy_predictions(conn):
    import json

    rec_id = conn.execute("SELECT id FROM recommendations LIMIT 1").fetchone()
    if rec_id is None:
        _seed_predictions(conn)
        rec_id = conn.execute("SELECT id FROM recommendations LIMIT 1").fetchone()
    rec_id = rec_id[0]

    conn.execute(
        "INSERT INTO runs(kind, created_at, params, metrics, artifact) VALUES('model','now','{}','{}',?)",
        (json.dumps({"version": 4, "synthetic_rows": 3, "trained_until": "2024-01-01"}),),
    )
    synthetic_run = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.execute(
        "INSERT INTO predictions(rec_id, horizon_days, model_run_id, probability, features_hash, created_at,"
        " outcome_alpha, resolved_at) VALUES(?,252,?,0.7,'h','now',0.2,'now')",
        (rec_id, synthetic_run),
    )
    conn.commit()

    all_rows = scorecard(conn, 252)
    assert all_rows["n_resolved"] == 7                       # historical + synthetic
    assert all_rows["synthetic_predictions"] == 1
    assert scorecard(conn, 252, allow_synthetic=False)["n_resolved"] == 6


def test_demo_fails_loudly_when_real_prices_are_unavailable(conn, settings, monkeypatch):
    from foollab.demo import DemoDataError
    from foollab.market.store import FetchReport

    monkeypatch.setattr(
        "foollab.demo.ensure_many",
        lambda *args, **kwargs: [FetchReport("AAPL", None, 0, error="provider down")],
    )
    with pytest.raises(DemoDataError, match="no synthetic fallback"):
        load_demo(conn, settings, count=5)
    assert conn.execute("SELECT COUNT(*) FROM recommendations").fetchone()[0] == 0


def test_demo_refuses_prices_that_arrive_synthetic(conn, settings, monkeypatch):
    from foollab.demo import DemoDataError
    from foollab.market.store import FetchReport

    def fake(conn, tickers, start, end, settings, *, allow_network=True, providers=None):
        conn.execute(
            "INSERT INTO prices(ticker, date, close, adj_close, source) VALUES('AAPL','2024-01-02',1,1,'synthetic')"
        )
        conn.commit()
        return [FetchReport(ticker, "synthetic", 1) for ticker in tickers]

    monkeypatch.setattr("foollab.demo.ensure_many", fake)
    with pytest.raises(DemoDataError, match="synthetic"):
        load_demo(conn, settings, count=5)
    # the offending row must be removed, not left behind
    assert conn.execute("SELECT COUNT(*) FROM prices WHERE source = 'synthetic'").fetchone()[0] == 0


def test_demo_removes_a_stale_synthetic_benchmark(conn, settings, demo_prices):
    conn.execute(
        "INSERT INTO prices(ticker, date, close, adj_close, source) VALUES('SPY','2024-01-02',1,1,'synthetic')"
    )
    conn.commit()
    stats = load_demo(conn, settings, count=5)
    assert stats["recommendations"] == 5
    assert conn.execute("SELECT COUNT(*) FROM prices WHERE source = 'synthetic'").fetchone()[0] == 0
    spy_sources = {row[0] for row in conn.execute("SELECT DISTINCT source FROM prices WHERE ticker='SPY'")}
    assert spy_sources == {"yahoo"}


def test_demo_refuses_a_cached_non_yahoo_benchmark(conn, settings, demo_prices, monkeypatch):
    from foollab.demo import DEMO_SYMBOLS, DemoDataError
    from foollab.market.store import FetchReport, upsert_bars

    # The stock history is genuine Yahoo data; only the benchmark is FRED, which
    # the demo must refuse rather than train on the wrong source.
    for ticker in DEMO_SYMBOLS:
        upsert_bars(conn, demo_prices.fetch_daily(ticker, date(2019, 1, 1), date(2026, 12, 31)))
    conn.commit()
    rows = []
    day = date(2020, 1, 1)
    while day <= date(2026, 12, 31):
        if day.weekday() < 5:
            rows.append(("SPY", day.isoformat(), 300.0, 300.0, 300.0, 300.0, 300.0, None, "fred"))
        day += timedelta(days=1)
    conn.executemany(
        "INSERT OR REPLACE INTO prices(ticker, date, open, high, low, close, adj_close, volume, source)"
        " VALUES(?,?,?,?,?,?,?,?,?)",
        rows,
    )
    conn.commit()

    monkeypatch.setattr(
        "foollab.demo.ensure_many",
        lambda *args, **kwargs: [FetchReport(ticker, "cache", 0) for ticker in args[1]],
    )
    with pytest.raises(DemoDataError, match="Yahoo"):
        load_demo(conn, settings, count=5)
    # the user's FRED rows are refused, not deleted
    assert conn.execute("SELECT COUNT(*) FROM prices WHERE source='fred'").fetchone()[0] > 0


def test_a_failed_fetch_preserves_the_previous_demo(conn, settings, demo_prices, monkeypatch):
    from foollab.demo import DemoDataError
    from foollab.market.store import FetchReport

    load_demo(conn, settings, count=5)
    before = conn.execute("SELECT COUNT(*) FROM recommendations").fetchone()[0]
    assert before == 5

    monkeypatch.setattr(
        "foollab.demo.ensure_many",
        lambda *args, **kwargs: [FetchReport("AAPL", None, 0, error="provider down")],
    )
    with pytest.raises(DemoDataError):
        load_demo(conn, settings, count=5)
    assert conn.execute("SELECT COUNT(*) FROM recommendations").fetchone()[0] == before


def test_demo_recognizes_the_older_evidence_marker(conn, settings, demo_prices):
    from foollab.demo import DEMO_EVIDENCE_LEGACY

    conn.execute(
        "INSERT INTO recommendations(ticker, action, rec_date, evidence, status, created_at)"
        " VALUES('AAPL','buy','2024-01-02',?, 'open', 'now')",
        (DEMO_EVIDENCE_LEGACY,),
    )
    conn.commit()
    stats = load_demo(conn, settings, count=5)
    assert stats["recommendations"] == 5
    legacy = conn.execute(
        "SELECT COUNT(*) FROM recommendations WHERE evidence = ?", (DEMO_EVIDENCE_LEGACY,)
    ).fetchone()[0]
    assert legacy == 0


def test_partial_fetch_failure_still_removes_synthetic_rows(conn, settings, monkeypatch):
    from foollab.demo import DemoDataError
    from foollab.market.store import FetchReport

    def fake(conn, tickers, start, end, settings, *, allow_network=True, providers=None):
        conn.execute(
            "INSERT INTO prices(ticker, date, close, adj_close, source) VALUES('AAPL','2024-01-02',1,1,'synthetic')"
        )
        conn.commit()
        reports = [FetchReport("AAPL", "synthetic", 1)]
        reports.extend(
            FetchReport(ticker, None, 0, error="provider down") for ticker in tickers if ticker != "AAPL"
        )
        return reports

    monkeypatch.setattr("foollab.demo.ensure_many", fake)
    with pytest.raises(DemoDataError):
        load_demo(conn, settings, count=5)
    assert conn.execute("SELECT COUNT(*) FROM prices WHERE source = 'synthetic'").fetchone()[0] == 0
