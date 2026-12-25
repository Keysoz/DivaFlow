"""Tests for the offline license rules (TASK-LIC-01).

These are pure-Python tests: no Frappe, no database. They lock the wire format
(the vendor CLI and the site must agree byte-for-byte), payload validation and
the trial/subscription/grace clock.
"""

from datetime import date, datetime

import pytest

from rules_engine.licensing import (
    GRACE_DAYS,
    TRIAL_DAYS,
    canonical_payload,
    decode_key,
    edition_limits,
    encode_key,
    evaluate_license,
    parse_date,
    validate_payload,
)

INSTALLATION = "a1b2c3d4e5f6"


def payload(**overrides):
    base = {
        "license_id": "DUKKAN-EG-2026-0001",
        "customer": "شركة النور للتجارة",
        "edition": "pro",
        "installation_id": INSTALLATION,
        "issued": "2026-12-01",
        "subscription_until": "2027-12-01",
        "grace_days": 14,
        "limits": {"users": 10, "branches": 3, "terminals": 5},
        "features": ["pos", "ops", "labels", "statements"],
    }
    base.update(overrides)
    return base


# --- dates and wire format ---------------------------------------------------


def test_parse_date_accepts_date_datetime_and_iso_string() -> None:
    assert parse_date(date(2026, 12, 1)) == date(2026, 12, 1)
    assert parse_date(datetime(2026, 12, 1, 9, 30)) == date(2026, 12, 1)
    assert parse_date("2026-12-01") == date(2026, 12, 1)
    assert parse_date("2026-12-01T09:30:00") == date(2026, 12, 1)


@pytest.mark.parametrize("bad", ["", "not-a-date", "01/12/2026", None])
def test_parse_date_rejects_bad_values(bad) -> None:
    with pytest.raises(ValueError):
        parse_date(bad)


def test_canonical_payload_is_order_independent_and_drops_signature() -> None:
    first = {"b": 2, "a": 1, "signature": "ignore-me"}
    second = {"a": 1, "b": 2}
    assert canonical_payload(first) == canonical_payload(second)
    assert b"signature" not in canonical_payload(first)
    # UTF-8, not \u escapes: the Arabic customer name is signed as text.
    assert "شركة".encode() in canonical_payload(payload())


def test_encode_decode_round_trip() -> None:
    key = encode_key(payload(), b"\x01\x02\x03")
    decoded, signature = decode_key(key)
    assert decoded == payload()
    assert signature == b"\x01\x02\x03"


@pytest.mark.parametrize("bad", ["", "no-dot", "a.b.c", ".signature", "payload."])
def test_decode_key_rejects_malformed_keys(bad) -> None:
    with pytest.raises(ValueError):
        decode_key(bad)


def test_decode_key_rejects_invalid_json() -> None:
    import base64

    bogus = base64.urlsafe_b64encode(b"not json").rstrip(b"=").decode()
    with pytest.raises(ValueError):
        decode_key(f"{bogus}.c2ln")


# --- payload validation ------------------------------------------------------


def test_validate_payload_normalizes_edition_and_dates() -> None:
    clean = validate_payload(payload(edition="Pro"), required_installation_id=INSTALLATION)
    assert clean["edition"] == "pro"
    assert clean["issued"] == "2026-12-01"
    assert clean["subscription_until"] == "2027-12-01"
    assert clean["limits"] == {"users": 10, "branches": 3, "terminals": 5}


def test_validate_payload_defaults_grace_and_limit_keys() -> None:
    raw = payload()
    raw.pop("grace_days")
    raw["limits"] = {"users": 5}
    clean = validate_payload(raw)
    assert clean["grace_days"] == GRACE_DAYS
    assert clean["limits"] == {"users": 5, "branches": 0, "terminals": 0}


def test_validate_payload_rejects_wrong_installation() -> None:
    with pytest.raises(ValueError, match="different installation"):
        validate_payload(payload(), required_installation_id="other")


@pytest.mark.parametrize(
    "overrides, message",
    [
        ({"edition": "ultimate"}, "edition"),
        ({"license_id": ""}, "license_id"),
        ({"customer": "   "}, "customer"),
        ({"subscription_until": "2020-01-01"}, "before issued"),
        ({"grace_days": -1}, "grace_days"),
        ({"limits": "nope"}, "limits"),
        ({"limits": {"users": -1}}, "limits.users"),
        ({"features": "pos"}, "features"),
        ({"features": ["pos", ""]}, "features"),
    ],
)
def test_validate_payload_rejects_invalid_fields(overrides, message) -> None:
    with pytest.raises(ValueError, match=message):
        validate_payload(payload(**overrides))


def test_validate_payload_reports_missing_fields() -> None:
    raw = payload()
    raw.pop("customer")
    with pytest.raises(ValueError, match="customer"):
        validate_payload(raw)


