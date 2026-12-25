"""Dukkan clock helpers: UTC storage, Africa/Cairo business time.

Every component stores instants in UTC (database columns, API machine
timestamps, backup manifests) and converts to Africa/Cairo for business
dates, schedules, reports and user-facing display. One constant and one set
of tiny converters keep that policy consistent across the store, the local
API, the cloud API and the host backup scripts.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

BUSINESS_TIMEZONE = "Africa/Cairo"
CAIRO = ZoneInfo(BUSINESS_TIMEZONE)


def now_utc() -> datetime:
    """Current instant as a timezone-aware UTC datetime."""
    return datetime.now(UTC)


def to_cairo(moment: datetime) -> datetime:
    """Convert an aware datetime to Africa/Cairo (naive input is treated as UTC)."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(CAIRO)


def cairo_now() -> datetime:
    """Current Africa/Cairo wall clock (timezone-aware)."""
    return to_cairo(now_utc())


def cairo_date(moment: datetime | None = None) -> date:
    """Business date in Africa/Cairo for an instant (defaults to now)."""
    return to_cairo(moment or now_utc()).date()


def cairo_today(moment: datetime | None = None) -> str:
    """Business date in Africa/Cairo as ISO ``YYYY-MM-DD``."""
    return cairo_date(moment).isoformat()


def parse_utc(value: object) -> datetime | None:
    """Parse an ISO-8601 string (or datetime) into an aware UTC datetime.

    Naive input is treated as UTC, never as host-local time. Returns None on
    empty or unparseable input so callers can decide whether to alert.
    """
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def format_cairo(value: object, fmt: str = "%Y-%m-%d %H:%M") -> str:
    """Format an instant in Africa/Cairo; empty string when unparseable."""
    parsed = parse_utc(value)
    if parsed is None:
        return ""
    return to_cairo(parsed).strftime(fmt)
