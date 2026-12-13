"""Edge cases in providers, IMAP sync, news, config, text and ingest helpers."""

from __future__ import annotations

import sys
from datetime import date, datetime
from email.message import EmailMessage

import pytest

from foollab.config import Settings, _as_bool, _as_int, _load_env_file
from foollab.ingest import body_from_message, parse_date_header, store_recommendation
from foollab.ingest.imap_sync import sync_imap
from foollab.market.providers import (
    CsvProvider,
    FredProvider,
    ProviderError,
    YahooProvider,
    provider_chain,
)
from foollab.market.store import (
    coverage,
    get_bars,
    is_synthetic,
    latest_date,
    upsert_bars,
)
from foollab.news import (
    _parse_date,
    _parse_rss,
    fetch_many,
    fetch_news,
    recent_for_ticker,
    score_text,
)
from foollab.parser import Evidence, ParsedRecommendation
from foollab.text import html_to_text, normalize_text, snippet, strip_urls

# ---------------------------------------------------------------- yahoo


class _Columns(list):
    def __init__(self, values, nlevels=1):
        super().__init__(values)
        self.nlevels = nlevels


class _Frame:
    def __init__(self, rows, multi=False):
        self._rows = rows
        self.columns = _Columns([("Close", "X"), ("Adj Close", "X")] if multi else ["Close"], 2 if multi else 1)

    def __len__(self):
        return len(self._rows)

    def dropna(self, how=None):
        return self

    def iterrows(self):
        return iter(self._rows)


def _fake_yfinance(monkeypatch, frame=None, error=None):
    module = type(sys)("yfinance")

    def download(*args, **kwargs):
        if error:
            raise error
        return frame

    module.download = download
    monkeypatch.setitem(sys.modules, "yfinance", module)


def test_yahoo_parses_a_multiindex_frame(monkeypatch):
    rows = [
        (datetime(2024, 1, 2), {"Open": 1, "High": 2, "Low": 0.5, "Close": 1.5, "Adj Close": 1.4, "Volume": 10}),
        (datetime(2024, 1, 3), {"Open": None, "Close": None}),
    ]
    _fake_yfinance(monkeypatch, _Frame(rows, multi=True))
    bars = YahooProvider().fetch_daily("X", date(2024, 1, 1), date(2024, 1, 5))
    assert len(bars) == 1
    assert bars[0].adj_close == 1.4 and bars[0].source == "yahoo"


def test_yahoo_without_adjusted_close_falls_back_to_close(monkeypatch):
    rows = [(datetime(2024, 1, 2), {"Close": 7.0})]
    _fake_yfinance(monkeypatch, _Frame(rows))
    bars = YahooProvider().fetch_daily("X", date(2024, 1, 1), date(2024, 1, 5))
    assert bars[0].adj_close == 7.0


def test_yahoo_empty_and_failing_downloads_raise_provider_error(monkeypatch):
    _fake_yfinance(monkeypatch, _Frame([]))
    with pytest.raises(ProviderError):
        YahooProvider().fetch_daily("X", date(2024, 1, 1), date(2024, 1, 5))

    _fake_yfinance(monkeypatch, error=RuntimeError("429"))
    with pytest.raises(ProviderError):
        YahooProvider().fetch_daily("X", date(2024, 1, 1), date(2024, 1, 5))


def test_yahoo_without_the_package_raises(monkeypatch):
    monkeypatch.setitem(sys.modules, "yfinance", None)
    with pytest.raises(ProviderError):
        YahooProvider().fetch_daily("X", date(2024, 1, 1), date(2024, 1, 5))


# ---------------------------------------------------------------- fred / csv


class _Response:
    def __init__(self, payload: str):
        self.payload = payload.encode()

    def read(self):
        return self.payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_fred_parses_levels_and_skips_bad_rows(monkeypatch):
    csv = (
        "observation_date,SP500\n"
        "2024-01-02,4700.5\n"
        "2024-01-03,.\n"
        "2024-01-04,not-a-date\n"
        "2024-01-05,4750.0\n"
    )
    monkeypatch.setattr("foollab.market.providers.urllib.request.urlopen", lambda *a, **k: _Response(csv))
    bars = FredProvider().fetch_daily("SPY", date(2024, 1, 1), date(2024, 1, 6))
    assert [bar.date for bar in bars] == ["2024-01-02", "2024-01-05"]


