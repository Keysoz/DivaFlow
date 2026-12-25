"""OPS-05: pure count-variance threshold (Decimal, stock UOM)."""

from decimal import Decimal

import pytest

from rules_engine import count_variance, variance_needs_reason


def test_variance_sign() -> None:
    assert count_variance("10", "7") == Decimal("-3")
    assert count_variance("10", "12") == Decimal("2")
    assert count_variance("10", "10") == Decimal("0")


def test_small_variance_needs_no_reason() -> None:
    assert not variance_needs_reason("100", "99")
    assert not variance_needs_reason("100", "101")
    # 5% exactly is allowed; only above the threshold needs a reason.
    assert not variance_needs_reason("100", "105")
    assert not variance_needs_reason("100", "95")


def test_large_variance_needs_reason() -> None:
    assert variance_needs_reason("100", "90")
    assert variance_needs_reason("100", "120")
    assert variance_needs_reason("0", "5")


def test_floats_are_rejected() -> None:
    with pytest.raises(TypeError):
        variance_needs_reason(100.0, "90")  # type: ignore[arg-type]
