"""Large-document alerts (owner request, 2026-12-09).

The owner wants to hear when a single customer receipt crosses 50,000. The rule
is deliberately small and shared, like every other business rule: the store
reads ERPNext and the cloud decides whether to speak.

Amounts are ERPNext ``base_grand_total`` values in the company currency, kept as
``Decimal`` and compared with a ``Decimal`` threshold. "Exceeds" is strict, so an
invoice of exactly 50,000.00 does not alert. A threshold of zero (or ``None``)
disables that document type instead of alerting on every row.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

DEFAULT_LARGE_SALE_THRESHOLD = Decimal("50000")
# Purchase Receipt is wired but off by default until the owner asks for it.
DEFAULT_LARGE_PURCHASE_THRESHOLD: Decimal | None = None


class ThresholdError(ValueError):
    """A configured threshold is not a usable amount."""


def parse_threshold(raw: str | int | Decimal | None) -> Decimal | None:
    """Read a configured threshold; blank or zero means disabled.

    The store's environment carries these as strings, so an unparsable value is
    an error rather than a silent default: alerting on the wrong number is worse
    than refusing to start.
    """
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        value = Decimal(text)
    except InvalidOperation as exc:
        raise ThresholdError(f"{text!r} is not an amount") from exc
    if not value.is_finite():
        raise ThresholdError(f"{text!r} is not a finite amount")
    if value < 0:
        raise ThresholdError("a threshold cannot be negative")
    return value if value > 0 else None


def exceeds(total: Decimal, threshold: Decimal) -> bool:
    """Whether one document crosses the threshold (strictly)."""
    return total > threshold


def normalise(total: object) -> Decimal:
    """Convert an ERPNext amount to ``Decimal`` without floating point drift."""
    if isinstance(total, Decimal):
        return total
    if isinstance(total, float):
        # A float arrives only from JSON; its shortest repr is exact enough for
        # a comparison and avoids ``Decimal(float)`` binary noise.
        return Decimal(repr(total))
    return Decimal(str(total or 0))
