"""Text normalisation primitives used by the parser agent.

Everything here is pure and deterministic: identical bytes in, identical
objects out. That property is what makes the pipeline replayable during an
audit and lets the browser engine mirror it exactly.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from app.domain.models import Currency
from app.domain.policy import Policy

LEGAL_SUFFIXES = {
    "gmbh", "mbh", "ag", "ltd", "limited", "inc", "incorporated", "llc", "llp",
    "co", "corp", "corporation", "plc", "bv", "nv", "sa", "sas", "sarl", "srl",
    "spa", "kk", "ou", "oy", "ab", "as", "pte", "pty", "kg", "se",
}

CATEGORY_KEYWORDS: list[tuple[str, tuple[str, ...]]] = [
    ("freight", ("freight", "shipping", "logistics", "carrier", "haulage", "container")),
    ("software", ("saas", "software", "cloud", "license", "licence", "subscription", "hosting")),
    ("utilities", ("energy", "power", "electricity", "gas", "utility")),
    ("materials", ("metals", "steel", "aluminium", "aluminum", "copper", "raw material")),
    ("professional_services", ("consult", "analytics", "advisory", "audit fee", "legal")),
    ("payroll", ("payroll", "salary", "wages", "benefits")),
    ("tax", ("vat", "tax", "duty", "withholding")),
    ("refund", ("refund", "credit note", "reimbursement", "rebate")),
]

MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12,
}

CURRENCY_ALIASES = {
    "KRW": "KRW", "WON": "KRW", "₩": "KRW", "원": "KRW",
    "USD": "USD", "US$": "USD", "$": "USD", "DOLLAR": "USD", "DOLLARS": "USD",
    "EUR": "EUR", "€": "EUR", "EURO": "EUR", "EUROS": "EUR",
    "JPY": "JPY", "¥": "JPY", "YEN": "JPY", "엔": "JPY",
    "GBP": "GBP", "£": "GBP", "POUND": "GBP", "STERLING": "GBP",
}


def fold(text: str) -> str:
    """Unicode-fold and collapse whitespace. Keeps case."""
    normalized = unicodedata.normalize("NFKC", text)
    return re.sub(r"\s+", " ", normalized).strip()


def normalize_counterparty(name: str) -> str:
    raw = fold(name).lower()
    raw = raw.replace("&", " and ")
    # "K.K." / "Co.," style abbreviations: drop dots between letters first so
    # they collapse to a single token ("kk") instead of two ("k k").
    raw = re.sub(r"(?<=[a-z])\.(?=[a-z])", "", raw)
    raw = re.sub(r"[^\w\s\-\.]", " ", raw, flags=re.UNICODE)
    raw = raw.replace(".", " ")
    tokens = [t for t in re.split(r"\s+", raw) if t]
    tokens = [t for t in tokens if t not in LEGAL_SUFFIXES and t not in {"the", "and"}]
    cleaned = " ".join(tokens).strip()
    return cleaned or fold(name).lower()


def match_entity(key: str, policy: Policy) -> tuple[str | None, float]:
    """Resolve a normalised counterparty key to a registry entity.

    Returns (entity_id | None, match_score). Exact key match wins; otherwise a
    token-set similarity of >= 0.94 is accepted, which tolerates punctuation
    and suffix noise without merging genuinely different legal entities.
    """
    key = normalize_counterparty(key)
    registry = {normalize_counterparty(k): v for k, v in policy.entity_registry.items()}
    if not registry:
        return None, 0.0
    if key in registry:
        return registry[key].get("entity_id"), 1.0
    from difflib import SequenceMatcher

    best_key, best_score = None, 0.0
    key_tokens = set(key.split())
    for candidate in registry:
        cand_tokens = set(candidate.split())
        if not key_tokens or not cand_tokens:
            continue
        jaccard = len(key_tokens & cand_tokens) / len(key_tokens | cand_tokens)
        ratio = SequenceMatcher(None, key, candidate).ratio()
        score = 0.6 * ratio + 0.4 * jaccard
        if score > best_score:
            best_key, best_score = candidate, score
    if best_key and best_score >= 0.94:
        return registry[best_key].get("entity_id"), round(best_score, 3)
    return None, round(best_score, 3)


def parse_currency(text: str) -> tuple[str | None, str]:
    upper = fold(text).upper()
    for alias in sorted(CURRENCY_ALIASES, key=len, reverse=True):
        if alias in upper:
            return CURRENCY_ALIASES[alias], alias
    for code in ("KRW", "USD", "EUR", "JPY", "GBP"):
        if re.search(rf"\b{code}\b", upper):
            return code, code
    return None, ""


def parse_amount(text: str) -> tuple[Decimal | None, bool]:
    """Parse a monetary string. Second value flags a locale ambiguity."""
    raw = fold(text)
    raw = raw.replace("\u00a0", " ")
    raw = re.sub(r"(?i)\b(krw|usd|eur|jpy|gbp)\b", "", raw).strip()
    raw = raw.replace("₩", "").replace("$", "").replace("€", "").replace("¥", "").replace("£", "")
    raw = raw.replace("원", "").strip()
    match = re.search(r"-?\d[\d.,' ]*\d|-?\d", raw)
    if not match:
        return None, False
    token = match.group(0).replace(" ", "").replace("'", "")
    has_comma, has_dot = "," in token, "." in token
    ambiguous = False
    if has_comma and has_dot:
        if token.rfind(",") > token.rfind("."):
            token = token.replace(".", "").replace(",", ".")  # 12.480,00
            ambiguous = True
        else:
            token = token.replace(",", "")  # 12,480.00
    elif has_comma:
        parts = token.split(",")
        if len(parts) == 2 and len(parts[1]) == 2:
            token = token.replace(",", ".")  # 12,48 -> decimal comma
            ambiguous = True
        else:
            token = token.replace(",", "")
    elif has_dot:
        parts = token.split(".")
        if len(parts) > 2:
            token = token.replace(".", "")  # 1.234.567
            ambiguous = True
    try:
        value = Decimal(token)
    except InvalidOperation:
        return None, ambiguous
    return value, ambiguous


def parse_date(text: str, default: date) -> tuple[date, bool]:
    """Parse the date formats a treasury inbox actually receives.

    Returns (date, ambiguous). Ambiguous slash dates still resolve (day-first is
    the European default here) but shave parser confidence.
    """
    raw = fold(text)
    iso = re.search(r"\b(20\d{2})-(\d{1,2})-(\d{1,2})\b", raw)
    if iso:
        return date(int(iso.group(1)), int(iso.group(2)), int(iso.group(3))), False
    dotted = re.search(r"\b(20\d{2})\.(\d{1,2})\.(\d{1,2})\b", raw)
    if dotted:
        return date(int(dotted.group(1)), int(dotted.group(2)), int(dotted.group(3))), False
    named = re.search(r"\b(\d{1,2})?\s*([A-Za-z]{3,9})\.?\s*(\d{1,2})?,?\s*(20\d{2})\b", raw)
    if named and named.group(2).lower()[:3] in MONTHS:
        month = MONTHS[named.group(2).lower()[:3]]
        if named.group(1):
            day = int(named.group(1))
        elif named.group(3):
            day = int(named.group(3))
        else:
            day = 1
        try:
            return date(int(named.group(4)), month, day), False
        except ValueError:
            pass
    slash = re.search(r"\b(\d{1,2})/(\d{1,2})/(20\d{2})\b", raw)
    if slash:
        a, b, year = int(slash.group(1)), int(slash.group(2)), int(slash.group(3))
        if a > 12 >= b:
            return date(year, b, a), False
        if b > 12 >= a:
            return date(year, a, b), False
        return date(year, b, a), True  # day-first default, flagged
    return default, True


def guess_category(text: str) -> str:
    blob = fold(text).lower()
    for category, words in CATEGORY_KEYWORDS:
        if any(w in blob for w in words):
            return category
    return "general"


def detect_format(body: str) -> str:
    stripped = body.strip()
    if stripped.startswith("{") or stripped.startswith("["):
        return "json"
    lines = [ln for ln in stripped.splitlines() if ln.strip()]
    if not lines:
        return "empty"
    pipe_lines = sum(1 for ln in lines if ln.count("|") >= 3)
    if pipe_lines >= 2 or (len(lines) == 1 and lines[0].count("|") >= 3):
        return "pipe"
    header = lines[0].lower()
    if "," in lines[0] and any(k in header for k in ("amount", "vendor", "date", "invoice")):
        return "csv"
    return "keyvalue"


def split_documents(raw: str) -> list[str]:
    """Split a batch into documents on explicit separators only.

    We never split on blank lines: a key/value invoice block legitimately
    contains them. ``---`` / ``===`` / a lone ``# doc`` marker are explicit.
    """
    if "---" not in raw and "===" not in raw:
        return [raw.strip()] if raw.strip() else []
    parts = re.split(r"^\s*(?:-{3,}|={3,})\s*$", raw, flags=re.MULTILINE)
    return [p.strip() for p in parts if p.strip()]


def parse_timestamp(text: str) -> datetime | None:
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


__all__ = [
    "CURRENCY_ALIASES",
    "LEGAL_SUFFIXES",
    "detect_format",
    "fold",
    "guess_category",
    "match_entity",
    "normalize_counterparty",
    "parse_amount",
    "parse_currency",
    "parse_date",
    "parse_timestamp",
    "split_documents",
    "Currency",
]
