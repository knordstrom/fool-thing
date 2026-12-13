"""Parser behaviour on the kinds of mail a Stock Advisor subscriber actually gets."""

from __future__ import annotations

from foollab.parser import parse_email

BUY_EMAIL = """\
Hi Keith,

David Gardner here. Our newest Stock Advisor recommendation is Shopify
(NYSE: SHOP).

The company helps merchants sell everywhere, and its take rate is expanding.
We think the market is underestimating how durable that growth is.

Fool on,
David

https://www.fool.com/investing/2024/04/11/shopify-stock-buy/?utm_source=SA&utm_medium=email
"""

SELL_EMAIL = """\
Fool community,

We're selling MercadoLibre (NASDAQ: MELI) from Stock Advisor. The business is fine,
but the valuation now assumes a lot, and we have better places for the money.
"""

ADD_EMAIL = """\
Tom Gardner here. We're adding to our position in Cloudflare (NYSE: NET) after
the recent pullback. Nothing about the thesis has changed.
"""

NEWSLETTER_EMAIL = """\
This week on Fool.com: three things we're watching in the market, and why
patience still beats predicting. Read more on the site.
"""


def test_parses_a_buy_recommendation():
    parsed = parse_email("New Stock Recommendation: Shopify", "David Gardner <david@fool.com>", BUY_EMAIL)
    assert parsed is not None
    assert parsed.ticker == "SHOP"
    assert parsed.action == "buy"
    assert parsed.service == "stock_advisor"
    assert parsed.analyst == "David Gardner"
    assert parsed.company and "Shopify" in parsed.company
    assert parsed.confidence >= 0.6


def test_parses_a_sell_alert_and_prefers_sell_over_buy_words():
    parsed = parse_email("Sell Alert: MercadoLibre", "fool@fool.com", SELL_EMAIL)
    assert parsed is not None
    assert parsed.ticker == "MELI"
    assert parsed.action == "sell"


def test_parses_an_add_to_position():
    parsed = parse_email("Adding to Cloudflare", "Tom Gardner <tom@fool.com>", ADD_EMAIL)
    assert parsed is not None
    assert parsed.ticker == "NET"
    assert parsed.action == "add"


def test_a_newsletter_without_a_call_is_not_a_recommendation():
    assert parse_email("This week on Fool.com", "fool@fool.com", NEWSLETTER_EMAIL) is None


def test_tracking_links_do_not_become_tickers():
    body = BUY_EMAIL + "\nhttps://www.fool.com/quote/NYSE/SHOP/ and https://fool.com/SA/BUY"
    parsed = parse_email("Recommendation", "fool@fool.com", body)
    assert parsed is not None
    assert parsed.ticker == "SHOP"
    assert "UTM" not in parsed.alternatives


def test_dollar_ticker_and_company_parenthesis_are_recognized():
    body = "We just bought $CRWD. CrowdStrike (CRWD) is a Rule Breakers pick."
    parsed = parse_email("Buy alert", "fool@fool.com", body)
    assert parsed is not None
    assert parsed.ticker == "CRWD"
    assert parsed.action == "buy"


def test_html_body_is_understood_after_conversion():
    from foollab.text import html_to_text

    html = """
    <html><body>
      <p>Our new Stock Advisor recommendation is <strong>Datadog</strong> (NASDAQ: DDOG).</p>
      <p>We are buying shares today.</p>
      <script>var ticker = "ZZZZ";</script>
    </body></html>
    """
    parsed = parse_email("New recommendation", "fool@fool.com", html_to_text(html))
    assert parsed is not None
    assert parsed.ticker == "DDOG"
    assert parsed.action == "buy"


def test_confidence_is_lower_for_a_bare_mention():
    parsed = parse_email("Quick note", "fool@fool.com", "We bought AAPL today.")
    assert parsed is not None
    assert parsed.ticker == "AAPL"
    assert parsed.confidence < 0.75


def test_headlines_that_are_not_calls_are_rejected():
    # A question, a listicle, and a newsletter that all contain a ticker and a buy word.
    assert parse_email("Should You Buy Costco (COST) Stock Right Now?", "fool@fool.com", "Costco (NASDAQ: COST) is a great business.") is None
    assert parse_email("3 Stocks to Buy in a Recession", "fool@fool.com", "Apple (AAPL) and two others look interesting.") is None
    assert parse_email("Motley Fool Weekly News: What to Watch", "fool@fool.com", "Click here to read more.") is None


def test_we_are_buying_phrasing_is_a_call():
    parsed = parse_email(
        "Adding to the portfolio",
        "fool@fool.com",
        "We're buying more Amazon (NASDAQ: AMZN) for Stock Advisor this month.",
    )
    assert parsed is not None
    assert parsed.ticker == "AMZN"
    assert parsed.action == "buy"


def test_question_and_negated_sells_are_rejected():
    body = "Costco (NASDAQ: COST) remains a wonderful business."
    assert parse_email("Should You Sell Costco (COST) Stock?", "fool@fool.com", body) is None
    assert parse_email("Time to Sell Shopify (SHOP) Stock?", "fool@fool.com", "Shopify (NYSE: SHOP) is expensive.") is None
    assert parse_email(
        "Sell alert: Shopify", "fool@fool.com", "We're not selling our Shopify (NYSE: SHOP) shares."
    ) is None
