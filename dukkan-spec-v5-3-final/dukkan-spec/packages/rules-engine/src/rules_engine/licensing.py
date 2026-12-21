"""Offline license rules: trial, subscription and grace (TASK-LIC-01).

The store is sold as an on-premise install with an **offline** license key: the
customer's site never needs the internet. A key is a JSON payload plus an
Ed25519 signature, bound to one installation ID. This module owns the parts that
are pure Python so every component (the vendor CLI and ``dukkan_guard``) agrees on
the same wire format and the same trial/subscription clock:

* the canonical bytes that are signed and verified,
* the key encoding (``<payload>.<signature>``, base64url),
* payload validation and edition limits,
* :func:`evaluate_license`, which turns dates into a state.

The cryptography itself lives in ``dukkan_guard.licensing`` (server) and the
vendor-only CLI, because this package stays dependency-free (AGENTS.md section 2).
"""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from typing import Any

# Defaults agreed with the owner (TASK-LIC-01): a 30-day trial and a 14-day
# grace window after a paid subscription lapses. Grace keeps the store fully
# usable while the renewal key travels; after it, Dukkan features become read-only.
TRIAL_DAYS = 30
GRACE_DAYS = 14
# Owner decision (DEC-124): warn 30 days before the licence or trial ends, then
# repeat at most once a week while it stays in the warning window.
WARNING_DAYS = 30
WARNING_REPEAT_DAYS = 7
# The states that still leave the store usable and are worth warning about.
WARNING_STATES = ("active", "trial", "grace")

EDITIONS = ("basic", "pro", "enterprise")

# A limit of 0 means "unlimited". The payload always carries its own limits, so
# a negotiated Enterprise deal does not need a new release; the edition only
# supplies the defaults a new key starts from.
EDITION_LIMITS: dict[str, dict[str, int]] = {
    "basic": {"users": 3, "branches": 1, "terminals": 1},
    "pro": {"users": 10, "branches": 3, "terminals": 5},
    "enterprise": {"users": 0, "branches": 0, "terminals": 0},
}

LIMIT_KEYS = ("users", "branches", "terminals")

REQUIRED_FIELDS = (
    "license_id",
    "customer",
    "edition",
    "installation_id",
    "issued",
    "limits",
    "features",
)

# Stable reasons that the UI maps to a localized message. Keeping them here
# means the app never invents its own status vocabulary.
REASON_TRIAL = "trial"
REASON_ACTIVE = "active"
REASON_GRACE = "grace"
REASON_TRIAL_EXPIRED = "trial_expired"
REASON_SUBSCRIPTION_EXPIRED = "subscription_expired"
REASON_INVALID_KEY = "invalid_key"
REASON_CLOCK_TAMPER = "clock_tamper"
REASON_NOT_STARTED = "not_started"


