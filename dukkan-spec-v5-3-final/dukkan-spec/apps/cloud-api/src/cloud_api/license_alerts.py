"""Licence expiry polling and owner warnings (DEC-124).

The store owns verification and the trial/grace clock (``dukkan_guard``); the
cloud only reads the snapshot and decides whether to speak, like every other
alert. The owner chose: warn 30 days before the licence or trial ends, then at
most once a week while it stays in the window. A lifetime key never warns, and
a licence that has already gone read-only is not "expiring" — the store is
already showing it.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from cloud_api.gateway import GatewayClient
from cloud_api.i18n import t
from cloud_api.models import LicenseAlertState, utcnow
from cloud_api.schemas import GatewayLicense, LicenseAlertOut, LicenseCheckOut
from rules_engine.licensing import should_warn_expiry

OwnerSender = Callable[[str], bool]

_HEADER_KEYS = {
    "trial": "alert.license_trial",
    "grace": "alert.license_grace",
}


def _as_utc(value: datetime) -> datetime:
    """Treat a timestamp read back from SQLite as UTC when it has no zone."""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _expiry(report: GatewayLicense) -> str | None:
    return report.subscription_ends_on or report.trial_ends_on


def build_alert_text(report: GatewayLicense, *, language: str = "ar") -> str:
    """Build the owner warning for one licence snapshot."""
    key = _HEADER_KEYS.get(report.state, "alert.license_expiry")
    text = t(
        key,
        language,
        days=report.days_left if report.days_left is not None else 0,
        date=_expiry(report) or "—",
    )
    if report.customer or report.edition:
        text += t(
            "alert.license_customer",
            language,
            customer=report.customer or "—",
            edition=report.edition or "—",
        )
    return text


def check_license(
    db: Session,
    client: GatewayClient,
    *,
    now: datetime | None = None,
    language: str = "ar",
    send: OwnerSender | None = None,
) -> LicenseCheckOut:
    """Read the store's licence, update the state, and warn when due.

    ``send`` receives one already-translated message and returns whether it
    left. ``last_alerted_at`` is only set on a successful send, so a failed
    message is retried on the next run.
    """
    moment = now or utcnow()
    report = client.license()

    row = db.get(LicenseAlertState, 1)
    if row is None:
        row = LicenseAlertState(id=1)
        db.add(row)

    # A new expiry date means the owner renewed (or a new trial). Start the
    # warning cycle again so the next window is not silenced by the old one.
    expires_on = _expiry(report)
    if row.expires_on != expires_on:
        row.last_alerted_at = None

    row.available = report.available
    row.state = report.state
    row.days_left = report.days_left
    row.expires_on = expires_on
    row.customer = report.customer
    row.edition = report.edition
    row.updated_at = moment

    due = report.available and should_warn_expiry(
        state=report.state,
        days_left=report.days_left,
        lifetime=report.lifetime,
        last_alerted_at=_as_utc(row.last_alerted_at) if row.last_alerted_at else None,
        now=moment,
    )

    alerted = 0
    if due and send is not None and send(build_alert_text(report, language=language)):
        row.last_alerted_at = moment
        alerted = 1
    db.commit()

    return LicenseCheckOut(
        checked_at=moment,
        available=report.available,
        state=report.state,
        days_left=report.days_left,
        alerted=alerted,
    )


def current_license(db: Session) -> LicenseAlertOut:
    """Return the cached licence state for the admin screen."""
    row = db.get(LicenseAlertState, 1)
    if row is None:
        return LicenseAlertOut(
            available=False,
            state="",
            days_left=None,
            expires_on=None,
            customer="",
            edition="",
            last_alerted_at=None,
            updated_at=None,
        )
    return LicenseAlertOut(
        available=row.available,
        state=row.state,
        days_left=row.days_left,
        expires_on=row.expires_on,
        customer=row.customer,
        edition=row.edition,
        last_alerted_at=_as_utc(row.last_alerted_at) if row.last_alerted_at else None,
        updated_at=_as_utc(row.updated_at) if row.updated_at else None,
    )
