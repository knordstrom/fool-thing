"""Motley Fool email parser.

Deliberately heuristic: the app must work on whatever the subscriber's mailbox
actually contains, and templates change. Every field carries evidence so the
parse report can show *why* a recommendation was extracted, and low-confidence
parses are surfaced for review instead of silently trusted.

The parser is a pure function of (subject, sender, body) so it is cheap to test
and cheap to re-run over a whole mailbox.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .text import snippet, strip_urls

# Services this app knows how to label. Extend freely; unknown strings are kept.
SERVICES: dict[str, str] = {
    "stock advisor": "stock_advisor",
    "rule breakers": "rule_breakers",
    "rule breaker": "rule_breakers",
    "everlasting": "everlasting",
    "10x": "tenx",
    "motley fool one": "one",
    "real money": "real_money",
}

ANALYSTS = [
    "David Gardner", "Tom Gardner", "Jeff Fischer", "Andy Cross", "Ron Gross",
    "Brian Feroldi", "Brian Stoffel", "Rick Munarriz", "Jason Moser", "Emily Flippen",
    "Matt Argersinger", "Seth Jayson", "Tim Beyers", "Dan Caplinger", "Jim Gillies",
    "Bill Barker", "Buck Hartzell", "John Rotonti", "Auri Hughes", "Sanmeet Deo",
    "Nick Rossolillo", "Jeremy Bowman", "Rachel Warren", "Keith Speights",
]

# Uppercase tokens that look like tickers but are not.
TICKER_STOPWORDS = {
    "CEO", "CFO", "COO", "CTO", "IPO", "USA", "USD", "ETF", "GDP", "AI", "API",
    "OK", "PS", "PE", "REIT", "NYSE", "NASDAQ", "SEC", "FED", "IRA", "ROI",
    "FAQ", "PDF", "URL", "HTML", "AM", "PM", "EST", "PST", "Q1", "Q2", "Q3", "Q4",
    "EPS", "TTM", "YOY", "FCF", "GAAP", "LLC", "INC", "THE", "AND", "FOR", "YOU",
    "NEW", "NOT", "BUY", "SELL", "HOLD", "ADD", "ALL", "OWN", "TOP", "BEST",
    "FOOL", "MOTLEY", "STOCK", "STOCKS", "ADVISOR", "RECOMMENDATION", "NOW",
    "JUST", "MORE", "WHY", "HOW", "WHAT", "THIS", "THAT", "WITH", "FROM",
}

_ACTION_PATTERNS: list[tuple[str, list[str]]] = [
    ("sell", [r"\bsell alert\b", r"\btime to sell\b", r"\bwe(?:'re| are) selling\b", r"\bsell(?:ing)? (?:your|all|the) (?:shares|position|stock)\b", r"\bexit (?:the )?position\b"]),
    ("trim", [r"\btrim(?:ming)?\b", r"\bsell (?:half|a portion)\b", r"\btake (?:some )?profits\b"]),
    ("add", [r"\badd(?:ing)? to (?:your |the |our |my )?(?:position|stake|shares)\b", r"\bbuy more\b", r"\bdouble down\b", r"\bincreas(?:e|ing) (?:your |our )?(?:position|stake)\b"]),
    ("buy", [r"\b(?:new|newest) (?:stock )?recommendation\b", r"\bnewest (?:stock advisor )?(?:stock )?(?:pick|recommendation)\b", r"\bnew pick\b", r"\bwe(?:'re| are) buying\b", r"\bwe (?:just )?bought\b", r"\bbought\b", r"\bbuy alert\b", r"\bbuy\b"]),
]

_TICKER_RES = [
    # (NASDAQ: AAPL) or NASDAQ: AAPL
    re.compile(r"\(\s*(?:NASDAQ|NYSE|AMEX|NYSEARCA)\s*:\s*([A-Z]{1,5})\s*\)"),
    re.compile(r"\b(?:NASDAQ|NYSE|AMEX|NYSEARCA)\s*:\s*([A-Z]{1,5})\b"),
    # $AAPL
    re.compile(r"\$([A-Z]{1,5})\b"),
    # Apple (AAPL)
    re.compile(r"\b([A-Z][A-Za-z0-9&.,'\- ]{2,60}?)\s*\(\s*([A-Z]{1,5})\s*\)"),
    # AAPL (Apple)  /  AAPL - Apple
    re.compile(r"\b([A-Z]{1,5})\s*(?:\(|-)\s*([A-Z][A-Za-z0-9&.,'\- ]{2,60})"),
    # explicit label
    re.compile(r"\bticker(?:\s+symbol)?\s*[:=]\s*([A-Z]{1,5})\b", re.IGNORECASE),
    # bare uppercase token, lowest confidence (validated by stopwords)
    re.compile(r"\b([A-Z]{2,5})\b"),
]

_SUBJECT_TICKER_RE = re.compile(r"\b([A-Z]{2,5})\b")


@dataclass
class Evidence:
    kind: str
    detail: str

    def as_dict(self) -> dict[str, str]:
        return {"kind": self.kind, "detail": self.detail}


@dataclass
class ParsedRecommendation:
    ticker: str
    action: str
    service: str | None
    company: str | None
    analyst: str | None
    confidence: float
    evidence: list[Evidence] = field(default_factory=list)
    alternatives: list[str] = field(default_factory=list)

    def evidence_dicts(self) -> list[dict[str, str]]:
        return [item.as_dict() for item in self.evidence]


def detect_service(text: str) -> tuple[str | None, Evidence | None]:
    lowered = text.lower()
    for needle, code in SERVICES.items():
        if needle in lowered:
            return code, Evidence("service", f"matched '{needle}'")
    return None, None


def detect_action(text: str) -> tuple[str | None, Evidence | None]:
    lowered = text.lower()
    for action, patterns in _ACTION_PATTERNS:
        for pattern in patterns:
            match = re.search(pattern, lowered)
            if match:
                return action, Evidence("action", f"matched '{match.group(0)}'")
    return None, None


def _valid_ticker(candidate: str) -> bool:
    return (
        candidate.isalpha()
        and 1 <= len(candidate) <= 5
        and candidate.upper() not in TICKER_STOPWORDS
    )


def detect_tickers(text: str, subject: str) -> tuple[list[str], list[Evidence]]:
    """Collect ticker candidates with rough scores; explicit forms win."""
    scores: dict[str, float] = {}
    evidence: list[Evidence] = []

    strong_patterns = len(_TICKER_RES) - 1
    for index, pattern in enumerate(_TICKER_RES):
        weight = 3.0 if index < 2 else (2.0 if index < strong_patterns else 0.5)
        for match in pattern.finditer(text):
            groups = [g for g in match.groups() if g]
            if not groups:
                continue
            # The ticker is the last all-caps short group in the match.
            ticker = next(
                (g for g in reversed(groups) if re.fullmatch(r"[A-Z]{1,5}", g) and _valid_ticker(g)),
                None,
            )
            if not ticker:
                continue
            scores[ticker] = max(scores.get(ticker, 0.0), weight)
            label = match.group(0).strip()
            kind = "ticker" if index < strong_patterns else "ticker-weak"
            if len(evidence) < 8:
                evidence.append(Evidence(kind, f"matched '{label[:60]}'"))

    for match in _SUBJECT_TICKER_RE.finditer(subject):
        candidate = match.group(1)
        if _valid_ticker(candidate):
            scores[candidate] = scores.get(candidate, 0.0) + 1.0

    ordered = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
    return [ticker for ticker, _ in ordered], evidence


def detect_company(text: str, ticker: str) -> str | None:
    exchange = r"(?:(?:NASDAQ|NYSE|AMEX|NYSEARCA)\s*:\s*)?"
    patterns = [
        # Shopify (NYSE: SHOP)  /  Shopify
        # (SHOP)
        re.compile(rf"([A-Z][A-Za-z0-9&.,'\- ]{{2,60}}?)\s*\(\s*{exchange}{re.escape(ticker)}\s*\)"),
        # SHOP (Shopify)  /  SHOP - Shopify
        re.compile(rf"\b{re.escape(ticker)}\s*(?:\(|-)\s*([A-Z][A-Za-z0-9&.,'\- ]{{2,60}})"),
    ]
    for pattern in patterns:
        match = pattern.search(text)
        if match:
            name = re.sub(r"\s+", " ", match.group(1)).strip(" -–—.,")
            if 2 <= len(name) <= 60:
                return name
    return None


def detect_analyst(text: str) -> tuple[str | None, Evidence | None]:
    for name in ANALYSTS:
        if re.search(rf"\b{re.escape(name)}\b", text):
            return name, Evidence("analyst", f"named '{name}'")
    return None, None


def parse_email(subject: str, sender: str, body: str) -> ParsedRecommendation | None:
    """Parse one email into a recommendation, or return None when nothing fits."""
    combined = f"{subject}\n{body}"
    cleaned = strip_urls(combined)
    service, service_ev = detect_service(cleaned)
    action, action_ev = detect_action(cleaned)
    tickers, ticker_ev = detect_tickers(cleaned, subject)
    analyst, analyst_ev = detect_analyst(cleaned)

    # Require an action and at least one ticker: a newsletter without a call is not a recommendation.
    if not action or not tickers:
        return None

    ticker = tickers[0]
    company = detect_company(cleaned, ticker)

    confidence = 0.0
    evidence: list[Evidence] = []
    if action_ev:
        confidence += 0.30
        evidence.append(action_ev)
    if service_ev:
        confidence += 0.15
        evidence.append(service_ev)
    if ticker_ev:
        strong_ticker = any(item.kind == "ticker" for item in ticker_ev)
        confidence += 0.30 if strong_ticker else 0.10
        evidence.extend(ticker_ev[:2])
    if analyst_ev:
        confidence += 0.10
        evidence.append(analyst_ev)
    if company:
        confidence += 0.10
        evidence.append(Evidence("company", f"resolved '{company}'"))
    if re.search(rf"\b{re.escape(ticker)}\b", subject):
        confidence += 0.05
        evidence.append(Evidence("subject", f"ticker appears in the subject: {snippet(subject, ticker, 60)}"))
    confidence = round(min(confidence, 0.99), 2)

    return ParsedRecommendation(
        ticker=ticker,
        action=action,
        service=service,
        company=company,
        analyst=analyst,
        confidence=confidence,
        evidence=evidence,
        alternatives=tickers[1:5],
    )