def parse_date(value: date | datetime | str) -> date:
    """Return a ``date`` from a date, datetime or ISO-8601 string."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip()[:10])
        except ValueError as exc:
            raise ValueError(f"invalid ISO date: {value!r}") from exc
    raise ValueError(f"invalid date value: {value!r}")


def edition_limits(edition: str) -> dict[str, int]:
    """The default limits for an edition (a copy, so callers cannot mutate them)."""
    key = str(edition or "").strip().lower()
    if key not in EDITION_LIMITS:
        raise ValueError(f"unknown edition: {edition!r}")
    return dict(EDITION_LIMITS[key])


def canonical_payload(payload: Mapping[str, Any]) -> bytes:
    """The exact bytes the vendor signs and the site verifies.

    The signature is not part of the payload. Sorting keys and using the compact
    separators makes the bytes independent of the producer's field order.
    """
    body = {key: value for key, value in payload.items() if key != "signature"}
    text = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return text.encode("utf-8")


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64decode(text: str) -> bytes:
    padded = text + "=" * (-len(text) % 4)
    try:
        return base64.urlsafe_b64decode(padded.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise ValueError("the license key is not valid base64url") from exc


def encode_key(payload: Mapping[str, Any], signature: bytes) -> str:
    """Encode a signed payload as the single line a customer pastes in.

    Format: ``base64url(canonical JSON) + "." + base64url(signature)``.
    """
    if not signature:
        raise ValueError("signature is empty")
    return f"{_b64encode(canonical_payload(payload))}.{_b64encode(signature)}"


def decode_key(key: str) -> tuple[dict[str, Any], bytes]:
    """Split a license key into its payload and signature.

    Does not verify the signature: the caller must do that with the public key.
    """
    if not isinstance(key, str) or key.count(".") != 1:
        raise ValueError("the license key must be payload.signature")
    payload_text, signature_text = key.strip().split(".", 1)
    if not payload_text or not signature_text:
        raise ValueError("the license key is incomplete")
    try:
        payload = json.loads(_b64decode(payload_text).decode("utf-8"))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("the license payload is not valid JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError("the license payload must be a JSON object")
    return payload, _b64decode(signature_text)


def validate_payload(
    payload: Mapping[str, Any], required_installation_id: str | None = None
) -> dict[str, Any]:
    """Validate a decoded payload and return a normalized copy.

    Raises ``ValueError`` with an actionable message. Never returns a payload it
    is not sure about: the caller can show the message and refuse activation.
    """
    if not isinstance(payload, Mapping):
        raise ValueError("the license payload must be a JSON object")

    normalized: dict[str, Any] = dict(payload)
    missing = [field for field in REQUIRED_FIELDS if field not in normalized]
    if missing:
        raise ValueError(f"the license is missing: {', '.join(missing)}")

    for field in ("license_id", "customer", "installation_id"):
        if not isinstance(normalized[field], str) or not normalized[field].strip():
            raise ValueError(f"{field} must be a non-empty string")
        normalized[field] = normalized[field].strip()

    edition = str(normalized["edition"]).strip().lower()
    if edition not in EDITIONS:
        raise ValueError(f"edition must be one of: {', '.join(EDITIONS)}")
    normalized["edition"] = edition

    if required_installation_id is not None and normalized["installation_id"] != str(
        required_installation_id
    ):
        raise ValueError("the license was issued for a different installation")

    issued = parse_date(normalized["issued"])
    normalized["issued"] = issued.isoformat()

    # A lifetime (perpetual) key has no end date. Existing annual keys omit the
    # flag and keep their subscription_until, so both wire formats stay valid.
    lifetime_value = normalized.get("lifetime", False)
    if not isinstance(lifetime_value, bool):
        raise ValueError("lifetime must be true or false")
    if lifetime_value:
        if normalized.get("subscription_until") not in (None, ""):
            raise ValueError("a lifetime license cannot have subscription_until")
        normalized["lifetime"] = True
        normalized["subscription_until"] = None
    else:
        if normalized.get("subscription_until") in (None, ""):
            raise ValueError("the license is missing: subscription_until")
        until = parse_date(normalized["subscription_until"])
        if until < issued:
            raise ValueError("subscription_until cannot be before issued")
        normalized["lifetime"] = False
        normalized["subscription_until"] = until.isoformat()

    grace_days = normalized.get("grace_days", GRACE_DAYS)
    try:
        grace_days = int(grace_days)
    except (TypeError, ValueError) as exc:
        raise ValueError("grace_days must be an integer") from exc
    if grace_days < 0:
        raise ValueError("grace_days cannot be negative")
    normalized["grace_days"] = grace_days

    limits = normalized["limits"]
    if not isinstance(limits, Mapping):
        raise ValueError("limits must be an object")
    clean_limits: dict[str, int] = {}
    for name in LIMIT_KEYS:
        value = limits.get(name, 0)
        try:
            value = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"limits.{name} must be an integer") from exc
        if value < 0:
            raise ValueError(f"limits.{name} cannot be negative")
        clean_limits[name] = value
    normalized["limits"] = clean_limits

    features = normalized["features"]
    if not isinstance(features, (list, tuple)) or not all(
        isinstance(item, str) and item.strip() for item in features
    ):
        raise ValueError("features must be a list of non-empty strings")
    normalized["features"] = [item.strip() for item in features]

    # Preserve any additional vendor fields (for example notes) so a future
    # payload does not need a release, but only after the known ones are clean.
    return normalized


def should_warn_expiry(
    *,
    state: str,
    days_left: int | None,
    lifetime: bool,
    last_alerted_at: datetime | None,
    now: datetime,
    lead_days: int = WARNING_DAYS,
    repeat_days: int = WARNING_REPEAT_DAYS,
) -> bool:
    """Whether an expiry warning is due (DEC-124).

    Warn inside the ``lead_days`` window while the licence is still usable
    (active, trial or grace), never for a lifetime key, and repeat at most once
    every ``repeat_days``. An already read-only licence is not "expiring" — the
    store is already showing it.
    """
    if lifetime or state not in WARNING_STATES:
        return False
    if days_left is None or days_left > lead_days:
        return False
    if last_alerted_at is None:
        return True
    last = last_alerted_at if last_alerted_at.tzinfo else last_alerted_at.replace(tzinfo=UTC)
    moment = now if now.tzinfo else now.replace(tzinfo=UTC)
    return moment - last >= timedelta(days=int(repeat_days))


def evaluate_license(
    *,
    today: date | datetime | str,
    trial_started_on: date | datetime | str | None = None,
    trial_days: int = TRIAL_DAYS,
    subscription_until: date | datetime | str | None = None,
    grace_days: int = GRACE_DAYS,
    key_present: bool = False,
    key_valid: bool = False,
    clock_tamper: bool = False,
    lifetime: bool = False,
) -> dict[str, Any]:
    """Turn the stored dates into the state the app and the UI act on.

    ``read_only`` is the only field the enforcement reads. ``days_left`` is the
    number of days the current state stays fully usable (today counts as a day).
    """
    current = parse_date(today)
    result: dict[str, Any] = {
        "state": REASON_TRIAL,
        "reason": REASON_NOT_STARTED,
        "read_only": False,
        "in_grace": False,
        "days_left": None,
        "trial_ends_on": None,
        "subscription_ends_on": None,
        "clock_tamper": bool(clock_tamper),
        "lifetime": bool(lifetime),
    }

    trial_start = parse_date(trial_started_on) if trial_started_on else None
    if trial_start is not None:
        trial_end = trial_start + timedelta(days=int(trial_days))
        result["trial_ends_on"] = trial_end.isoformat()
    else:
        trial_end = None

    if clock_tamper:
        # A large backward jump is treated as tampering: the license cannot be
        # trusted, so Dukkan features fall back to read-only until activated.
        result.update(
            state=REASON_CLOCK_TAMPER, reason=REASON_CLOCK_TAMPER, read_only=True, days_left=0
        )
        return result

    if key_present:
        if not key_valid:
            result.update(
                state=REASON_INVALID_KEY,
                reason=REASON_INVALID_KEY,
                read_only=True,
                days_left=0,
            )
            return result

        if lifetime:
            result.update(
                state=REASON_ACTIVE,
                reason=REASON_ACTIVE,
                lifetime=True,
                days_left=None,
            )
            return result

        if subscription_until is None:
            result.update(
                state=REASON_INVALID_KEY,
                reason=REASON_INVALID_KEY,
                read_only=True,
                days_left=0,
            )
            return result

        until = parse_date(subscription_until)
        grace_end = until + timedelta(days=int(grace_days))
        result["subscription_ends_on"] = until.isoformat()
        if current <= until:
            result.update(
                state=REASON_ACTIVE,
                reason=REASON_ACTIVE,
                days_left=(until - current).days,
            )
        elif current <= grace_end:
            result.update(
                state=REASON_GRACE,
                reason=REASON_GRACE,
                in_grace=True,
                days_left=(grace_end - current).days,
            )
        else:
            result.update(
                state=REASON_SUBSCRIPTION_EXPIRED,
                reason=REASON_SUBSCRIPTION_EXPIRED,
                read_only=True,
                days_left=0,
            )
        return result

    # No key: the trial clock applies. A site that never ran the wizard has no
    # start date yet; report the full trial so the caller can start it.
    result["state"] = REASON_TRIAL
    if trial_end is None:
        result.update(reason=REASON_NOT_STARTED, days_left=int(trial_days))
        return result
    if current <= trial_end:
        result.update(reason=REASON_TRIAL, days_left=(trial_end - current).days)
        return result

    result.update(
        state=REASON_TRIAL_EXPIRED, reason=REASON_TRIAL_EXPIRED, read_only=True, days_left=0
    )
    return result
