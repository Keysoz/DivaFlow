"""Low-stock polling, alert cadence and admin endpoints (ENH-I-02)."""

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
from cloud_api.models import AuditLog, StockAlert, User
from cloud_api.schemas import (
    GatewayLowStockPage,
    GatewayStockItem,
    GatewayWarehouseQty,
)
from cloud_api.security import create_access_token
from cloud_api.stock import build_alert_text, check_stock, list_alerts

NOW = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)


def _item(
    item_code: str = "RD-123",
    *,
    item_name: str = "ASD",
    stock_uom: str = "Nos",
    warehouse: str = "Main Inventory - DD",
    qty: str = "30",
    threshold: str = "120",
    state: str = "low",
    others: tuple[tuple[str, str], ...] = (("Shop - DD", "400"),),
) -> GatewayStockItem:
    return GatewayStockItem(
        item_code=item_code,
        item_name=item_name,
        stock_uom=stock_uom,
        warehouse=warehouse,
        qty=qty,
        threshold=threshold,
        state=state,  # type: ignore[arg-type]
        other_warehouses=[GatewayWarehouseQty(warehouse=n, qty=q) for n, q in others],
    )


def _page(*items: GatewayStockItem, missing: tuple[str, ...] = ()) -> GatewayLowStockPage:
    return GatewayLowStockPage(
        checked_at=NOW.isoformat(),
        warehouses=["Main Inventory - DD", "Shop - DD"],
        missing_warehouses=list(missing),
        items=list(items),
    )


@dataclass
class FakeGateway:
    pages: list[GatewayLowStockPage] = field(default_factory=list)
    calls: int = 0
    fail: bool = False

    def low_stock(self) -> GatewayLowStockPage:
        self.calls += 1
        if self.fail:
            raise GatewayError("store is down")
        return self.pages.pop(0) if self.pages else _page()


@dataclass
class Recorder:
    messages: list[str] = field(default_factory=list)
    result: bool = True

    def __call__(self, text: str) -> bool:
        self.messages.append(text)
        return self.result


def _add_user(db: Session, email: str, role: str = "staff") -> User:
    user = User(email=email, password_hash="x", role=role, mfa_enabled=role == "owner")
    db.add(user)
    db.commit()
    return user


def _headers(user: User) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(user.id, user.email, user.role)}"}


class TestCheckStock:
    def test_the_first_run_alerts_every_low_item(self, db_session: Session) -> None:
        gateway = FakeGateway(pages=[_page(_item())])
        send = Recorder()

        result = check_stock(db_session, gateway, now=NOW, send=send)  # type: ignore[arg-type]

        assert result.low == 1
        assert result.alerted == 1
        assert len(send.messages) == 1
        assert "ASD" in send.messages[0]
        assert "Main Inventory - DD" in send.messages[0]

    def test_a_second_run_with_the_same_state_is_quiet(self, db_session: Session) -> None:
        gateway = FakeGateway(pages=[_page(_item()), _page(_item())])
        send = Recorder()

        check_stock(db_session, gateway, now=NOW, send=send)  # type: ignore[arg-type]
        second = check_stock(db_session, gateway, now=NOW + timedelta(minutes=15), send=send)  # type: ignore[arg-type]

        assert second.alerted == 0
        assert len(send.messages) == 1

    def test_a_repeat_after_a_day_speaks_again(self, db_session: Session) -> None:
        gateway = FakeGateway(pages=[_page(_item()), _page(_item())])
        send = Recorder()

        check_stock(db_session, gateway, now=NOW, send=send)  # type: ignore[arg-type]
        later = check_stock(db_session, gateway, now=NOW + timedelta(days=1), send=send)  # type: ignore[arg-type]

        assert later.alerted == 1
        assert len(send.messages) == 2

    def test_worsening_to_out_alerts_again(self, db_session: Session) -> None:
        gateway = FakeGateway(
            pages=[
                _page(_item(state="low")),
                _page(_item(state="out", qty="0")),
            ]
        )
        send = Recorder()

        check_stock(db_session, gateway, now=NOW, send=send)  # type: ignore[arg-type]
        second = check_stock(db_session, gateway, now=NOW + timedelta(minutes=15), send=send)  # type: ignore[arg-type]

        assert second.alerted == 1

    def test_a_recovery_is_silent_and_forgets_the_row(self, db_session: Session) -> None:
        gateway = FakeGateway(pages=[_page(_item()), _page()])
        send = Recorder()

        check_stock(db_session, gateway, now=NOW, send=send)  # type: ignore[arg-type]
        recovered = check_stock(db_session, gateway, now=NOW + timedelta(minutes=15), send=send)  # type: ignore[arg-type]

        assert recovered.low == 0
        assert recovered.alerted == 0
        assert db_session.scalars(select(StockAlert)).all() == []
        assert len(send.messages) == 1

    def test_a_failed_send_is_retried_on_the_next_run(self, db_session: Session) -> None:
        gateway = FakeGateway(pages=[_page(_item()), _page(_item())])
        failing = Recorder(result=False)

        first = check_stock(db_session, gateway, now=NOW, send=failing)  # type: ignore[arg-type]
        working = Recorder(result=True)
        second = check_stock(
            db_session,
            gateway,
            now=NOW + timedelta(minutes=15),
            send=working,  # type: ignore[arg-type]
        )

        assert first.alerted == 0
        assert second.alerted == 1

    def test_no_sender_still_records_the_state(self, db_session: Session) -> None:
        gateway = FakeGateway(pages=[_page(_item())])

        result = check_stock(db_session, gateway, now=NOW)  # type: ignore[arg-type]

        assert result.low == 1
        assert result.alerted == 0
        row = db_session.scalar(select(StockAlert))
        assert row is not None
        assert row.last_alerted_at is None

    def test_a_missing_warehouse_is_reported(self, db_session: Session) -> None:
        gateway = FakeGateway(pages=[_page(missing=("Branch 2",))])

        result = check_stock(db_session, gateway, now=NOW)  # type: ignore[arg-type]

        assert result.missing_warehouses == ["Branch 2"]


