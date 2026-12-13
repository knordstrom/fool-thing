"""Motley Fool email parser.

Deliberately heuristic: the app must work on whatever the subscriber's mailbox
actually contains, and templates change. Every field carries evidence so the
parse report can show *why* a recommendation was extracted.

The parser is a pure function of (subject, sender, body) so it is cheap to test
and cheap to re-run over a whole mailbox.

Precision matters more than recall here. A missed recommendation shows up in the
"no recommendation" list and can be added by hand; a newsletter headline such as
"3 Stocks to Buy in a Recession" turned into a fabricated call silently poisons
every number downstream. So a message needs *recommendation-specific* phrasing
("our newest recommendation", "we're buying", "buy alert"), not merely the word
"buy" next to a ticker.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .text import snippet, strip_urls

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

TICKER_STOPWORDS = {
    "CEO", "CFO", "COO", "CTO", "IPO", "USA", "USD", "ETF", "GDP", "AI", "API",
    "OK", "PS", "PE", "REIT", "NYSE", "NASDAQ", "SEC", "FED", "IRA", "ROI",
    "FAQ", "PDF", "URL", "HTML", "AM", "PM", "EST", "PST", "Q1", "Q2", "Q3", "Q4",
    "EPS", "TTM", "YOY", "FCF", "GAAP", "LLC", "INC", "THE", "AND", "FOR", "YOU",
    "NEW", "NOT", "BUY", "SELL", "HOLD", "ADD", "ALL", "OWN", "TOP", "BEST",
    "FOOL", "MOTLEY", "STOCK", "STOCKS", "ADVISOR", "RECOMMENDATION", "NOW",
    "JUST", "MORE", "WHY", "HOW", "WHAT", "THIS", "THAT", "WITH", "FROM",
    "CLICK", "HERE", "READ", "VIEW", "FREE", "REPORT", "TODAY",
}

# Only these count as an actual call. Each is a phrase a recommendation email
# uses and a newsletter headline generally does not.
_STRONG_ACTIONS: list[tuple[str, list[str]]] = [
    ("sell", [r"\bsell alert\b", r"\btime to sell\b", r"\bwe(?:'re| are) selling\b", r"\bsell(?:ing)? (?:your|all|the) (?:shares|position|stock)\b", r"\bexit (?:the )?position\b"]),
    ("trim", [r"\btrim(?:ming)? (?:our|your|the) (?:position|stake)\b", r"\bsell (?:half|a portion)\b", r"\btake (?:some )?profits\b"]),
    ("add", [r"\badd(?:ing)? to (?:your |the |our |my )?(?:position|stake|shares)\b", r"\bbuy more\b", r"\bdouble down\b", r"\bincreas(?:e|ing) (?:your |our )?(?:position|stake)\b"]),
    ("buy", [
        r"\b(?:new|newest) (?:stock advisor )?(?:stock )?recommendation\b",
        r"\bnewest (?:pick|recommendation)\b",
        r"\bnew pick\b",
        r"\bwe(?:'re| are) buying\b",
        r"\bwe (?:just )?bought\b",
        r"\b(?:just )?bought shares\b",
        r"\bbuy alert\b",
        r"\bour (?:latest|new) (?:pick|recommendation)\b",
    ]),
]

_WEAK_ACTIONS: list[tuple[str, list[str]]] = [
    ("sell", [r"\bsell(?:ing)?\b"]),
    ("buy", [r"\bbuy(?:ing)?\b"]),
]

# A subject that asks rather than states. Recommendation emails do not end in
# a question mark; newsletter teasers do.
_QUESTION_SUBJECT = re.compile(r"\?\s*$")
_SUBJECT_NON_RECOMMENDATION = re.compile(
    "|".join(
        [
            r"\bshould you (?:buy|sell)\b",
            r"\bis [\w.$ -]{1,40} a (?:buy|sell)\b",
            r"\b\d+ (?:stocks?|shares) to (?:buy|own|watch)\b",
            r"\bstocks? to (?:buy|own|watch)\b",
            r"\bbest stocks\b",
            r"\btop stocks\b",
            r"\bcould make you rich\b",
            r"\bwhat to watch\b",
            r"\bwhat to buy\b",
            r"\bweekly news\b",
            r"\btime to sell\b",
        ]
    )
)
# Negated calls inside the body.
_BODY_NEGATION = re.compile(
    "|".join(
        [
            r"\bnot (?:selling|buying)\b",
            r"\bno plans? to (?:sell|buy)\b",
            r"\bdon'?t (?:sell|buy)\b",
            r"\bwon'?t be (?:selling|buying)\b",
        ]
    )
)

_TICKER_RES = [
    re.compile(r"\(\s*(?:NASDAQ|NYSE|AMEX|NYSEARCA)\s*:\s*([A-Z]{1,5})\s*\)"),
    re.compile(r"\b(?:NASDAQ|NYSE|AMEX|NYSEARCA)\s*:\s*([A-Z]{1,5})\b"),
    re.compile(r"\$([A-Z]{1,5})\b"),
    re.compile(r"\b([A-Z][A-Za-z0-9&.,'\- ]{2,60}?)\s*\(\s*([A-Z]{1,5})\s*\)"),
    re.compile(r"\b([A-Z]{1,5})\s*(?:\(|-)\s*([A-Z][A-Za-z0-9&.,'\- ]{2,60})"),
    re.compile(r"\bticker(?:\s+symbol)?\s*[:=]\s*([A-Z]{1,5})\b", re.IGNORECASE),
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


def detect_action(text: str) -> tuple[str | None, Evidence | None, bool]:
    """Return (action, evidence, strong). Strong means recommendation phrasing."""
    lowered = text.lower()
    for action, patterns in _STRONG_ACTIONS:
        for pattern in patterns:
            match = re.search(pattern, lowered)
            if match:
                return action, Evidence("action", f"matched '{match.group(0)}'"), True
    for action, patterns in _WEAK_ACTIONS:
        for pattern in patterns:
            match = re.search(pattern, lowered)
            if match:
                return action, Evidence("action-weak", f"only matched '{match.group(0)}'"), False
    return None, None, False


def _valid_ticker(candidate: str) -> bool:
    return (
        candidate.isalpha()
        and 1 <= len(candidate) <= 5
        and candidate.upper() not in TICKER_STOPWORDS
    )


def detect_tickers(text: str, subject: str) -> tuple[list[str], list[Evidence], bool]:
    """Collect ticker candidates; also report whether any strong form matched."""
    scores: dict[str, float] = {}
    evidence: list[Evidence] = []
    strong_ticker = False

    strong_patterns = len(_TICKER_RES) - 1
    for index, pattern in enumerate(_TICKER_RES):
        weight = 3.0 if index < 2 else (2.0 if index < strong_patterns else 0.5)
        for match in pattern.finditer(text):
            groups = [g for g in match.groups() if g]
            if not groups:
                continue
            ticker = next(
                (g for g in reversed(groups) if re.fullmatch(r"[A-Z]{1,5}", g) and _valid_ticker(g)),
                None,
            )
            if not ticker:
                continue
            scores[ticker] = max(scores.get(ticker, 0.0), weight)
            kind = "ticker" if index < strong_patterns else "ticker-weak"
            if kind == "ticker":
                strong_ticker = True
            if len(evidence) < 8:
                evidence.append(Evidence(kind, f"matched '{match.group(0).strip()[:60]}'"))

    for match in _SUBJECT_TICKER_RE.finditer(subject):
        candidate = match.group(1)
        if _valid_ticker(candidate):
            scores[candidate] = scores.get(candidate, 0.0) + 1.0

    ordered = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
    return [ticker for ticker, _ in ordered], evidence, strong_ticker


def detect_company(text: str, ticker: str) -> str | None:
    exchange = r"(?:(?:NASDAQ|NYSE|AMEX|NYSEARCA)\s*:\s*)?"
    patterns = [
        re.compile(rf"([A-Z][A-Za-z0-9&.,'\- ]{{2,60}}?)\s*\(\s*{exchange}{re.escape(ticker)}\s*\)"),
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


def _rejection_reason(subject: str, body: str) -> str | None:
    """Why this message is not a call, if it is not one."""
    if _QUESTION_SUBJECT.search(subject or ""):
        return "subject is a question"
    if _SUBJECT_NON_RECOMMENDATION.search((subject or "").lower()):
        return "subject is a headline, not a call"
    match = _BODY_NEGATION.search((body or "").lower())
    if match:
        return f"negated call: '{match.group(0)}'"
    return None


def parse_email(subject: str, sender: str, body: str) -> ParsedRecommendation | None:
    """Parse one email into a recommendation, or return None when nothing fits."""
    combined = f"{subject}\n{body}"
    cleaned = strip_urls(combined)
    service, service_ev = detect_service(cleaned)
    action, action_ev, strong_action = detect_action(cleaned)
    tickers, ticker_ev, strong_ticker = detect_tickers(cleaned, subject)
    analyst, analyst_ev = detect_analyst(cleaned)

    if not action or not tickers:
        return None

    # Question subjects, headlines, and negations are never calls, no matter
    # how strong the action phrase inside them looks.
    if _rejection_reason(subject, body):
        return None
    if not strong_action and not strong_ticker:
        return None

    ticker = tickers[0]
    company = detect_company(cleaned, ticker)

    confidence = 0.0
    evidence: list[Evidence] = []
    if action_ev:
        confidence += 0.30 if strong_action else 0.10
        evidence.append(action_ev)
    if service_ev:
        confidence += 0.15
        evidence.append(service_ev)
    if ticker_ev:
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

    # Weak-only parses must still clear a real bar, and never clear a low one.
    if not strong_action and confidence < 0.6:
        return None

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
