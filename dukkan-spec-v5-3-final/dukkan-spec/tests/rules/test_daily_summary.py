"""Daily summary numbers and the Cairo trading date (DEC-126)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from rules_engine.daily_summary import (
    DailySummaryError,
    business_date,
    summarise_day,
)

NOW = datetime(2026, 12, 10, 19, 0, tzinfo=UTC)  # 21:00 in Cairo


def test_the_trading_day_is_the_cairo_day_not_the_utc_day() -> None:
    late = datetime(2026, 12, 10, 22, 30, tzinfo=UTC)  # 00:30 Cairo on the 11th

    assert business_date(late).isoformat() == "2026-12-11"
    assert business_date(NOW).isoformat() == "2026-12-10"


def test_a_naive_moment_is_refused() -> None:
    with pytest.raises(DailySummaryError):
        business_date(datetime(2026, 12, 10, 21, 0))


def test_sales_are_net_of_returns() -> None:
    invoices = [
        {"base_grand_total": "1000.00", "is_return": 0},
        {"base_grand_total": "250.50", "is_return": 0},
        {"base_grand_total": "100.00", "is_return": 1},
    ]

    totals = summarise_day(invoices, [])

    assert totals.sales_total == Decimal("1150.50")
    assert totals.invoice_count == 2
    assert totals.return_count == 1
    assert totals.return_total == Decimal("100.00")


def test_cash_is_received_minus_refunds() -> None:
    payments = [
        {"payment_type": "Receive", "base_paid_amount": "500.00"},
        {"payment_type": "Receive", "base_paid_amount": "125.25"},
        {"payment_type": "Pay", "base_paid_amount": "50.00"},
    ]

    totals = summarise_day([], payments)

    assert totals.cash_collected == Decimal("575.25")


def test_an_empty_day_is_zero_not_missing() -> None:
    totals = summarise_day([], [])

    assert totals.sales_total == Decimal("0")
    assert totals.invoice_count == 0
    assert totals.cash_collected == Decimal("0")


def test_a_boolean_string_return_is_understood() -> None:
    totals = summarise_day([{"base_grand_total": "10", "is_return": "true"}], [])

    assert totals.return_count == 1
    assert totals.sales_total == Decimal("-10")


def test_an_unknown_amount_is_refused_not_treated_as_zero() -> None:
    with pytest.raises(DailySummaryError):
        summarise_day([{"base_grand_total": "twelve"}], [])


def test_an_unknown_payment_type_is_refused() -> None:
    with pytest.raises(DailySummaryError):
        summarise_day([], [{"payment_type": "Internal Transfer", "base_paid_amount": "5"}])


def test_the_summary_is_not_due_before_21_cairo() -> None:
    from rules_engine.daily_summary import summary_due

    assert not summary_due(now=datetime(2026, 12, 10, 18, 59, tzinfo=UTC), last_sent_date=None)
    assert summary_due(now=datetime(2026, 12, 10, 19, 0, tzinfo=UTC), last_sent_date=None)


def test_the_summary_is_sent_once_per_trading_date() -> None:
    from datetime import date

    from rules_engine.daily_summary import summary_due

    moment = datetime(2026, 12, 10, 19, 0, tzinfo=UTC)
    assert not summary_due(now=moment, last_sent_date=date(2026, 12, 10))
    assert summary_due(now=moment, last_sent_date=date(2026, 12, 9))


def test_an_impossible_summary_hour_is_refused() -> None:
    from rules_engine.daily_summary import summary_due

    with pytest.raises(DailySummaryError):
        summary_due(now=NOW, last_sent_date=None, hour=24)
