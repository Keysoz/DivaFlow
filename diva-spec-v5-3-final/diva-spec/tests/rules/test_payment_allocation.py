"""FIFO party-payment allocation rule (DEC-144)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from rules_engine.payment_allocation import (
    AllocationError,
    PayableInvoice,
    allocate_payment,
)


def _inv(name: str, outstanding: str, posting: date | None = None) -> PayableInvoice:
    return PayableInvoice(name=name, outstanding=Decimal(outstanding), posting_date=posting)


def test_exact_amount_clears_one_invoice() -> None:
    result = allocate_payment(Decimal("100.00"), [_inv("INV-1", "100.00", date(2026, 1, 1))])
    assert [(a.name, a.allocated, a.remaining_after) for a in result.allocations] == [
        ("INV-1", Decimal("100.00"), Decimal("0.00"))
    ]
    assert result.total_allocated == Decimal("100.00")


def test_partial_walks_oldest_first_regardless_of_input_order() -> None:
    invoices = [
        _inv("INV-3", "40.00", date(2026, 3, 1)),
        _inv("INV-1", "30.00", date(2026, 1, 1)),
        _inv("INV-2", "50.00", date(2026, 2, 1)),
    ]
    result = allocate_payment(Decimal("60.00"), invoices)
    assert [(a.name, a.allocated, a.remaining_after) for a in result.allocations] == [
        ("INV-1", Decimal("30.00"), Decimal("0.00")),
        ("INV-2", Decimal("30.00"), Decimal("20.00")),
        ("INV-3", Decimal("0.00"), Decimal("40.00")),
    ]
    assert result.total_outstanding == Decimal("120.00")
    assert result.total_allocated == Decimal("60.00")


def test_full_balance_zeroes_every_invoice() -> None:
    invoices = [_inv("INV-1", "10.00"), _inv("INV-2", "25.50")]
    result = allocate_payment(Decimal("35.50"), invoices)
    assert all(a.remaining_after == 0 for a in result.allocations)


def test_settled_and_credit_invoices_are_skipped() -> None:
    invoices = [_inv("INV-0", "0.00"), _inv("INV-NEG", "-20.00"), _inv("INV-1", "15.00")]
    result = allocate_payment(Decimal("15.00"), invoices)
    assert [a.name for a in result.allocations] == ["INV-1"]
    assert result.total_outstanding == Decimal("15.00")


def test_amount_above_total_raises() -> None:
    with pytest.raises(AllocationError):
        allocate_payment(Decimal("10.01"), [_inv("INV-1", "10.00")])


def test_non_positive_amount_raises() -> None:
    for amount in (Decimal("0"), Decimal("-5.00")):
        with pytest.raises(AllocationError):
            allocate_payment(amount, [_inv("INV-1", "10.00")])


def test_no_invoices_raises() -> None:
    with pytest.raises(AllocationError):
        allocate_payment(Decimal("1.00"), [])


def test_float_amount_is_rejected() -> None:
    with pytest.raises(TypeError):
        allocate_payment(1.0, [_inv("INV-1", "10.00")])  # type: ignore[arg-type]


def test_cent_level_rounding_stays_exact() -> None:
    invoices = [_inv("INV-1", "0.01"), _inv("INV-2", "0.01"), _inv("INV-3", "0.01")]
    result = allocate_payment(Decimal("0.02"), invoices)
    assert sum(a.allocated for a in result.allocations) == Decimal("0.02")
    assert result.total_allocated == Decimal("0.02")


def test_same_date_tie_breaks_by_name_and_undated_sorts_last() -> None:
    invoices = [
        _inv("INV-B", "10.00", date(2026, 1, 1)),
        _inv("INV-Z", "10.00"),
        _inv("INV-A", "10.00", date(2026, 1, 1)),
    ]
    result = allocate_payment(Decimal("25.00"), invoices)
    assert [a.name for a in result.allocations] == ["INV-A", "INV-B", "INV-Z"]


def test_duplicate_invoice_names_raise() -> None:
    with pytest.raises(AllocationError):
        allocate_payment(Decimal("5.00"), [_inv("INV-1", "10.00"), _inv("INV-1", "10.00")])


def test_payment_balance_signs_for_customer_and_supplier() -> None:
    from rules_engine import payment_balance

    assert payment_balance("500", "200", "Customer", "Receive") == (
        __import__("decimal").Decimal("500.00"),
        __import__("decimal").Decimal("300.00"),
    )
    assert payment_balance("500", "200", "Supplier", "Pay") == (
        __import__("decimal").Decimal("500.00"),
        __import__("decimal").Decimal("300.00"),
    )
    # Customer refund (Pay) and supplier refund (Receive) increase the balance.
    assert payment_balance("500", "100", "Customer", "Pay")[1] == __import__("decimal").Decimal(
        "600.00"
    )
    assert payment_balance("500", "100", "Supplier", "Receive")[1] == __import__("decimal").Decimal(
        "600.00"
    )
