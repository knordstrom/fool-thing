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


def _store(conn, message_id, subject, body, received="2024-03-01"):
    from foollab.ingest import store_email

    email_id, _ = store_email(
        conn, message_id=message_id, received_at=received, sender="fool@fool.com",
        subject=subject, body=body, source="imap",
    )
    conn.commit()
    return email_id


def test_short_symbols_require_ticker_context(conn, settings):
    _store(conn, "<a1@x>", "Weekly markets", "This is a completely unrelated message about markets.")
    _store(conn, "<a2@x>", "Class A shares explained", "A share class is not a ticker.")
    _store(conn, "<a3@x>", "Ticker A update", "$A is our newest pick.")
    _store(conn, "<a5@x>", "Exchange note", "NYSE: A is listed and liquid.")
    _store(conn, "<a6@x>", "Ticker note", "Ticker A looks cheap here.")
    _store(conn, "<a7@x>", "Ticker caps", "TICKER A is our pick.")
    _store(conn, "<a8@x>", "Form guidance", "Choose Option (A) for the form.")
    _store(conn, "<a9@x>", "Section note", "Section (A) covers this.")
    page = TestClient(create_app(settings)).get("/tickers/A").text
    assert "$A is our newest pick" in page            # a real ticker mention
    assert "NYSE: A is listed" in page                # exchange prefix
    assert "Ticker A looks cheap" in page             # explicit label
    assert "TICKER A is our pick" in page             # case-insensitive label
    assert "Class A shares explained" not in page     # a share class, not the ticker
    assert "Weekly markets" not in page               # lowercase article "a"
    assert "Choose Option (A)" not in page            # a list label, not a ticker
    assert "Section (A)" not in page                  # a heading, not a ticker


def test_two_letter_symbols_ignore_pronouns(conn, settings):
    _store(conn, "<it1@x>", "A note", "It is a nice day for a walk.")
    _store(conn, "<it2@x>", "Coverage", "We like $IT today.")
    page = TestClient(create_app(settings)).get("/tickers/IT").text
    assert "$IT today" in page
    assert "nice day" not in page


def test_wildcard_and_underscore_symbols_are_rejected(conn, settings):
    _store(conn, "<w@x>", "Unrelated newsletter", "Nothing here.")
    client = TestClient(create_app(settings))
    for symbol in ("%25", "_", "%25ZZ", "ZZZZZZZZZZZZ"):
        assert "No history" in client.get(f"/tickers/{symbol}").text


def test_ticker_page_keeps_calls_without_features(conn, settings):
    from foollab.ingest import store_recommendation
    from foollab.parser import Evidence, ParsedRecommendation

    email_id = _store(conn, "<zzz@x>", "New recommendation: ZZZ", "ZZZ is our newest pick.")
    store_recommendation(
        conn,
        email_id=email_id,
        rec_date="2024-01-02",
        parsed=ParsedRecommendation("ZZZ", "buy", "stock_advisor", "ZZZ Corp", None, 0.9, [Evidence("k", "v")]),
    )
    conn.commit()
    page = TestClient(create_app(settings)).get("/tickers/ZZZ").text
    assert "ZZZ Corp" in page
    assert "No parsed calls" not in page


def test_mentions_are_capped_and_exclude_linked_emails(conn, settings):
    from foollab.ingest import store_recommendation
    from foollab.parser import Evidence, ParsedRecommendation

    linked_id = _store(conn, "<linked@x>", "SHOP recommendation", "SHOP is our newest pick.")
    store_recommendation(
        conn,
        email_id=linked_id,
        rec_date="2024-04-01",
        parsed=ParsedRecommendation("SHOP", "buy", "stock_advisor", "Shopify", None, 0.9, [Evidence("k", "v")]),
    )
    conn.commit()
    for index in range(60):
        _store(conn, f"<m{index}@x>", f"SHOP note {index}", "SHOP keeps appearing.", received=f"2024-05-{1 + index % 28:02d}")
    page = TestClient(create_app(settings)).get("/tickers/SHOP").text
    # the linked email appears once, in the source section, not again as a mention
    assert page.count("SHOP recommendation") == 1
    assert "Source emails" in page
    # mention-only emails are capped at 50
    import re

    rendered = {int(match) for match in re.findall(r"SHOP note (\d+)</strong>", page)}
    assert 0 < len(rendered) <= 50


def test_email_bodies_are_escaped(conn, settings):
    _store(conn, "<xss@x>", "AAPL <script>alert('s')</script>", "AAPL <img src=x onerror=alert(1)>")
    page = TestClient(create_app(settings)).get("/tickers/AAPL").text
    assert "<script>alert" not in page
    assert "&lt;script&gt;" in page
    assert "<img src=x" not in page
    assert "&lt;img" in page


def test_calls_page_links_each_call_to_its_detail(conn, settings):
    seed_emails(conn)
    build_dataset(conn, settings, allow_network=False)
    rec_id = conn.execute("SELECT id FROM recommendations LIMIT 1").fetchone()[0]
    page = TestClient(create_app(settings)).get("/recommendations").text
    assert f'href="/recommendations/{rec_id}"' in page


def test_linked_emails_beyond_the_display_cap_are_not_relisted_as_mentions(conn, settings):
    from foollab.ingest import store_recommendation
    from foollab.parser import ParsedRecommendation

    for index in range(101):
        email_id = _store(
            conn, f"<cap{index}@x>", f"Linked note {index:03d}",
            "SHOP is mentioned here.", received=f"2024-06-{1 + index % 28:02d}",
        )
        store_recommendation(
            conn,
            email_id=email_id,
            rec_date="2024-06-01",
            parsed=ParsedRecommendation("SHOP", "buy", "stock_advisor", "Shopify", None, 0.9, []),
        )
    conn.commit()
    _store(conn, "<mention@x>", "SHOP mention only", "SHOP appears here without a call.", received="2024-07-01")
    page = TestClient(create_app(settings)).get("/tickers/SHOP").text
    assert "SHOP mention only" in page
    # the 101st linked email is outside the 100-item display cap and must not
    # reappear in the mention section
    mentions_section = page.split("Other emails mentioning SHOP", 1)[-1]
    assert "Linked note 000" not in mentions_section
