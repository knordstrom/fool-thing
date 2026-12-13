"""The calls page exposes the emails behind each ticker."""

from __future__ import annotations

from fastapi.testclient import TestClient

from foollab.dataset import build_dataset
from foollab.ingest import store_email, store_recommendation
from foollab.parser import Evidence, ParsedRecommendation
from foollab.web.app import create_app


def seed_emails(conn) -> tuple[int, int]:
    linked_id, _ = store_email(
        conn,
        message_id="<linked@x>",
        received_at="2024-01-02",
        sender="fool@fool.com",
        subject="New Stock Recommendation: Shopify",
        body="Our newest Stock Advisor recommendation is Shopify (NYSE: SHOP).",
        source="imap",
    )
    store_recommendation(
        conn,
        email_id=linked_id,
        rec_date="2024-01-02",
        parsed=ParsedRecommendation(
            ticker="SHOP",
            action="buy",
            service="stock_advisor",
            company="Shopify",
            analyst=None,
            confidence=0.9,
            evidence=[Evidence("action", "matched 'newest stock advisor recommendation'")],
        ),
    )
    mention_id, _ = store_email(
        conn,
        message_id="<mention@x>",
        received_at="2024-02-01",
        sender="fool@fool.com",
        subject="Weekly news roundup",
        body="SHOP had a quarter to remember, and Shopify keeps expanding.",
        source="imap",
    )
    conn.commit()
    return linked_id, mention_id


def test_calls_page_shows_the_source_email_subject(conn, settings):
    seed_emails(conn)
    build_dataset(conn, settings, allow_network=False)
    page = TestClient(create_app(settings)).get("/recommendations").text
    assert "New Stock Recommendation: Shopify" in page
    # the ticker links to its own history page
    assert 'href="/tickers/SHOP"' in page


def test_ticker_page_lists_linked_and_mentioning_emails(conn, settings):
    seed_emails(conn)
    build_dataset(conn, settings, allow_network=False)
    page = TestClient(create_app(settings)).get("/tickers/SHOP").text
    assert "New Stock Recommendation: Shopify" in page      # linked to the call
    assert "Weekly news roundup" in page                    # mentions the ticker only
    assert "quarter to remember" in page                    # body is available
    assert "Source emails" in page and "Other emails mentioning SHOP" in page


def test_ticker_page_is_case_insensitive_and_reports_unknowns(conn, settings):
    seed_emails(conn)
    client = TestClient(create_app(settings))
    assert "New Stock Recommendation: Shopify" in client.get("/tickers/shop").text
    assert "No history" in client.get("/tickers/ZZZZ").text