def test_fred_errors(monkeypatch):
    with pytest.raises(ProviderError):
        FredProvider().fetch_daily("AAPL", date(2024, 1, 1), date(2024, 1, 2))

    def boom(*args, **kwargs):
        raise OSError("down")

    monkeypatch.setattr("foollab.market.providers.urllib.request.urlopen", boom)
    with pytest.raises(ProviderError):
        FredProvider().fetch_daily("SPY", date(2024, 1, 1), date(2024, 1, 2))

    monkeypatch.setattr(
        "foollab.market.providers.urllib.request.urlopen",
        lambda *a, **k: _Response("observation_date,SP500\n"),
    )
    with pytest.raises(ProviderError):
        FredProvider().fetch_daily("SPY", date(2024, 1, 1), date(2024, 1, 2))


def test_csv_provider_edge_cases(tmp_path):
    with pytest.raises(ProviderError):
        CsvProvider(tmp_path).fetch_daily("MISS", date(2024, 1, 1), date(2024, 1, 2))

    (tmp_path / "EMPTY.csv").write_text("date,close\n", encoding="utf-8")
    with pytest.raises(ProviderError):
        CsvProvider(tmp_path).fetch_daily("EMPTY", date(2024, 1, 1), date(2024, 1, 2))

    (tmp_path / "BAD.csv").write_text(
        "Date,Close,Adj Close\nnot-a-date,10,10\n2024-01-03,not-a-number,11\n", encoding="utf-8"
    )
    with pytest.raises(ProviderError):
        CsvProvider(tmp_path).fetch_daily("BAD", date(2024, 1, 1), date(2024, 1, 9))

    (tmp_path / "OK.csv").write_text(
        "Date,Close,pct_change\n2024-01-02,10,0\n2024-01-03,11,0.1\n", encoding="utf-8"
    )
    bars = CsvProvider(tmp_path).fetch_daily("ok", date(2024, 1, 1), date(2024, 1, 9))
    assert bars[0].adj_close == 10.0 and bars[1].close == 11.0


def test_provider_chain_respects_source_and_network(tmp_path):
    assert [p.name for p in provider_chain(source="auto", csv_dir=tmp_path, allow_network=False)] == ["csv"]
    assert [p.name for p in provider_chain(source="yahoo", csv_dir=tmp_path, allow_network=False)] == []
    assert [p.name for p in provider_chain(source="CSV", csv_dir=tmp_path)] == ["csv"]


# ---------------------------------------------------------------- store helpers


def test_store_helpers_on_an_empty_database(conn):
    assert upsert_bars(conn, []) == 0
    assert coverage(conn, "NONE") == (None, None, 0)
    assert latest_date(conn, "NONE") is None
    assert is_synthetic(conn, "NONE") is False
    assert get_bars(conn, "NONE", date(2024, 1, 1), date(2024, 12, 31)) == []


# ---------------------------------------------------------------- imap

RAW_ONE = (
    b"From: fool@fool.com\r\nSubject: New Stock Recommendation: Shopify\r\n"
    b"Message-ID: <one@fool.com>\r\nDate: Mon, 11 Apr 2022 09:00:00 -0400\r\n"
    b"Content-Type: text/plain; charset=utf-8\r\n\r\n"
    b"Our newest Stock Advisor recommendation is Shopify (NYSE: SHOP).\r\n"
)


class FakeIMAP:
    instances: list[FakeIMAP] = []

    def __init__(self, host, port):
        self.host = host
        self.port = port
        self.logged_out = False
        self.selected: tuple | None = None
        self.searches: list[str] = []
        FakeIMAP.instances.append(self)

    def login(self, user, password):
        return ("OK", [b"logged in"])

    def select(self, folder, readonly=True):
        self.selected = (folder, readonly)
        return ("OK", [b"1"])

    def search(self, charset, query):
        self.searches.append(query)
        return ("OK", [b"1 2"])

    def fetch(self, num, spec):
        if num == b"2":
            return ("NO", [])
        return ("OK", [(b"1", RAW_ONE)])

    def logout(self):
        self.logged_out = True
        return ("BYE", [b"bye"])


