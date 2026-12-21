"""Tests for the vendor ledger: serials, renewals, supersede chains (VEN-01)."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from dukkan_vendor import ledger
from dukkan_vendor.db import Database
from dukkan_vendor.models import Customer, Installation, License, Payment
from licensing_signer import generate_private_key, public_key_hex
from rules_engine import licensing as rules


@pytest.fixture()
def db(tmp_path: Path) -> Database:
    database = Database(tmp_path / "ledger.db")
    yield database
    database.dispose()


def _installation(database: Database) -> int:
    with database.session() as session:
        customer = Customer(name_ar="شركة النور للتجارة", phone="01000000000")
        session.add(customer)
        session.flush()
        installation = Installation(
            customer_id=customer.id,
            installation_id="2fcc169a2641ce11dadd13d1ac674a7f",
            label="الفرع الرئيسي",
        )
        session.add(installation)
        session.flush()
        return installation.id


def test_issue_assigns_serial_and_verifies(db: Database) -> None:
    installation_pk = _installation(db)
    private_key = generate_private_key()
    year = date.today().year
    with db.session() as session:
        installation = session.get(Installation, installation_pk)
        assert installation is not None
        row = ledger.issue_license(
            session,
            installation=installation,
            private_key=private_key,
            edition="pro",
            until=date(2027, 12, 4),
            prefix="DUKKAN-EG",
        )
        assert row.license_id == f"DUKKAN-EG-{year}-0001"
        assert row.customer_name == "شركة النور للتجارة"
        assert row.until == date(2027, 12, 4)
        assert ledger.verify_license(row, public_key_hex(private_key)) == (True, "")


def test_renewal_extends_the_term_and_supersedes_the_old_key(db: Database) -> None:
    installation_pk = _installation(db)
    private_key = generate_private_key()
    with db.session() as session:
        installation = session.get(Installation, installation_pk)
        assert installation is not None
        first = ledger.issue_license(
            session,
            installation=installation,
            private_key=private_key,
            edition="pro",
            until=date(2027, 12, 4),
            prefix="DUKKAN-EG",
        )
        next_until = ledger.default_until(date(2027, 1, 1), first.until)
        assert next_until == date(2028, 12, 4)
        second = ledger.issue_license(
            session,
            installation=installation,
            private_key=private_key,
            edition="pro",
            until=next_until,
            prefix="DUKKAN-EG",
        )
        assert second.license_id == f"DUKKAN-EG-{date.today().year}-0002"
        session.flush()
        session.refresh(first)
        assert first.superseded_by == second.id
        assert first.state(date(2027, 1, 1)) == "superseded"
        assert ledger.current_license(session, installation_pk) is not None
        assert ledger.current_license(session, installation_pk).id == second.id  # type: ignore[union-attr]


def test_default_until_starts_from_today_when_lapsed() -> None:
    assert ledger.default_until(date(2027, 1, 1), date(2026, 1, 1)) == date(2028, 1, 1)
    assert ledger.default_until(date(2027, 1, 1), None) == date(2028, 1, 1)


def test_reissue_keeps_the_terms_and_creates_a_new_serial(db: Database) -> None:
    installation_pk = _installation(db)
    private_key = generate_private_key()
    with db.session() as session:
        installation = session.get(Installation, installation_pk)
        assert installation is not None
        first = ledger.issue_license(
            session,
            installation=installation,
            private_key=private_key,
            edition="basic",
            until=date(2027, 6, 1),
            prefix="DUKKAN-EG",
        )
        replacement = ledger.reissue_license(
            session, license_row=first, private_key=private_key, prefix="DUKKAN-EG"
        )
        assert replacement.license_id == f"DUKKAN-EG-{date.today().year}-0002"
        assert replacement.until == first.until
        assert replacement.edition == "basic"
        assert replacement.key_text != first.key_text


def test_issue_rejects_an_end_before_the_start(db: Database) -> None:
    installation_pk = _installation(db)
    private_key = generate_private_key()
    with db.session() as session:
        installation = session.get(Installation, installation_pk)
        assert installation is not None
        with pytest.raises(ledger.LedgerError):
            ledger.issue_license(
                session,
                installation=installation,
                private_key=private_key,
                edition="pro",
                until=date(2026, 1, 1),
                issued=date(2026, 2, 1),
            )


def test_parse_amount_uses_integer_piastres() -> None:
    assert ledger.parse_amount_to_minor("1,250.50") == 125050
    assert ledger.format_egp(125050) == "1,250.50"
    with pytest.raises(ledger.LedgerError):
        ledger.parse_amount_to_minor("0")
    with pytest.raises(ledger.LedgerError):
        ledger.parse_amount_to_minor("12.345")


def test_dashboard_counts_current_terms(db: Database) -> None:
    installation_pk = _installation(db)
    private_key = generate_private_key()
    today = date(2027, 1, 1)
    with db.session() as session:
        installation = session.get(Installation, installation_pk)
        assert installation is not None
        ledger.issue_license(
            session,
            installation=installation,
            private_key=private_key,
            edition="pro",
            until=today + timedelta(days=10),
            issued=today,
        )
        session.add(
            Payment(
                customer_id=installation.customer_id,
                amount_minor=50000,
                method="cash",
                paid_on=today,
            )
        )
        counts = ledger.dashboard_counts(session, today)
        assert counts["customers"] == 1
        assert counts["installations"] == 1
        assert counts["active"] == 1
        assert counts["expiring_30"] == 1
        assert counts["lapsed"] == 0


def test_mask_key_never_reveals_the_middle(db: Database) -> None:
    installation_pk = _installation(db)
    private_key = generate_private_key()
    with db.session() as session:
        installation = session.get(Installation, installation_pk)
        assert installation is not None
        row = ledger.issue_license(
            session,
            installation=installation,
            private_key=private_key,
            edition="pro",
            until=date(2027, 12, 4),
        )
        masked = ledger.mask_key(row.key_text)
        assert "…" in masked
        assert row.key_text not in masked
        assert masked.startswith(row.key_text[:12])
        assert masked.endswith(row.key_text[-6:])


def test_edition_limits_are_overridable(db: Database) -> None:
    installation_pk = _installation(db)
    private_key = generate_private_key()
    with db.session() as session:
        installation = session.get(Installation, installation_pk)
        assert installation is not None
        row = ledger.issue_license(
            session,
            installation=installation,
            private_key=private_key,
            edition="basic",
            until=date(2027, 12, 4),
            limits={"users": 8, "branches": None, "terminals": 4},
        )
        assert row.users == 8
        assert row.branches == rules.edition_limits("basic")["branches"]
        assert row.terminals == 4


def test_license_rows_are_not_deleted_when_superseded(db: Database) -> None:
    installation_pk = _installation(db)
    private_key = generate_private_key()
    with db.session() as session:
        installation = session.get(Installation, installation_pk)
        assert installation is not None
        for _ in range(3):
            ledger.issue_license(
                session,
                installation=installation,
                private_key=private_key,
                edition="pro",
                until=date(2027, 12, 4),
                prefix="DUKKAN-EG",
            )
        rows = session.scalars(select(License)).all()
        assert len(rows) == 3


def test_lifetime_license_has_no_end_date_and_verifies(db: Database) -> None:
    installation_pk = _installation(db)
    private_key = generate_private_key()
    with db.session() as session:
        installation = session.get(Installation, installation_pk)
        assert installation is not None
        row = ledger.issue_license(
            session,
            installation=installation,
            private_key=private_key,
            edition="enterprise",
            lifetime=True,
            prefix="DUKKAN-EG",
        )
        assert row.lifetime is True
        assert row.state(date(2099, 1, 1)) == "active"
        assert ledger.verify_license(row, public_key_hex(private_key)) == (True, "")
        payload = ledger.verify_key(
            row.key_text,
            public_key_hex(private_key),
            required_installation_id=installation.installation_id,
        )
        assert payload["lifetime"] is True
        assert payload["subscription_until"] is None


def test_lifetime_reissue_stays_perpetual(db: Database) -> None:
    installation_pk = _installation(db)
    private_key = generate_private_key()
    with db.session() as session:
        installation = session.get(Installation, installation_pk)
        assert installation is not None
        first = ledger.issue_license(
            session,
            installation=installation,
            private_key=private_key,
            edition="pro",
            lifetime=True,
        )
        second = ledger.reissue_license(session, license_row=first, private_key=private_key)
        assert second.lifetime is True
        assert second.state(date(2099, 1, 1)) == "active"
        session.refresh(first)
        assert first.superseded_by == second.id


def test_lifetime_rejects_an_end_date(db: Database) -> None:
    installation_pk = _installation(db)
    private_key = generate_private_key()
    with db.session() as session:
        installation = session.get(Installation, installation_pk)
        assert installation is not None
        with pytest.raises(ledger.LedgerError, match="cannot have an end date"):
            ledger.issue_license(
                session,
                installation=installation,
                private_key=private_key,
                edition="pro",
                until=date(2027, 12, 4),
                lifetime=True,
            )
