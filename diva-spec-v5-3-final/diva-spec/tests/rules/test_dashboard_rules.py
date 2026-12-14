"""DivaFlow Overview range and delta rules (DEC-139)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from rules_engine.dashboard import (
    MAX_RANGE_DAYS,
    DateRange,
    RangeError,
    chart_interval,
    delta_percent,
    resolve_range,
)

TODAY = date(2026, 12, 14)


def test_today_is_a_single_day() -> None:
    resolved = resolve_range("today", TODAY)
    assert resolved == DateRange(TODAY, TODAY)
    assert resolved.days == 1


def test_yesterday_is_a_single_day_before_today() -> None:
    assert resolve_range("yesterday", TODAY) == DateRange(date(2026, 12, 13), date(2026, 12, 13))


def test_last_seven_days_includes_today() -> None:
    resolved = resolve_range("last_7_days", TODAY)
    assert resolved == DateRange(date(2026, 12, 8), TODAY)
    assert resolved.days == 7


def test_this_month_starts_on_the_first() -> None:
    assert resolve_range("this_month", TODAY) == DateRange(date(2026, 12, 1), TODAY)


def test_last_month_is_the_whole_previous_calendar_month() -> None:
    assert resolve_range("last_month", TODAY) == DateRange(date(2026, 11, 1), date(2026, 11, 30))


def test_last_month_crosses_a_year_boundary() -> None:
    assert resolve_range("last_month", date(2027, 1, 5)) == DateRange(
        date(2026, 12, 1), date(2026, 12, 31)
    )


def test_this_quarter_starts_on_the_quarter_month() -> None:
    assert resolve_range("this_quarter", TODAY) == DateRange(date(2026, 10, 1), TODAY)
    assert resolve_range("this_quarter", date(2026, 2, 3)) == DateRange(
        date(2026, 1, 1), date(2026, 2, 3)
    )


def test_a_custom_range_is_validated() -> None:
    resolved = resolve_range("custom", TODAY, date(2026, 1, 1), date(2026, 1, 31))
    assert resolved == DateRange(date(2026, 1, 1), date(2026, 1, 31))
    with pytest.raises(RangeError):
        resolve_range("custom", TODAY, date(2026, 2, 1), date(2026, 1, 1))
    with pytest.raises(RangeError):
        resolve_range("custom", TODAY, date(2025, 1, 1), TODAY)
    with pytest.raises(RangeError):
        resolve_range("custom", TODAY, None, TODAY)


def test_the_maximum_range_is_one_year_and_a_day() -> None:
    assert MAX_RANGE_DAYS == 366
    assert resolve_range("custom", TODAY, date(2025, 12, 14), TODAY).days == MAX_RANGE_DAYS


def test_an_unknown_preset_is_an_error() -> None:
    with pytest.raises(RangeError):
        resolve_range("fortnight", TODAY)


def test_previous_window_has_the_same_length_and_touches_the_start() -> None:
    resolved = DateRange(date(2026, 12, 1), date(2026, 12, 14))
    previous = resolved.previous()
    assert previous.end == date(2026, 11, 30)
    assert previous.days == resolved.days == 14
    assert previous.start == date(2026, 11, 17)


def test_previous_window_of_a_single_day_is_yesterday() -> None:
    assert DateRange(TODAY, TODAY).previous() == DateRange(date(2026, 12, 13), date(2026, 12, 13))


def test_delta_percent_rounds_to_one_decimal() -> None:
    assert delta_percent(Decimal("100"), Decimal("80")) == Decimal("25.0")
    assert delta_percent(Decimal("80"), Decimal("100")) == Decimal("-20.0")
    assert delta_percent(Decimal("10"), Decimal("0")) is None


def test_delta_against_a_negative_previous_uses_the_absolute_value() -> None:
    assert delta_percent(Decimal("50"), Decimal("-100")) == Decimal("150.0")


def test_chart_interval_follows_the_range_length() -> None:
    assert chart_interval(DateRange(date(2026, 12, 1), date(2026, 12, 31))) == "Daily"
    assert chart_interval(DateRange(date(2026, 1, 1), date(2026, 3, 31))) == "Weekly"
    assert chart_interval(DateRange(date(2026, 1, 1), date(2026, 12, 31))) == "Monthly"