class TestAlertText:
    def test_arabic_is_the_default_and_shows_dozens(self) -> None:
        text = build_alert_text([_item(qty="30")], total=1)

        assert text.startswith("⚠️ مخزون منخفض")
        assert "2.5 دستة" in text  # 30 Nos is 2.5 Dozens

    def test_the_other_warehouses_are_in_the_message(self) -> None:
        text = build_alert_text([_item()], total=1)

        assert "Shop - DD: 33.33 دستة" in text or "Shop - DD: 33.3" in text

    def test_a_dozen_item_is_not_divided_again(self) -> None:
        text = build_alert_text([_item(stock_uom="Dozen", qty="4", threshold="10")], total=1)

        assert "4 دستة" in text

    def test_english_is_used_when_asked(self) -> None:
        text = build_alert_text([_item()], total=1, language="en")

        assert text.startswith("⚠️ Low stock")
        assert "Dozen" in text

    def test_a_long_list_is_summarised(self) -> None:
        items = [_item(item_code=f"SKU-{i}") for i in range(15)]

        text = build_alert_text(items, total=len(items))

        assert text.count("•") == 10
        assert "5" in text


class TestAdminEndpoints:
    @pytest.fixture
    def gateway_override(
        self, monkeypatch: pytest.MonkeyPatch, db_session: Session
    ) -> Generator[FakeGateway, None, None]:
        fake = FakeGateway(pages=[_page(_item())])
        monkeypatch.setenv("TELEGRAM_OWNER_CHAT_ID", "555")
        monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
        get_settings.cache_clear()

        from cloud_api.main import app
        from cloud_api.routers import stock as stock_router

        app.dependency_overrides[get_gateway_client] = lambda: fake
        monkeypatch.setattr(stock_router, "build_telegram_client", lambda settings: FakeTelegram())
        try:
            yield fake
        finally:
            app.dependency_overrides.pop(get_gateway_client, None)
            get_settings.cache_clear()

    def test_staff_cannot_read_or_run_the_check(
        self, client: TestClient, db_session: Session, gateway_override: FakeGateway
    ) -> None:
        staff = _add_user(db_session, "staff@dukkan.example.com", "staff")

        assert client.get("/admin/stock", headers=_headers(staff)).status_code == 403
        assert client.post("/admin/stock/check", headers=_headers(staff)).status_code == 403

    def test_the_admin_sees_the_state_after_a_check(
        self, client: TestClient, db_session: Session, gateway_override: FakeGateway
    ) -> None:
        admin = _add_user(db_session, "admin@dukkan.example.com", "admin")

        checked = client.post("/admin/stock/check", headers=_headers(admin))
        assert checked.status_code == 200, checked.text
        assert checked.json()["low"] == 1

        listed = client.get("/admin/stock", headers=_headers(admin))
        assert listed.status_code == 200
        row = listed.json()[0]
        assert row["item_code"] == "RD-123"
        assert row["state"] == "low"
        assert row["qty"] == "30"

    def test_a_gateway_failure_is_reported_as_bad_gateway(
        self, client: TestClient, db_session: Session, gateway_override: FakeGateway
    ) -> None:
        admin = _add_user(db_session, "admin@dukkan.example.com", "admin")
        gateway_override.fail = True

        response = client.post("/admin/stock/check", headers=_headers(admin))

        assert response.status_code == 502

    def test_the_check_is_audited_when_it_speaks(
        self, client: TestClient, db_session: Session, gateway_override: FakeGateway
    ) -> None:
        admin = _add_user(db_session, "admin@dukkan.example.com", "admin")

        client.post("/admin/stock/check", headers=_headers(admin))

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


def test_the_state_is_sorted_with_out_first(db_session: Session) -> None:
    db_session.add_all(
        [
            StockAlert(
                item_code="LOW-1",
                item_name="Low",
                warehouse="Shop - DD",
                state="low",
                qty="5",
                threshold="120",
                updated_at=NOW,
            ),
            StockAlert(
                item_code="OUT-1",
                item_name="Out",
                warehouse="Shop - DD",
                state="out",
                qty="0",
                threshold="120",
                updated_at=NOW,
            ),
        ]
    )
    db_session.commit()

    assert [row.item_code for row in list_alerts(db_session)] == ["OUT-1", "LOW-1"]


def test_the_gateway_client_parses_the_store_answer() -> None:
    import httpx

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "checked_at": NOW.isoformat(),
                "warehouses": ["Shop - DD"],
                "missing_warehouses": [],
                "skipped_uom_items": 0,
                "items": [
                    {
                        "item_code": "RD-123",
                        "item_name": "ASD",
                        "stock_uom": "Nos",
                        "warehouse": "Shop - DD",
                        "qty": "30",
                        "threshold": "120",
                        "state": "low",
                        "other_warehouses": [{"warehouse": "Main Inventory - DD", "qty": "400"}],
                    }
                ],
            },
        )

    with GatewayClient(
        "http://store.test", "token", transport=httpx.MockTransport(handler)
    ) as client:
        page = client.low_stock()

    assert page.items[0].item_code == "RD-123"
    assert page.items[0].other_warehouses[0].qty == "400"
    assert seen[0].url.path == "/gateway/low-stock"
    assert seen[0].headers["authorization"] == "Bearer token"
