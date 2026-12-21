"""Licence expiry warnings, cadence and admin endpoints (DEC-124)."""

from __future__ import annotations

from collections.abc import Generator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from cloud_api.config import get_settings
from cloud_api.gateway import GatewayClient, GatewayError, get_gateway_client
from cloud_api.license_alerts import build_alert_text, check_license, current_license
from cloud_api.models import AuditLog, LicenseAlertState, User
from cloud_api.schemas import GatewayLicense
from cloud_api.security import create_access_token

NOW = datetime(2026, 12, 10, 21, 0, tzinfo=UTC)


def _license(**overrides: object) -> GatewayLicense:
    values: dict[str, object] = {
        "checked_at": NOW.isoformat(),
        "state": "active",
        "reason": "active",
        "read_only": False,
        "in_grace": False,
        "days_left": 22,
        "subscription_ends_on": "2026-12-31",
        "trial_ends_on": None,
        "lifetime": False,
        "customer": "Dukkan Customer",
        "edition": "pro",
        "license_id": "DUKKAN-EG-2026-0001",
        "grace_days": 14,
    }
    values.update(overrides)
    return GatewayLicense(**values)  # type: ignore[arg-type]


@dataclass
class FakeGateway:
    reports: list[GatewayLicense] = field(default_factory=list)
    calls: int = 0
    fail: bool = False

    def license(self) -> GatewayLicense:
        self.calls += 1
        if self.fail:
            raise GatewayError("store is down")
        return self.reports.pop(0) if self.reports else _license()


@dataclass
class Recorder:
    messages: list[str] = field(default_factory=list)
    result: bool = True

    def __call__(self, text: str) -> bool:
        self.messages.append(text)
        return self.result


