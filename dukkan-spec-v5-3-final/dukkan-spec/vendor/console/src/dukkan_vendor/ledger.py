"""License lifecycle for the vendor console (VEN-01).

Signing and payload shaping go through :mod:`licensing_signer`, which is the
same code path as ``scripts/dukkan-license.py``. This module adds the ledger:
serial license IDs, renewal dates, supersede chains and audit events.
"""

from __future__ import annotations

import calendar
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dukkan_vendor import keys
from dukkan_vendor.models import Customer, Event, Installation, License, utcnow
from licensing_signer import SignerError, sign_payload, verify_key
from rules_engine import licensing as rules


class LedgerError(Exception):
    """A user-facing ledger error; the message is safe to show."""


def add_years(value: date, years: int = 1) -> date:
    """Add whole years, clamping 29 February to 28 February."""
    try:
        return value.replace(year=value.year + years)
    except ValueError:
        return value.replace(year=value.year + years, day=28)


def default_until(today: date, current_until: date | None) -> date:
    """The next term end: extend an active term, else one year from today."""
    if current_until is not None and current_until >= today:
        return add_years(current_until)
    return add_years(today)


def parse_date(value: str, field: str) -> date:
    try:
        return date.fromisoformat(value.strip())
    except (AttributeError, ValueError) as exc:
        raise LedgerError(f"{field} must be a date like 2027-12-04.") from exc


def parse_optional_int(value: str, field: str) -> int | None:
    text = (value or "").strip()
    if not text:
        return None
    try:
        number = int(text)
    except ValueError as exc:
        raise LedgerError(f"{field} must be a whole number.") from exc
    if number < 0:
        raise LedgerError(f"{field} cannot be negative.")
    return number


def parse_amount_to_minor(value: str) -> int:
    """Parse an EGP amount such as ``1250.00`` into integer piastres."""
    try:
        amount = Decimal((value or "").strip().replace(",", ""))
    except InvalidOperation as exc:
        raise LedgerError("Amount must be a number, for example 1250.00.") from exc
    if amount <= 0:
        raise LedgerError("Amount must be greater than zero.")
    exponent = amount.as_tuple().exponent
    if isinstance(exponent, int) and exponent < -2:
        raise LedgerError("Amount cannot have more than two decimal places.")
    return int((amount * 100).to_integral_value())


def format_egp(minor: int) -> str:
    return f"{Decimal(minor) / 100:,.2f}"


def mask_key(key_text: str) -> str:
    if len(key_text) <= 28:
        return key_text[:4] + "…" + key_text[-4:]
    return key_text[:12] + "…" + key_text[-6:]


def next_license_id(session: Session, prefix: str, year: int) -> str:
    like = f"{prefix}-{year}-%"
    existing = session.scalars(
        select(License.license_id).where(License.license_id.like(like))
    ).all()
    highest = 0
    for license_id in existing:
        suffix = license_id.rsplit("-", 1)[-1]
        if suffix.isdigit():
            highest = max(highest, int(suffix))
    return f"{prefix}-{year}-{highest + 1:04d}"


def current_license(session: Session, installation_pk: int) -> License | None:
    return session.scalars(
        select(License)
        .where(License.installation_pk == installation_pk, License.superseded_by.is_(None))
        .order_by(License.id.desc())
    ).first()


def licenses_for(session: Session, installation_pk: int) -> list[License]:
    return list(
        session.scalars(
            select(License)
            .where(License.installation_pk == installation_pk)
            .order_by(License.id.desc())
        ).all()
    )


def _audit(session: Session, action: str, subject: str, detail: str = "") -> None:
    session.add(Event(at=utcnow(), action=action, subject=subject, detail=detail))


def _supersede_previous(session: Session, installation_pk: int, new_id: int) -> None:
    previous = session.scalars(
        select(License).where(
            License.installation_pk == installation_pk,
            License.superseded_by.is_(None),
            License.id != new_id,
        )
    ).all()
    for old in previous:
        old.superseded_by = new_id


def _edition_limits(edition: str, overrides: dict[str, int | None]) -> dict[str, int]:
    limits = rules.edition_limits(edition)
    for name in rules.LIMIT_KEYS:
        value = overrides.get(name)
        if value is not None:
            limits[name] = value
    return limits


