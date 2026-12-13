"""News headlines and a small, honest sentiment score.

Headlines come from Google News' RSS search, which needs no key. The sentiment
lexicon is deliberately tiny and transparent: it is a feature, not a verdict,
and the UI says so. When the network is unavailable the app records nothing and
news features stay empty rather than guessing.
"""

from __future__ import annotations

import re
import sqlite3
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

POSITIVE = {
    "beat": 1.0, "beats": 1.0, "surge": 1.0, "surges": 1.0, "soar": 1.0, "soars": 1.0,
    "rally": 0.8, "rallies": 0.8, "jump": 0.8, "jumps": 0.8, "gain": 0.6, "gains": 0.6,
    "record": 0.8, "growth": 0.5, "upgrade": 0.9, "upgraded": 0.9, "outperform": 0.8,
    "buy": 0.5, "bullish": 1.0, "strong": 0.6, "top": 0.3, "wins": 0.6, "win": 0.6,
    "profit": 0.5, "profits": 0.5, "raise": 0.5, "raised": 0.5, "boost": 0.6,
    "expansion": 0.4, "partnership": 0.4, "breakthrough": 0.8, "approval": 0.5,
}
NEGATIVE = {
    "miss": -1.0, "misses": -1.0, "plunge": -1.0, "plunges": -1.0, "fall": -0.6, "falls": -0.6,
    "drop": -0.7, "drops": -0.7, "slump": -0.9, "crash": -1.0, "lawsuit": -0.8, "sued": -0.8,
    "probe": -0.7, "investigation": -0.7, "downgrade": -0.9, "downgraded": -0.9, "underperform": -0.8,
    "sell": -0.5, "bearish": -1.0, "weak": -0.6, "loss": -0.6, "losses": -0.6, "cut": -0.6,
    "cuts": -0.6, "layoff": -0.7, "layoffs": -0.7, "recall": -0.6, "fraud": -1.0,
    "warning": -0.6, "warns": -0.6, "decline": -0.6, "declines": -0.6, "short": -0.3,
    "bankruptcy": -1.0, "delisting": -1.0, "halts": -0.6, "subpoena": -0.8,
}

_WORD_RE = re.compile(r"[a-z][a-z'-]+")


def score_text(text: str) -> float | None:
    words = _WORD_RE.findall((text or "").lower())
    if not words:
        return None
    total = 0.0
    hits = 0
    for word in words:
        if word in POSITIVE:
            total += POSITIVE[word]
            hits += 1
        elif word in NEGATIVE:
            total += NEGATIVE[word]
            hits += 1
    if hits == 0:
        return 0.0
    # Averaged and clamped so one sensational headline cannot dominate.
    return max(-1.0, min(1.0, total / max(3, hits)))


def _parse_rss(payload: bytes) -> list[dict]:
    items: list[dict] = []
    try:
        root = ET.fromstring(payload)
    except ET.ParseError:
        return items
    for node in root.iter("item"):
        title = (node.findtext("title") or "").strip()
        link = (node.findtext("link") or "").strip()
        published = (node.findtext("pubDate") or "").strip()
        if not title:
            continue
        items.append({"title": title, "url": link, "published": published, "source": "google_news"})
    return items


def _parse_date(value: str) -> str:
    for fmt in ("%a, %d %b %Y %H:%M:%S %Z", "%a, %d %b %Y %H:%M:%S %z", "%Y-%m-%dT%H:%M:%SZ"):
        try:
            parsed = datetime.strptime(value, fmt)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc).date().isoformat()
        except ValueError:
            continue
    return datetime.now(tz=timezone.utc).date().isoformat()


def fetch_news(
    conn: sqlite3.Connection,
    ticker: str,
    *,
    company: str | None = None,
    timeout: int = 20,
) -> dict[str, int]:
    """Fetch recent headlines for one ticker and store them with sentiment."""
    query = f'"{company}" stock' if company else f"{ticker} stock"
    url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(
        {"q": query, "hl": "en-US", "gl": "US", "ceid": "US:en"}
    )
    request = urllib.request.Request(url, headers={"User-Agent": "fool-lab/0.1 (+local research tool)"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = response.read()
    except Exception as exc:
        return {"fetched": 0, "inserted": 0, "error": str(exc)}

    now = datetime.now(tz=timezone.utc).isoformat(timespec="seconds")
    inserted = 0
    items = _parse_rss(payload)
    for item in items:
        sentiment = score_text(item["title"])
        try:
            conn.execute(
                "INSERT INTO news(ticker, published_at, title, url, source, sentiment, fetched_at)"
                " VALUES(?,?,?,?,?,?,?) ON CONFLICT(url) DO UPDATE SET sentiment=excluded.sentiment",
                (
                    ticker.upper(),
                    _parse_date(item["published"]),
                    item["title"],
                    item["url"] or None,
                    item["source"],
                    sentiment,
                    now,
                ),
            )
            inserted += 1
        except sqlite3.Error:
            continue
    conn.commit()
    return {"fetched": len(items), "inserted": inserted, "error": ""}


def fetch_many(conn: sqlite3.Connection, items: list[tuple[str, str | None]]) -> dict[str, int]:
    total = {"fetched": 0, "inserted": 0, "errors": 0}
    for ticker, company in items:
        result = fetch_news(conn, ticker, company=company)
        total["fetched"] += result["fetched"]
        total["inserted"] += result["inserted"]
        if result.get("error"):
            total["errors"] += 1
    return total


def recent_for_ticker(conn: sqlite3.Connection, ticker: str, before: str, days: int = 30) -> list[dict]:
    cutoff = (datetime.fromisoformat(before) - timedelta(days=days)).date().isoformat()
    rows = conn.execute(
        "SELECT published_at, title, url, sentiment FROM news WHERE ticker = ? AND published_at >= ? AND published_at < ?"
        " ORDER BY published_at DESC",
        (ticker.upper(), cutoff, before),
    ).fetchall()
    return [dict(row) for row in rows]
