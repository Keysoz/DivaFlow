"""DEC-173: pure below-cost comparison (Decimal, per stock unit)."""

from decimal import Decimal

import pytest

from rules_engine import below_cost_excess, is_below_cost


def test_below_cost_when_net_is_under_cost() -> None:
    assert is_below_cost(Decimal("9.99"), Decimal("10"))
    assert below_cost_excess("9.50", "10") == Decimal("0.50")


def test_at_or_above_cost_is_allowed() -> None:
    assert not is_below_cost("10", "10")
    assert not is_below_cost("11", "10")
    assert below_cost_excess("11", "10") == Decimal("0")


def test_unknown_cost_never_blocks() -> None:
    assert not is_below_cost("0", "0")
    assert below_cost_excess("0", "0") == Decimal("0")


def test_negative_rates_are_rejected() -> None:
    with pytest.raises(ValueError):
        is_below_cost("-1", "10")


def test_floats_are_rejected() -> None:
    with pytest.raises(TypeError):
        is_below_cost(9.5, "10")  # type: ignore[arg-type]
