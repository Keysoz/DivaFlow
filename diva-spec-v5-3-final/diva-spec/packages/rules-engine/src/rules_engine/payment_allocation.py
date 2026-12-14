"""FIFO allocation of a party payment across outstanding invoices (DEC-144).

Pure rule, no ERPNext access: the caller passes the party's submitted,
unpaid invoices (positive outstanding only counts) and the amount the user
entered, and gets the allocation ladder back. Oldest invoice first
(posting date, then name as the deterministic tie-break), so paying part of
a balance always clears the oldest debts before touching newer ones.

Money is Decimal quantized to two places. Every allocated row is at most
that invoice's outstanding, and the allocations sum exactly to the amount;
an amount above the total outstanding, or not positive, raises instead of
silently leaving an unallocated remainder (the Desk blocks overpayment).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from rules_engine.values import quantize_money, to_decimal


class AllocationError(ValueError):
    """The amount cannot be allocated (non-positive, or above the balance)."""


@dataclass(frozen=True)
class PayableInvoice:
    """One invoice as the rule sees it; ``outstanding`` in company currency."""

    name: str
    outstanding: Decimal
    posting_date: date | None = None
    due_date: date | None = None


@dataclass(frozen=True)
class InvoiceAllocation:
    name: str
    outstanding: Decimal
    allocated: Decimal
    remaining_after: Decimal


@dataclass(frozen=True)
class AllocationResult:
    allocations: tuple[InvoiceAllocation, ...]
    total_outstanding: Decimal
    total_allocated: Decimal


def _money(value: Decimal | int | str) -> Decimal:
    return quantize_money(to_decimal(value))


def total_outstanding(invoices: Iterable[PayableInvoice]) -> Decimal:
    """Sum of the positive outstanding amounts, quantized to money."""
    seen: set[str] = set()
    total = Decimal("0.00")
    for invoice in invoices:
        if not invoice.name or not invoice.name.strip():
            raise AllocationError("every invoice needs a name")
        if invoice.name in seen:
            raise AllocationError(f"duplicate invoice {invoice.name!r}")
        seen.add(invoice.name)
        amount = _money(invoice.outstanding)
        if amount > 0:
            total += amount
    return total


def allocate_payment(
    amount: Decimal | int | str,
    invoices: Iterable[PayableInvoice],
) -> AllocationResult:
    """Walk the amount down the invoices, oldest first, until it runs out.

    Invoices with nothing outstanding are skipped. An undated invoice sorts
    after every dated one. Raises :class:`AllocationError` when the amount
    is not positive or exceeds the positive outstanding total.
    """
    remaining = _money(amount)
    if remaining <= 0:
        raise AllocationError("the amount to pay must be positive")

    candidates: list[PayableInvoice] = []
    seen: set[str] = set()
    for invoice in invoices:
        if not invoice.name or not invoice.name.strip():
            raise AllocationError("every invoice needs a name")
        if invoice.name in seen:
            raise AllocationError(f"duplicate invoice {invoice.name!r}")
        seen.add(invoice.name)
        outstanding = _money(invoice.outstanding)
        if outstanding > 0:
            candidates.append(
                PayableInvoice(
                    name=invoice.name,
                    outstanding=outstanding,
                    posting_date=invoice.posting_date,
                    due_date=invoice.due_date,
                )
            )

    candidates.sort(
        key=lambda inv: (inv.posting_date is None, inv.posting_date or date.min, inv.name)
    )
    total = sum((inv.outstanding for inv in candidates), Decimal("0.00"))
    if remaining > total:
        raise AllocationError(
            f"amount {remaining} exceeds the outstanding total {total}"
        )

    allocations: list[InvoiceAllocation] = []
    allocated_total = Decimal("0.00")
    for invoice in candidates:
        if remaining <= 0:
            allocations.append(
                InvoiceAllocation(
                    name=invoice.name,
                    outstanding=invoice.outstanding,
                    allocated=Decimal("0.00"),
                    remaining_after=invoice.outstanding,
                )
            )
            continue
        allocated = min(remaining, invoice.outstanding)
        remaining -= allocated
        allocated_total += allocated
        allocations.append(
            InvoiceAllocation(
                name=invoice.name,
                outstanding=invoice.outstanding,
                allocated=allocated,
                remaining_after=invoice.outstanding - allocated,
            )
        )

    return AllocationResult(
        allocations=tuple(allocations),
        total_outstanding=total,
        total_allocated=allocated_total,
    )
