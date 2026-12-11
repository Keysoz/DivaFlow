"""Licence expiry warning rules (DEC-124)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from rules_engine.licensing import (
    WARNING_DAYS,
    WARNING_REPEAT_DAYS,
    should_warn_expiry,
)

NOW = datetime(2026, 12, 10, 21, 0, tzinfo=UTC)


def _warn(**overrides: object) -> bool:
    values: dict[str, object] = {
        "state": "active",
        "days_left": 22,
        "lifetime": False,
        "last_alerted_at": None,
        "now": NOW,
    }
    values.update(overrides)
    return should_warn_expiry(**values)  # type: ignore[arg-type]


def test_the_owner_decision_is_thirty_days_weekly() -> None:
    assert WARNING_DAYS == 30
    assert WARNING_REPEAT_DAYS == 7


def test_inside_the_window_the_first_warning_is_due() -> None:
    assert _warn(days_left=22)


def test_exactly_thirty_days_is_still_in_the_window() -> None:
    assert _warn(days_left=30)


def test_thirty_one_days_is_too_early() -> None:
    assert not _warn(days_left=31)


def test_a_lifetime_key_never_warns() -> None:
    assert not _warn(lifetime=True, days_left=0)


def test_a_read_only_licence_is_not_expiring() -> None:
    for state in ("subscription_expired", "trial_expired", "invalid_key", "clock_tamper"):
        assert not _warn(state=state, days_left=0), state


def test_grace_still_warns() -> None:
    assert _warn(state="grace", days_left=9)


def test_the_warning_repeats_after_a_week() -> None:
    six_days = NOW - timedelta(days=6)
    seven_days = NOW - timedelta(days=7)

    assert not _warn(last_alerted_at=six_days)
    assert _warn(last_alerted_at=seven_days)


def test_a_naive_timestamp_is_read_as_utc() -> None:
    naive = NOW.replace(tzinfo=None) - timedelta(days=7)

    assert _warn(last_alerted_at=naive)


def test_no_days_left_means_no_warning() -> None:
    assert not _warn(days_left=None)
