"""The 21:00 daily summary numbers (DEC-126).

The owner asked for four numbers at the end of the trading day: today's sales
total, the invoice count, the cash collected, and how many items are low or out.
The store computes them, the cloud speaks. This module is the pure part so the
cloud never re-adds money in floating point and the store never invents a rule.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from rules_engine.clock import BUSINESS_TIMEZONE


class DailySummaryError(ValueError):
    """A row cannot be summarised without guessing its amount."""


def _money(value: object) -> Decimal:
    if value is None or value == "":
        return Decimal("0")
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise DailySummaryError(f"not a money value: {value!r}") from exc


def _is_return(row: Mapping[str, object]) -> bool:
    value = row.get("is_return")
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes"}
    return bool(value)


def business_date(now: datetime, timezone: str = BUSINESS_TIMEZONE) -> date:
    """The trading date in the store's own timezone, never the UTC date.

    A sale at 23:30 Cairo is still that day, even though it is already the next
    day in UTC.
    """
    if now.tzinfo is None:
        raise DailySummaryError("business_date needs a timezone-aware moment")
    return now.astimezone(ZoneInfo(timezone)).date()


@dataclass(frozen=True)
class DayTotals:
    """The money side of one trading day, in company currency."""

    sales_total: Decimal
    invoice_count: int
    return_count: int
    return_total: Decimal
    cash_collected: Decimal


def summarise_day(
    invoices: Iterable[Mapping[str, object]],
    payments: Iterable[Mapping[str, object]],
) -> DayTotals:
    """Add up one day of submitted invoices and customer payments.

    ``sales_total`` is net of credit notes: returns are counted separately and
    subtracted. ``cash_collected`` is customer money received minus customer
    refunds, so a day of refunds does not look like income. Amounts are in
    company currency because the caller asks ERPNext for ``base_*`` fields.
    """
    sales = Decimal("0")
    returns = Decimal("0")
    invoices_count = 0
    returns_count = 0
    for row in invoices:
        amount = _money(row.get("base_grand_total"))
        if _is_return(row):
            returns += amount
            returns_count += 1
        else:
            sales += amount
            invoices_count += 1

    cash = Decimal("0")
    for row in payments:
        amount = _money(row.get("base_paid_amount"))
        kind = str(row.get("payment_type") or "").strip()
        if kind == "Receive":
            cash += amount
        elif kind == "Pay":
            cash -= amount
        else:
            raise DailySummaryError(f"unknown customer payment type: {kind!r}")

    return DayTotals(
        sales_total=sales - returns,
        invoice_count=invoices_count,
        return_count=returns_count,
        return_total=returns,
        cash_collected=cash,
    )


def summary_due(
    *,
    now: datetime,
    last_sent_date: date | None,
    hour: int = 21,
    timezone: str = BUSINESS_TIMEZONE,
) -> bool:
    """Whether the 21:00 summary should be sent now (DEC-126).

    The hour is the **store's** hour, not UTC. The summary is sent once per
    trading date: a restart after 21:00 does not repeat it, and a restart before
    21:00 does not send yesterday's numbers.
    """
    if hour < 0 or hour > 23:
        raise DailySummaryError("the summary hour must be between 0 and 23")
    local = now.astimezone(ZoneInfo(timezone))
    if local.hour < hour:
        return False
    return last_sent_date != local.date()