class TestCheckLicense:
    def test_the_first_run_inside_the_window_warns(self, db_session: Session) -> None:
        gateway = FakeGateway(reports=[_license()])
        send = Recorder()

        result = check_license(db_session, gateway, now=NOW, send=send)  # type: ignore[arg-type]

        assert result.alerted == 1
        assert result.state == "active"
        assert result.days_left == 22
        assert len(send.messages) == 1
        assert "Dukkan Customer" in send.messages[0]
        row = db_session.get(LicenseAlertState, 1)
        assert row is not None
        assert row.last_alerted_at is not None

    def test_outside_the_window_it_is_quiet(self, db_session: Session) -> None:
        gateway = FakeGateway(reports=[_license(days_left=90)])
        send = Recorder()

        result = check_license(db_session, gateway, now=NOW, send=send)  # type: ignore[arg-type]

        assert result.alerted == 0
        assert send.messages == []

    def test_a_lifetime_key_is_never_a_warning(self, db_session: Session) -> None:
        gateway = FakeGateway(
            reports=[_license(lifetime=True, days_left=None, subscription_ends_on=None)]
        )
        send = Recorder()

        result = check_license(db_session, gateway, now=NOW, send=send)  # type: ignore[arg-type]

        assert result.alerted == 0
        assert send.messages == []

    def test_a_read_only_licence_is_not_expiring(self, db_session: Session) -> None:
        gateway = FakeGateway(
            reports=[_license(state="subscription_expired", days_left=0, read_only=True)]
        )
        send = Recorder()

        result = check_license(db_session, gateway, now=NOW, send=send)  # type: ignore[arg-type]

        assert result.alerted == 0

    def test_the_same_window_is_quiet_for_a_week(self, db_session: Session) -> None:
        gateway = FakeGateway(reports=[_license(), _license(), _license(), _license()])
        send = Recorder()

        check_license(db_session, gateway, now=NOW, send=send)  # type: ignore[arg-type]
        soon = check_license(  # type: ignore[arg-type]
            db_session, gateway, now=NOW + timedelta(days=6), send=send
        )
        week = check_license(  # type: ignore[arg-type]
            db_session, gateway, now=NOW + timedelta(days=7), send=send
        )

        assert soon.alerted == 0
        assert week.alerted == 1
        assert len(send.messages) == 2

    def test_a_renewed_licence_starts_a_new_cycle(self, db_session: Session) -> None:
        renewed = _license(
            subscription_ends_on="2027-01-05",
            days_left=26,
        )
        gateway = FakeGateway(reports=[_license(), renewed])
        send = Recorder()

        check_license(db_session, gateway, now=NOW, send=send)  # type: ignore[arg-type]
        again = check_license(  # type: ignore[arg-type]
            db_session, gateway, now=NOW + timedelta(hours=1), send=send
        )

        assert again.alerted == 1
        assert len(send.messages) == 2
        row = db_session.get(LicenseAlertState, 1)
        assert row is not None and row.expires_on == "2027-01-05"

    def test_a_failed_send_is_retried(self, db_session: Session) -> None:
        gateway = FakeGateway(reports=[_license(), _license()])

        first = check_license(db_session, gateway, now=NOW, send=Recorder(result=False))  # type: ignore[arg-type]
        row = db_session.get(LicenseAlertState, 1)
        assert first.alerted == 0
        assert row is not None and row.last_alerted_at is None

        working = Recorder(result=True)
        second = check_license(db_session, gateway, now=NOW, send=working)  # type: ignore[arg-type]

        assert second.alerted == 1
        assert len(working.messages) == 1

    def test_no_telegram_still_records_the_snapshot(self, db_session: Session) -> None:
        gateway = FakeGateway(reports=[_license()])

        result = check_license(db_session, gateway, now=NOW)  # type: ignore[arg-type]

        assert result.alerted == 0
        row = db_session.get(LicenseAlertState, 1)
        assert row is not None
        assert row.state == "active"
        assert row.days_left == 22
        assert row.last_alerted_at is None

    def test_a_store_without_the_app_is_quiet(self, db_session: Session) -> None:
        gateway = FakeGateway(reports=[GatewayLicense(available=False, checked_at=NOW.isoformat())])
        send = Recorder()

        result = check_license(db_session, gateway, now=NOW, send=send)  # type: ignore[arg-type]

        assert result.available is False
        assert result.alerted == 0
        assert send.messages == []

    def test_a_gateway_failure_propagates(self, db_session: Session) -> None:
        gateway = FakeGateway(fail=True)

        with pytest.raises(GatewayError):
            check_license(db_session, gateway, now=NOW)  # type: ignore[arg-type]


class TestAlertText:
    def test_arabic_active_licence(self) -> None:
        text = build_alert_text(_license())

        assert text.startswith("⚠️ الترخيص ينتهي خلال 22 يومًا")
        assert "2026-12-31" in text
        assert "Dukkan Customer" in text

    def test_trial_has_its_own_message(self) -> None:
        text = build_alert_text(
            _license(state="trial", subscription_ends_on=None, trial_ends_on="2026-12-31")
        )

        assert "الفترة التجريبية" in text
        assert "2026-12-31" in text

    def test_grace_has_its_own_message(self) -> None:
        text = build_alert_text(_license(state="grace", in_grace=True, days_left=9))

        assert "فترة السماح" in text

    def test_english_is_used_when_asked(self) -> None:
        text = build_alert_text(_license(), language="en")

        assert text.startswith("⚠️ The licence expires in 22 days")
        assert "Customer: Dukkan Customer" in text