def issue_license(
    session: Session,
    *,
    installation: Installation,
    private_key: Ed25519PrivateKey,
    edition: str,
    until: date | None = None,
    lifetime: bool = False,
    issued: date | None = None,
    grace_days: int = rules.GRACE_DAYS,
    limits: dict[str, int | None] | None = None,
    features: list[str] | None = None,
    license_id: str | None = None,
    prefix: str = keys.LICENSE_PREFIX,
    notes: str = "",
) -> License:
    """Create and sign a key, storing it as the installation's current license."""
    clean_edition = (edition or "").strip().lower()
    if clean_edition not in rules.EDITIONS:
        raise LedgerError(f"Edition must be one of: {', '.join(rules.EDITIONS)}.")
    issue_date = issued or date.today()
    if lifetime:
        if until is not None:
            raise LedgerError("A lifetime license cannot have an end date.")
    else:
        if until is None:
            raise LedgerError("An end date is required for an annual license.")
        if until < issue_date:
            raise LedgerError("The end date cannot be before the issue date.")
    if grace_days < 0:
        raise LedgerError("Grace days cannot be negative.")

    end_date = None if lifetime else until

    selected_features = [item.strip() for item in (features or []) if item.strip()]
    if not selected_features:
        selected_features = list(keys.DEFAULT_FEATURES)

    payload: dict[str, Any] = {
        "license_id": (license_id or "").strip()
        or next_license_id(session, prefix, issue_date.year),
        "customer": installation.customer.display_name,
        "edition": clean_edition,
        "installation_id": installation.installation_id,
        "issued": issue_date.isoformat(),
        "subscription_until": end_date.isoformat() if end_date is not None else None,
        "lifetime": bool(lifetime),
        "grace_days": int(grace_days),
        "limits": _edition_limits(clean_edition, limits or {}),
        "features": selected_features,
    }
    try:
        clean = rules.validate_payload(payload)
        key_text = sign_payload(private_key, clean)
    except ValueError as exc:
        raise LedgerError(f"Cannot issue the key: {exc}") from exc
    except SignerError as exc:
        raise LedgerError(str(exc)) from exc

    license_row = License(
        installation_pk=installation.id,
        installation_id=clean["installation_id"],
        license_id=clean["license_id"],
        customer_name=clean["customer"],
        edition=clean["edition"],
        issued=date.fromisoformat(clean["issued"]),
        until=(
            date.fromisoformat(clean["subscription_until"])
            if clean["subscription_until"]
            else issue_date
        ),
        lifetime=bool(clean["lifetime"]),
        grace_days=clean["grace_days"],
        users=clean["limits"]["users"],
        branches=clean["limits"]["branches"],
        terminals=clean["limits"]["terminals"],
        features=",".join(clean["features"]),
        key_text=key_text,
        notes=notes,
    )
    session.add(license_row)
    try:
        session.flush()
    except Exception as exc:  # unique license_id or installation
        raise LedgerError(f"Cannot store the license: {exc}") from exc
    _supersede_previous(session, installation.id, license_row.id)
    _audit(
        session,
        "issue",
        license_row.license_id,
        "installation="
        f"{license_row.installation_id} "
        + ("term=perpetual" if license_row.lifetime else f"until={license_row.until.isoformat()}"),
    )
    session.flush()
    return license_row


def reissue_license(
    session: Session,
    *,
    license_row: License,
    private_key: Ed25519PrivateKey,
    prefix: str = keys.LICENSE_PREFIX,
) -> License:
    """Issue a fresh key with the same terms (lost key, no renewal)."""
    installation = session.get(Installation, license_row.installation_pk)
    if installation is None:
        raise LedgerError("The installation for this license no longer exists.")
    new_row = issue_license(
        session,
        installation=installation,
        private_key=private_key,
        edition=license_row.edition,
        until=None if license_row.lifetime else license_row.until,
        lifetime=license_row.lifetime,
        grace_days=license_row.grace_days,
        limits={
            "users": license_row.users,
            "branches": license_row.branches,
            "terminals": license_row.terminals,
        },
        features=license_row.feature_list,
        prefix=prefix,
        notes=f"reissue of {license_row.license_id}",
    )
    _audit(session, "reissue", new_row.license_id, f"replaces={license_row.license_id}")
    return new_row


def verify_license(license_row: License, expected_public_key_hex: str) -> tuple[bool, str]:
    try:
        verify_key(
            license_row.key_text,
            expected_public_key_hex,
            required_installation_id=license_row.installation_id,
        )
    except SignerError as exc:
        return False, str(exc)
    except ValueError as exc:
        return False, str(exc)
    return True, ""


def dashboard_counts(session: Session, today: date) -> dict[str, int]:
    def count(statement: Any) -> int:
        return int(session.scalar(statement) or 0)

    current = License.superseded_by.is_(None)
    return {
        "customers": count(select(func.count()).select_from(Customer)),
        "installations": count(select(func.count()).select_from(Installation)),
        "active": count(
            select(func.count()).select_from(License).where(current, License.until >= today)
        ),
        "expiring_60": count(
            select(func.count())
            .select_from(License)
            .where(
                current,
                License.until >= today,
                License.until <= today + timedelta(days=60),
            )
        ),
        "expiring_30": count(
            select(func.count())
            .select_from(License)
            .where(
                current,
                License.until >= today,
                License.until <= today + timedelta(days=30),
            )
        ),
        "lapsed": count(
            select(func.count()).select_from(License).where(current, License.until < today)
        ),
    }


def month_name(value: date) -> str:
    return calendar.month_name[value.month]