def test_imap_sync_reads_readonly_and_deduplicates(conn, settings, monkeypatch):
    FakeIMAP.instances.clear()
    monkeypatch.setattr("foollab.ingest.imap_sync.imaplib.IMAP4_SSL", FakeIMAP)
    settings.imap_host, settings.imap_user, settings.imap_password = "imap.test", "me", "pw"
    stats = sync_imap(conn, settings)
    assert stats == {"fetched": 1, "inserted": 1, "recommendations": 1}
    assert FakeIMAP.instances[0].selected == ("INBOX", True)
    assert FakeIMAP.instances[0].logged_out is True
    assert conn.execute("SELECT COUNT(*) FROM recommendations").fetchone()[0] == 1


def test_imap_sync_requires_configuration(conn, settings):
    with pytest.raises(RuntimeError):
        sync_imap(conn, settings)


def test_imap_sync_fails_on_select_and_search(conn, settings, monkeypatch):
    settings.imap_host, settings.imap_user, settings.imap_password = "h", "u", "p"

    class BadSelect(FakeIMAP):
        def select(self, folder, readonly=True):
            return ("NO", [])

    monkeypatch.setattr("foollab.ingest.imap_sync.imaplib.IMAP4_SSL", BadSelect)
    with pytest.raises(RuntimeError):
        sync_imap(conn, settings)

    class BadSearch(FakeIMAP):
        def search(self, charset, query):
            return ("NO", [])

    monkeypatch.setattr("foollab.ingest.imap_sync.imaplib.IMAP4_SSL", BadSearch)
    with pytest.raises(RuntimeError):
        sync_imap(conn, settings)


def test_imap_sync_can_use_plain_imap(conn, settings, monkeypatch):
    settings.imap_host, settings.imap_user, settings.imap_password = "h", "u", "p"
    settings.imap_ssl = False
    monkeypatch.setattr("foollab.ingest.imap_sync.imaplib.IMAP4", FakeIMAP)
    stats = sync_imap(conn, settings)
    assert stats["fetched"] == 1


# ---------------------------------------------------------------- news


def test_sentiment_edges():
    assert score_text("") is None
    assert score_text("   ") is None
    assert score_text("surge upgrades record") > 0
    assert score_text("crash fraud lawsuit") < 0


def test_news_parsing_edges(monkeypatch):
    assert _parse_rss(b"<not-rss") == []
    assert _parse_rss(b"<rss><channel><item><link>x</link></item></channel></rss>") == []
    assert _parse_date("garbage")
    assert _parse_date("2024-01-08T10:00:00Z") == "2024-01-08"

    items = _parse_rss(
        b"<rss><channel><item><title>Valid</title><pubDate>Mon, 08 Jan 2024 10:00:00 GMT</pubDate></item>"
        b"<item><title>No date</title></item></channel></rss>"
    )
    assert [item["title"] for item in items] == ["Valid", "No date"]


def test_fetch_news_skips_items_without_titles(conn, monkeypatch):
    payload = b"<rss><channel><item><title>Only one</title></item></channel></rss>"
    monkeypatch.setattr(
        "foollab.news.urllib.request.urlopen", lambda *a, **k: _Response(payload.decode())
    )
    result = fetch_news(conn, "AAPL")
    assert result == {"fetched": 1, "inserted": 1, "error": ""}


def test_fetch_many_and_recent_window(conn, monkeypatch):
    calls = {"n": 0}

    def fake_fetch(conn, ticker, company=None, timeout=20):
        calls["n"] += 1
        return {"fetched": 1, "inserted": 1, "error": "x" if ticker == "BAD" else ""}

    monkeypatch.setattr("foollab.news.fetch_news", fake_fetch)
    totals = fetch_many(conn, [("AAPL", "Apple"), ("BAD", None)])
    assert calls["n"] == 2
    assert totals == {"fetched": 2, "inserted": 2, "errors": 1}

    conn.execute(
        "INSERT INTO news(ticker, published_at, title, url, source, sentiment, fetched_at)"
        " VALUES('AAPL','2024-01-05','Inside','https://e/1','t',0.4,'now')"
    )
    conn.commit()
    assert recent_for_ticker(conn, "AAPL", "2024-01-20", days=30)
    assert recent_for_ticker(conn, "AAPL", "2024-01-20", days=1) == []


# ---------------------------------------------------------------- config / text / ingest


def test_env_file_parsing(tmp_path):
    env = tmp_path / ".env"
    env.write_text("# comment\n\nFOOL_LAB_A=1\nFOOL_LAB_B='two'\nFOOL_LAB_C=\"three\"\nbroken\n", encoding="utf-8")
    values = _load_env_file(env)
    assert values == {"FOOL_LAB_A": "1", "FOOL_LAB_B": "two", "FOOL_LAB_C": "three"}
    assert _load_env_file(tmp_path / "missing") == {}


