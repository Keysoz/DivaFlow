"""Below-cost selling guard (DEC-173).

Pure comparison in Decimal: a line is below cost when its effective net
selling rate (per stock unit) is strictly below the configured cost rate
(per stock unit). A zero/missing cost never blocks: callers pass the best
positive configured cost they found, or ``0`` when none exists.
"""

from decimal import Decimal

from rules_engine.values import to_decimal


def is_below_cost(
    net_rate_per_stock_unit: Decimal | int | str,
    cost_rate_per_stock_unit: Decimal | int | str,
) -> bool:
    """True when selling below the configured cost (both rates in stock UOM)."""
    net = to_decimal(net_rate_per_stock_unit)
    cost = to_decimal(cost_rate_per_stock_unit)
    if net < 0 or cost < 0:
        raise ValueError("rates cannot be negative")
    return cost > 0 and net < cost


def below_cost_excess(
    net_rate_per_stock_unit: Decimal | int | str,
    cost_rate_per_stock_unit: Decimal | int | str,
) -> Decimal:
    """Shortfall per stock unit (``0`` when at/above cost or cost unknown)."""
    net = to_decimal(net_rate_per_stock_unit)
    cost = to_decimal(cost_rate_per_stock_unit)
    if cost <= 0 or net >= cost:
        return Decimal("0")
    return cost - net
