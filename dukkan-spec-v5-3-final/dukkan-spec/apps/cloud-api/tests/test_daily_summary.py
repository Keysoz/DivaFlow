"""The 21:00 daily summary: schedule, text and admin endpoints (DEC-126)."""

from __future__ import annotations

from collections.abc import Generator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from cloud_api.config import get_settings
from cloud_api.daily_summary import build_alert_text, check_daily_summary, current_daily_summary
from cloud_api.gateway import GatewayClient, GatewayError, get_gateway_client
from cloud_api.models import AuditLog, DailySummaryState, User
from cloud_api.schemas import GatewayDailySummary
from cloud_api.security import create_access_token

NOW = datetime(2026, 12, 10, 19, 0, tzinfo=UTC)  # 21:00 Cairo


def _report(**overrides: object) -> GatewayDailySummary:
    values: dict[str, object] = {
        "checked_at": NOW.isoformat(),
        "business_date": "2026-12-10",
        "currency": "EGP",
        "sales_total": "1150.50",
        "invoice_count": 2,
        "return_count": 1,
        "return_total": "100.00",
        "cash_collected": "850.00",
        "low_stock_count": 1,
        "out_of_stock_count": 1,
        "warehouses": ["Main Inventory - DD"],
        "missing_warehouses": [],
        "skipped_uom_items": 0,
    }
    values.update(overrides)
    return GatewayDailySummary(**values)  # type: ignore[arg-type]


@dataclass
class FakeGateway:
    reports: list[GatewayDailySummary] = field(default_factory=list)
    calls: int = 0
    fail: bool = False

    def daily_summary(self) -> GatewayDailySummary:
        self.calls += 1
        if self.fail:
            raise GatewayError("store is down")
        return self.reports.pop(0) if self.reports else _report()


@dataclass
class Recorder:
    messages: list[str] = field(default_factory=list)
    result: bool = True

    def __call__(self, text: str) -> bool:
        self.messages.append(text)
        return self.result


class TestSchedule:
    def test_before_21_cairo_the_store_is_not_polled(self, db_session: Session) -> None:
        gateway = FakeGateway()
        send = Recorder()

        result = check_daily_summary(
            db_session,
            gateway,  # type: ignore[arg-type]
            now=datetime(2026, 12, 10, 17, 0, tzinfo=UTC),  # 19:00 Cairo
            send=send,
        )

        assert result.due is False
        assert result.sent == 0
        assert gateway.calls == 0
        assert send.messages == []

    def test_at_21_cairo_it_sends_once(self, db_session: Session) -> None:
        gateway = FakeGateway(reports=[_report()])
        send = Recorder()

        result = check_daily_summary(db_session, gateway, now=NOW, send=send)  # type: ignore[arg-type]

        assert result.due is True
        assert result.sent == 1
        assert result.business_date == "2026-12-10"
        assert result.sales_total == "1150.50"
        assert len(send.messages) == 1
        row = db_session.get(DailySummaryState, 1)
        assert row is not None
        assert row.business_date == "2026-12-10"
        assert row.sent_at is not None

    def test_the_same_trading_date_is_not_sent_twice(self, db_session: Session) -> None:
        gateway = FakeGateway(reports=[_report(), _report()])
        send = Recorder()

        check_daily_summary(db_session, gateway, now=NOW, send=send)  # type: ignore[arg-type]
        again = check_daily_summary(  # type: ignore[arg-type]
            db_session, gateway, now=NOW + timedelta(minutes=10), send=send
        )

        assert again.sent == 0
        assert len(send.messages) == 1
        assert gateway.calls == 1

    def test_the_next_day_sends_again(self, db_session: Session) -> None:
        gateway = FakeGateway(
            reports=[_report(), _report(business_date="2026-12-11", sales_total="900.00")]
        )
        send = Recorder()

        check_daily_summary(db_session, gateway, now=NOW, send=send)  # type: ignore[arg-type]
        following = check_daily_summary(  # type: ignore[arg-type]
            db_session, gateway, now=NOW + timedelta(days=1), send=send
        )

        assert following.sent == 1
        assert len(send.messages) == 2

    def test_a_failed_send_is_retried(self, db_session: Session) -> None:
        gateway = FakeGateway(reports=[_report(), _report()])

        first = check_daily_summary(  # type: ignore[arg-type]
            db_session, gateway, now=NOW, send=Recorder(result=False)
        )
        row = db_session.get(DailySummaryState, 1)
        assert first.sent == 0
        assert row is not None and row.business_date == ""

        working = Recorder()
        second = check_daily_summary(  # type: ignore[arg-type]
            db_session, gateway, now=NOW + timedelta(minutes=5), send=working
        )

        assert second.sent == 1
        assert len(working.messages) == 1

    def test_no_telegram_still_records_the_numbers(self, db_session: Session) -> None:
        gateway = FakeGateway(reports=[_report()])

        result = check_daily_summary(db_session, gateway, now=NOW)  # type: ignore[arg-type]

        assert result.sent == 0
        row = db_session.get(DailySummaryState, 1)
        assert row is not None
        assert row.sales_total == "1150.50"
        assert row.low_stock_count == 1
        assert row.business_date == ""

    def test_a_gateway_failure_propagates(self, db_session: Session) -> None:
        with pytest.raises(GatewayError):
            check_daily_summary(db_session, FakeGateway(fail=True), now=NOW)  # type: ignore[arg-type]