def test_settings_parsing_edges(monkeypatch, tmp_path):
    assert _as_bool(None, True) is True
    assert _as_bool("yes", False) is True
    assert _as_bool("off", True) is False
    assert _as_int("not-a-number", 7) == 7
    assert _as_int("", None) is None

    settings = Settings(data_dir=tmp_path, db_path=tmp_path / "x.db")
    assert settings.db_path.name == "x.db"
    assert settings.imap_configured is False
    assert settings.raw_mail_dir.name == "raw"

    monkeypatch.setenv("FOOL_LAB_HORIZONS", "bad,,")
    monkeypatch.setenv("FOOL_LAB_DEFAULT_HORIZON", "nope")
    loaded = Settings.load()
    assert loaded.horizons == (21, 63, 126, 252, 504)
    assert loaded.default_horizon == 252


def test_text_utilities_edges():
    assert html_to_text("") == ""
    assert html_to_text("<script>bad()</script><p>Good</p>") == "Good"
    assert normalize_text("a\n\n\n\nb") == "a\n\nb"
    assert " ".join(strip_urls("see https://x.test/a and http://y.test").split()) == "see and"
    assert snippet("hello world", "missing") == ""
    assert snippet("x" * 200, "x").startswith("…") is False


def test_body_extraction_variants():
    html_only = EmailMessage()
    html_only["Subject"] = "html"
    html_only.set_content("<p>Only html body here</p>", subtype="html")
    assert "Only html body" in body_from_message(html_only)

    multipart = EmailMessage()
    multipart["Subject"] = "multi"
    multipart.set_content("short")
    multipart.add_alternative("<p>" + "long html body " * 10 + "</p>", subtype="html")
    assert "long html body" in body_from_message(multipart)

    attachment = EmailMessage()
    attachment["Subject"] = "att"
    attachment.set_content("plain text body that is definitely long enough to be chosen")
    attachment.add_attachment(b"binary", maintype="application", subtype="octet-stream", filename="a.bin")
    assert body_from_message(attachment).startswith("plain text body")

    empty = EmailMessage()
    empty["Subject"] = "none"
    assert body_from_message(empty) == ""


def test_ingest_date_edges(conn):
    assert parse_date_header(None)
    assert parse_date_header("not a date")
    assert parse_date_header("Mon, 11 Apr 2022 09:00:00 -0400") == "2022-04-11"


def test_store_recommendation_is_idempotent(conn):
    from foollab.ingest import store_email

    email_id, _ = store_email(
        conn, message_id="<idem@x>", received_at="2024-01-02", sender="f", subject="s", body="b", source="test"
    )
    parsed = ParsedRecommendation(
        ticker="AAPL",
        action="buy",
        service="stock_advisor",
        company="Apple",
        analyst=None,
        confidence=1.0,
        evidence=[Evidence("source", "test")],
    )
    first = store_recommendation(conn, email_id=email_id, rec_date="2024-01-02", parsed=parsed)
    second = store_recommendation(conn, email_id=email_id, rec_date="2024-01-02", parsed=parsed)
    assert first is not None and second is None


def test_imap_date_is_locale_independent():
    from foollab.ingest.imap_sync import imap_date

    assert imap_date(date(2020, 1, 2)) == "02-Jan-2020"
    assert imap_date(date(2024, 12, 31)) == "31-Dec-2024"


def test_imap_sync_since_filters_and_fetches_the_whole_window(conn, settings, monkeypatch):
    FakeIMAP.instances.clear()
    monkeypatch.setattr("foollab.ingest.imap_sync.imaplib.IMAP4_SSL", FakeIMAP)
    settings.imap_host, settings.imap_user, settings.imap_password = "h", "u", "p"
    stats = sync_imap(conn, settings, limit=1, since=date(2020, 1, 15))
    query = FakeIMAP.instances[0].searches[0]
    assert query.startswith('(FROM "fool.com")') and "SINCE 15-Jan-2020" in query
    assert stats["since"] == "2020-01-15"
    # limit=1 is ignored for a backfill: both ids are attempted, or the older
    # message would never be fetched.
    assert stats["fetched"] == 1
    assert stats["inserted"] == 1
