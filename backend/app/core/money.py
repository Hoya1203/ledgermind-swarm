"""Decimal-safe money helpers. All persisted amounts are integer minor units."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from app.domain.models import Currency

MINOR_DECIMALS: dict[str, int] = {"KRW": 0, "JPY": 0, "USD": 2, "EUR": 2, "GBP": 2}
SYMBOLS: dict[str, str] = {"₩": "KRW", "원": "KRW", "$": "USD", "€": "EUR", "¥": "JPY", "£": "GBP"}
CURRENCY_CODES = tuple(MINOR_DECIMALS)


def decimals(currency: Currency | str) -> int:
    return MINOR_DECIMALS[currency.value if isinstance(currency, Currency) else currency]


def to_minor(amount: Decimal, currency: Currency | str) -> int:
    scale = Decimal(10) ** decimals(currency)
    return int((amount * scale).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def from_minor(minor: int, currency: Currency | str) -> Decimal:
    return (Decimal(minor) / (Decimal(10) ** decimals(currency))).quantize(
        Decimal("1." + "0" * decimals(currency))
    )


def convert_to_base(minor: int, currency: Currency | str, rate: Decimal) -> int:
    """Convert a minor-unit amount to base-currency minor units (KRW won)."""
    major = from_minor(minor, currency)
    return int((major * rate).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def format_money(minor: int, currency: Currency | str) -> str:
    code = currency.value if isinstance(currency, Currency) else currency
    value = from_minor(minor, code)
    return f"{value:,.{decimals(code)}f} {code}"


def safe_decimal(raw: str) -> Decimal | None:
    cleaned = raw.strip().replace(" ", "").replace("'", "")
    if not cleaned:
        return None
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return None


__all__ = [
    "CURRENCY_CODES",
    "MINOR_DECIMALS",
    "SYMBOLS",
    "convert_to_base",
    "decimals",
    "format_money",
    "from_minor",
    "safe_decimal",
    "to_minor",
]
