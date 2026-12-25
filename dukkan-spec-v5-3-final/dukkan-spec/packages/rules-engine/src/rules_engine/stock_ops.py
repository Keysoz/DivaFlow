"""Stock Ops count variance rules (OPS-05).

Pure Decimal helpers shared by the Desk Ops page preview and the server-side
count endpoint, so the reason threshold cannot drift between UI and server.
Quantities are in the item's stock UOM.
"""

from decimal import Decimal

from rules_engine.values import to_decimal

# A variance needs a written reason when it exceeds BOTH 1 stock unit and
# 5% of the system quantity (DEC-174 default D1; OPS-05).
REASON_MIN_QTY = Decimal("1")
REASON_MIN_PCT = Decimal("5")


def count_variance(
    system_qty: Decimal | int | str,
    counted_qty: Decimal | int | str,
) -> Decimal:
    """Counted minus system, in stock UOM (negative means short)."""
    return to_decimal(counted_qty) - to_decimal(system_qty)


def variance_needs_reason(
    system_qty: Decimal | int | str,
    counted_qty: Decimal | int | str,
    min_qty: Decimal | int | str = REASON_MIN_QTY,
    min_pct: Decimal | int | str = REASON_MIN_PCT,
) -> bool:
    """True when the count differs from the system by more than the threshold."""
    system = to_decimal(system_qty)
    counted = to_decimal(counted_qty)
    diff = abs(counted - system)
    if diff <= to_decimal(min_qty):
        return False
    if system <= 0:
        return True
    return diff * Decimal("100") > system * to_decimal(min_pct)
