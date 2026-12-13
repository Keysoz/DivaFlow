"""Dashboard date ranges, deltas and chart grains (DEC-139).

The DivaFlow Overview asks for one range and shows every KPI and panel against
it. The range, the comparison window and the chart time grain are business
rules, not presentation details: they are resolved here so the API, the JS and
the tests share one definition. Pure Python on purpose (no Frappe import).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

# A dashboard range longer than this is refused instead of scanning years on
# every page load. One year plus a leap day covers every preset.
MAX_RANGE_DAYS = 366

Preset = Literal[
    "today",
    "yesterday",
    "last_7_days",
    "this_month",
    "last_month",
    "this_quarter",
    "custom",
]
ChartInterval = Literal["Daily", "Weekly", "Monthly"]

PRESETS: tuple[Preset, ...] = (
    "today",
    "yesterday",
    "last_7_days",
    "this_month",
    "last_month",
    "this_quarter",
    "custom",
)


class RangeError(ValueError):
    """The requested range cannot be resolved."""


@dataclass(frozen=True)
class DateRange:
    """An inclusive range of calendar dates."""

    start: date
    end: date

    @property
    def days(self) -> int:
        """How many days the range covers, both ends included."""
        return (self.end - self.start).days + 1

    def previous(self) -> DateRange:
        """The range of the same length ending the day before ``start``.

        "Previous equivalent period" is one rule for every preset: the window
        of equal length immediately before this one. It is not the previous
        calendar month, so a custom range compares fairly too.
        """
        previous_end = self.start - timedelta(days=1)
        return DateRange(
            start=previous_end - timedelta(days=self.days - 1),
            end=previous_end,
        )


def _month_start(day: date) -> date:
    return day.replace(day=1)


def _next_month(day: date) -> date:
    if day.month == 12:
        return day.replace(year=day.year + 1, month=1, day=1)
    return day.replace(month=day.month + 1, day=1)


def resolve_range(
    preset: str,
    today: date,
    start: date | None = None,
    end: date | None = None,
) -> DateRange:
    """Resolve a named preset, or validate an explicit ``custom`` range.

    ``custom`` requires both dates; every other preset ignores them. An
    unknown preset is an error rather than a silent fallback to today.
    """
    if preset == "today":
        return DateRange(today, today)
    if preset == "yesterday":
        yesterday = today - timedelta(days=1)
        return DateRange(yesterday, yesterday)
    if preset == "last_7_days":
        return DateRange(today - timedelta(days=6), today)
    if preset == "this_month":
        return DateRange(_month_start(today), today)
    if preset == "last_month":
        first = _month_start(today)
        return DateRange(_month_start(first - timedelta(days=1)), first - timedelta(days=1))
    if preset == "this_quarter":
        first_month = 3 * ((today.month - 1) // 3) + 1
        return DateRange(today.replace(month=first_month, day=1), today)
    if preset == "custom":
        return _custom_range(start, end)
    raise RangeError(f"unknown range preset {preset!r}")


def _custom_range(start: date | None, end: date | None) -> DateRange:
    if start is None or end is None:
        raise RangeError("a custom range needs both a start and an end date")
    if end < start:
        raise RangeError("the end date cannot be before the start date")
    resolved = DateRange(start, end)
    if resolved.days > MAX_RANGE_DAYS:
        raise RangeError(f"the range cannot be longer than {MAX_RANGE_DAYS} days")
    return resolved


def delta_percent(current: Decimal, previous: Decimal) -> Decimal | None:
    """Percentage change against ``previous``, or ``None`` when undefined.

    With no previous value there is no honest percentage: the UI hides the
    badge instead of printing ``+100%``. A zero previous and a zero current are
    both undefined and return ``None``.
    """
    if previous == 0:
        return None
    change = (current - previous) / abs(previous) * 100
    return change.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)


def chart_interval(resolved: DateRange) -> ChartInterval:
    """Pick the time grain a bar chart can label without crowding.

    A month or less reads day by day, a quarter week by week, anything longer
    month by month.
    """
    if resolved.days <= 31:
        return "Daily"
    if resolved.days <= 92:
        return "Weekly"
    return "Monthly"