def test_validate_payload_accepts_a_lifetime_key() -> None:
    raw = payload()
    raw.pop("subscription_until")
    raw["lifetime"] = True
    clean = validate_payload(raw)
    assert clean["lifetime"] is True
    assert clean["subscription_until"] is None


def test_validate_payload_rejects_lifetime_with_an_end_date() -> None:
    with pytest.raises(ValueError, match="cannot have subscription_until"):
        validate_payload(payload(lifetime=True))


def test_validate_payload_requires_an_end_date_without_lifetime() -> None:
    raw = payload()
    raw.pop("subscription_until")
    with pytest.raises(ValueError, match="subscription_until"):
        validate_payload(raw)


def test_edition_limits_are_copies() -> None:
    basic = edition_limits("Basic")
    basic["users"] = 999
    assert edition_limits("basic")["users"] == 3
    with pytest.raises(ValueError):
        edition_limits("ultimate")


# --- trial clock -------------------------------------------------------------


def test_trial_not_started_reports_full_trial() -> None:
    state = evaluate_license(today=date(2026, 12, 1))
    assert state["state"] == "trial"
    assert state["reason"] == "not_started"
    assert state["read_only"] is False
    assert state["days_left"] == TRIAL_DAYS


def test_trial_counts_down_and_expires() -> None:
    start = date(2026, 12, 1)
    first_day = evaluate_license(today=start, trial_started_on=start)
    assert first_day["state"] == "trial"
    assert first_day["days_left"] == TRIAL_DAYS
    assert first_day["trial_ends_on"] == "2026-12-31"

    last_day = evaluate_license(today=date(2026, 12, 31), trial_started_on=start)
    assert last_day["state"] == "trial"
    assert last_day["days_left"] == 0

    after = evaluate_license(today=date(2027, 1, 1), trial_started_on=start)
    assert after["state"] == "trial_expired"
    assert after["read_only"] is True


# --- paid subscription -------------------------------------------------------


def test_active_subscription() -> None:
    state = evaluate_license(
        today=date(2026, 12, 1),
        key_present=True,
        key_valid=True,
        subscription_until=date(2027, 12, 1),
        grace_days=14,
    )
    assert state["state"] == "active"
    assert state["read_only"] is False
    assert state["days_left"] == 365


def test_last_day_is_still_active() -> None:
    state = evaluate_license(
        today=date(2027, 12, 1),
        key_present=True,
        key_valid=True,
        subscription_until=date(2027, 12, 1),
    )
    assert state["state"] == "active"
    assert state["days_left"] == 0


def test_grace_after_subscription_and_its_last_day() -> None:
    in_grace = evaluate_license(
        today=date(2027, 12, 2),
        key_present=True,
        key_valid=True,
        subscription_until=date(2027, 12, 1),
        grace_days=14,
    )
    assert in_grace["state"] == "grace"
    assert in_grace["in_grace"] is True
    assert in_grace["read_only"] is False
    assert in_grace["days_left"] == 13

    last_grace = evaluate_license(
        today=date(2027, 12, 15),
        key_present=True,
        key_valid=True,
        subscription_until=date(2027, 12, 1),
        grace_days=14,
    )
    assert last_grace["state"] == "grace"
    assert last_grace["days_left"] == 0


def test_expired_after_grace_is_read_only() -> None:
    state = evaluate_license(
        today=date(2027, 12, 16),
        key_present=True,
        key_valid=True,
        subscription_until=date(2027, 12, 1),
        grace_days=14,
    )
    assert state["state"] == "subscription_expired"
    assert state["read_only"] is True


def test_invalid_key_is_read_only_even_if_dates_look_ok() -> None:
    state = evaluate_license(
        today=date(2026, 12, 1),
        key_present=True,
        key_valid=False,
        subscription_until=date(2027, 12, 1),
    )
    assert state["state"] == "invalid_key"
    assert state["read_only"] is True


def test_lifetime_license_is_active_forever() -> None:
    state = evaluate_license(
        today=date(2099, 1, 1),
        key_present=True,
        key_valid=True,
        lifetime=True,
    )
    assert state["state"] == "active"
    assert state["lifetime"] is True
    assert state["read_only"] is False
    assert state["days_left"] is None
    assert state["subscription_ends_on"] is None


def test_invalid_lifetime_key_is_read_only() -> None:
    state = evaluate_license(
        today=date(2026, 12, 1),
        key_present=True,
        key_valid=False,
        lifetime=True,
    )
    assert state["state"] == "invalid_key"
    assert state["read_only"] is True


def test_clock_tamper_wins_over_everything() -> None:
    state = evaluate_license(
        today=date(2026, 12, 1),
        key_present=True,
        key_valid=True,
        subscription_until=date(2027, 12, 1),
        clock_tamper=True,
    )
    assert state["state"] == "clock_tamper"
    assert state["read_only"] is True