class TestText:
    def test_arabic_has_the_four_numbers_and_returns(self) -> None:
        text = build_alert_text(_report())

        assert text.startswith("📊 ملخص يوم 2026-12-10")
        assert "المبيعات: 1,150.50 EGP" in text
        assert "عدد الفواتير: 2" in text
        assert "المرتجعات: 1 (100.00 EGP)" in text
        assert "النقد المحصل: 850.00 EGP" in text
        assert "أصناف ناقصة: 1" in text
        assert "غير متوفرة: 1" in text

    def test_no_returns_line_when_there_were_none(self) -> None:
        text = build_alert_text(_report(return_count=0, return_total="0"))

        assert "المرتجعات" not in text

    def test_english_is_used_when_asked(self) -> None:
        text = build_alert_text(_report(), language="en")

        assert text.startswith("📊 Daily summary for 2026-12-10")
        assert "Sales: 1,150.50 EGP" in text
        assert "Cash collected: 850.00 EGP" in text
        assert "Low items: 1" in text
        assert "Out of stock: 1" in text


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


class TestAdminEndpoints:
    @pytest.fixture
    def gateway_override(
        self, monkeypatch: pytest.MonkeyPatch, db_session: Session
    ) -> Generator[FakeGateway, None, None]:
        fake = FakeGateway(reports=[_report()])
        monkeypatch.setenv("TELEGRAM_OWNER_CHAT_ID", "555")
        monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
        get_settings.cache_clear()

        from cloud_api.main import app
        from cloud_api.routers import daily_summary as router

        app.dependency_overrides[get_gateway_client] = lambda: fake
        monkeypatch.setattr(router, "build_telegram_client", lambda settings: FakeTelegram())
        monkeypatch.setattr(router, "utcnow", lambda: NOW)
        try:
            yield fake
        finally:
            app.dependency_overrides.pop(get_gateway_client, None)
            get_settings.cache_clear()

    def test_staff_cannot_read_or_run_it(
        self, client: TestClient, db_session: Session, gateway_override: FakeGateway
    ) -> None:
        staff = _add_user(db_session, "staff@dukkan.example.com", "staff")

        assert client.get("/admin/daily-summary", headers=_headers(staff)).status_code == 403
        assert client.post("/admin/daily-summary/check", headers=_headers(staff)).status_code == 403

    def test_the_admin_sends_and_then_sees_the_numbers(
        self, client: TestClient, db_session: Session, gateway_override: FakeGateway
    ) -> None:
        admin = _add_user(db_session, "admin@dukkan.example.com", "admin")

        sent = client.post("/admin/daily-summary/check", headers=_headers(admin))
        assert sent.status_code == 200, sent.text
        assert sent.json()["sent"] == 1

        listed = client.get("/admin/daily-summary", headers=_headers(admin))
        assert listed.status_code == 200
        body = listed.json()
        assert body["business_date"] == "2026-12-10"
        assert body["sales_total"] == "1150.50"
        assert body["cash_collected"] == "850.00"
        assert body["low_stock_count"] == 1
        assert body["sent_at"] is not None

    def test_a_gateway_failure_is_reported_as_bad_gateway(
        self, client: TestClient, db_session: Session, gateway_override: FakeGateway
    ) -> None:
        admin = _add_user(db_session, "admin@dukkan.example.com", "admin")
        gateway_override.fail = True

        response = client.post("/admin/daily-summary/check", headers=_headers(admin))

        assert response.status_code == 502

    def test_the_send_is_audited(
        self, client: TestClient, db_session: Session, gateway_override: FakeGateway
    ) -> None:
        admin = _add_user(db_session, "admin@dukkan.example.com", "admin")

        client.post("/admin/daily-summary/check", headers=_headers(admin))

        actions = [row.action for row in db_session.scalars(select(AuditLog))]
        assert "telegram.alert_sent" in actions


def test_the_snapshot_is_empty_before_the_first_summary(db_session: Session) -> None:
    snapshot = current_daily_summary(db_session)

    assert snapshot.business_date is None
    assert snapshot.sales_total == "0"
    assert snapshot.sent_at is None


def test_the_gateway_client_parses_the_store_answer() -> None:
    import httpx

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_report().model_dump())

    with GatewayClient(
        "http://store.test", "token", transport=httpx.MockTransport(handler)
    ) as client:
        report = client.daily_summary()

    assert report.business_date == "2026-12-10"
    assert report.sales_total == "1150.50"
    assert report.low_stock_count == 1
    assert seen[0].url.path == "/gateway/daily-summary"
    assert seen[0].headers["authorization"] == "Bearer token"


def _add_user(db: Session, email: str, role: str = "staff") -> User:
    user = User(email=email, password_hash="x", role=role, mfa_enabled=role == "owner")
    db.add(user)
    db.commit()
    return user


def _headers(user: User) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(user.id, user.email, user.role)}"}