class TestAdminEndpoints:
    @pytest.fixture
    def gateway_override(
        self, monkeypatch: pytest.MonkeyPatch, db_session: Session
    ) -> Generator[FakeGateway, None, None]:
        fake = FakeGateway(reports=[_license()])
        monkeypatch.setenv("TELEGRAM_OWNER_CHAT_ID", "555")
        monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
        get_settings.cache_clear()

        from cloud_api.main import app
        from cloud_api.routers import license as license_router

        app.dependency_overrides[get_gateway_client] = lambda: fake
        monkeypatch.setattr(
            license_router, "build_telegram_client", lambda settings: FakeTelegram()
        )
        try:
            yield fake
        finally:
            app.dependency_overrides.pop(get_gateway_client, None)
            get_settings.cache_clear()

    def test_staff_cannot_read_or_run_the_check(
        self, client: TestClient, db_session: Session, gateway_override: FakeGateway
    ) -> None:
        staff = _add_user(db_session, "staff@dukkan.example.com", "staff")

        assert client.get("/admin/license", headers=_headers(staff)).status_code == 403
        assert client.post("/admin/license/check", headers=_headers(staff)).status_code == 403

    def test_the_admin_sees_the_snapshot_after_a_check(
        self, client: TestClient, db_session: Session, gateway_override: FakeGateway
    ) -> None:
        admin = _add_user(db_session, "admin@dukkan.example.com", "admin")

        checked = client.post("/admin/license/check", headers=_headers(admin))
        assert checked.status_code == 200, checked.text
        assert checked.json()["alerted"] == 1

        listed = client.get("/admin/license", headers=_headers(admin))
        assert listed.status_code == 200
        body = listed.json()
        assert body["state"] == "active"
        assert body["days_left"] == 22
        assert body["customer"] == "Dukkan Customer"
        assert body["last_alerted_at"] is not None

    def test_a_gateway_failure_is_reported_as_bad_gateway(
        self, client: TestClient, db_session: Session, gateway_override: FakeGateway
    ) -> None:
        admin = _add_user(db_session, "admin@dukkan.example.com", "admin")
        gateway_override.fail = True

        response = client.post("/admin/license/check", headers=_headers(admin))

        assert response.status_code == 502

    def test_the_check_is_audited_when_it_speaks(
        self, client: TestClient, db_session: Session, gateway_override: FakeGateway
    ) -> None:
        admin = _add_user(db_session, "admin@dukkan.example.com", "admin")

        client.post("/admin/license/check", headers=_headers(admin))

        actions = [row.action for row in db_session.scalars(select(AuditLog))]
        assert "telegram.alert_sent" in actions


class FakeTelegram:
    def __init__(self) -> None:
        self.messages: list[tuple[int | str, str]] = []

    def send_message(
        self,
        chat_id: int | str,
        text: str,
        *,
        reply_markup: dict[str, object] | None = None,
        disable_preview: bool = True,
    ) -> int:
        self.messages.append((chat_id, text))
        return len(self.messages)

    def close(self) -> None:
        return None


def _add_user(db: Session, email: str, role: str = "staff") -> User:
    user = User(email=email, password_hash="x", role=role, mfa_enabled=role == "owner")
    db.add(user)
    db.commit()
    return user


def _headers(user: User) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(user.id, user.email, user.role)}"}


def test_the_snapshot_is_empty_before_the_first_poll(db_session: Session) -> None:
    snapshot = current_license(db_session)

    assert snapshot.available is False
    assert snapshot.state == ""
    assert snapshot.updated_at is None


def test_the_gateway_client_parses_the_store_answer() -> None:
    import httpx

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "available": True,
                "checked_at": NOW.isoformat(),
                "state": "active",
                "reason": "active",
                "read_only": False,
                "in_grace": False,
                "days_left": 22,
                "subscription_ends_on": "2026-12-31",
                "trial_ends_on": None,
                "lifetime": False,
                "customer": "Dukkan Customer",
                "edition": "pro",
                "license_id": "DUKKAN-EG-2026-0001",
                "grace_days": 14,
            },
        )

    with GatewayClient(
        "http://store.test", "token", transport=httpx.MockTransport(handler)
    ) as client:
        report = client.license()

    assert report.state == "active"
    assert report.days_left == 22
    assert report.subscription_ends_on == "2026-12-31"
    assert seen[0].url.path == "/gateway/license"
    assert seen[0].headers["authorization"] == "Bearer token"
