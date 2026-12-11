"""Daily summary gateway endpoint (DEC-126)."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from local_api.deps import get_client
from local_api.main import app

AUTH = {"Authorization": "Bearer test-token"}
NOW = datetime(2026, 12, 10, 19, 0, tzinfo=UTC)  # 21:00 Cairo


class FakeErp:
    def __init__(self) -> None:
        self.currency = "EGP"
        self.invoices: list[dict[str, object]] = [
            {"name": "ACC-SINV-1", "base_grand_total": "1000.00", "is_return": 0},
            {"name": "ACC-SINV-2", "base_grand_total": "250.50", "is_return": 0},
            {"name": "ACC-SINV-3", "base_grand_total": "100.00", "is_return": 1},
        ]
        self.payments: list[dict[str, object]] = [
            {"name": "ACC-PAY-1", "payment_type": "Receive", "base_paid_amount": "900.00"},
            {"name": "ACC-PAY-2", "payment_type": "Pay", "base_paid_amount": "50.00"},
        ]
        self.dates: list[str] = []

    def get_sales_invoices_for_date(self, posting_date: str) -> list[dict[str, object]]:
        self.dates.append(posting_date)
        return self.invoices

    def get_customer_payments_for_date(self, posting_date: str) -> list[dict[str, object]]:
        return self.payments

    def get_company_currency(self) -> str:
        return self.currency

    def get_warehouses(self) -> list[dict[str, object]]:
        return [{"name": "Main Inventory - DD"}, {"name": "Shop - DD"}]

    def get_bin_rows(self, warehouses: list[str]) -> list[dict[str, object]]:
        return [
            {
                "item_code": "LOW-1",
                "warehouse": "Main Inventory - DD",
                "actual_qty": 30,
                "stock_uom": "Nos",
            },
            {
                "item_code": "OUT-1",
                "warehouse": "Shop - DD",
                "actual_qty": 0,
                "stock_uom": "Nos",
            },
            {
                "item_code": "OK-1",
                "warehouse": "Shop - DD",
                "actual_qty": 400,
                "stock_uom": "Nos",
            },
        ]

    def get_item_stock_meta(self, item_codes: list[str]) -> dict[str, dict[str, object]]:
        return {code: {"name": code, "item_name": code, "stock_uom": "Nos"} for code in item_codes}

    def get_reorder_levels(
        self, item_codes: list[str], warehouses: list[str]
    ) -> dict[tuple[str, str], Decimal]:
        return {}


class FixedDatetime(datetime):
    @classmethod
    def now(cls, tz: object = None) -> datetime:  # type: ignore[override]
        return NOW


@dataclass
class Gateway:
    client: TestClient
    erp: FakeErp


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> Iterator[Gateway]:
    monkeypatch.setenv("LOCAL_API_TOKEN", "test-token")
    monkeypatch.setenv("LOW_STOCK_WAREHOUSES", "Main Inventory,Shop")
    monkeypatch.setattr("local_api.main.datetime", FixedDatetime)
    erp = FakeErp()

    def override() -> Iterator[FakeErp]:
        yield erp

    app.dependency_overrides[get_client] = override
    with TestClient(app) as client:
        yield Gateway(client=client, erp=erp)
    app.dependency_overrides.clear()


def test_the_summary_requires_the_service_token(gateway: Gateway) -> None:
    assert gateway.client.get("/gateway/daily-summary").status_code == 401


def test_the_numbers_are_the_cairo_day_totals(gateway: Gateway) -> None:
    response = gateway.client.get("/gateway/daily-summary", headers=AUTH)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["business_date"] == "2026-12-10"
    assert body["currency"] == "EGP"
    assert body["sales_total"] == "1150.50"
    assert body["invoice_count"] == 2
    assert body["return_count"] == 1
    assert body["return_total"] == "100.00"
    assert body["cash_collected"] == "850.00"
    assert body["low_stock_count"] == 1
    assert body["out_of_stock_count"] == 1
    assert body["warehouses"] == ["Main Inventory - DD", "Shop - DD"]
    assert gateway.erp.dates == ["2026-12-10"]


def test_the_money_is_a_decimal_string_not_a_float(gateway: Gateway) -> None:
    body = gateway.client.get("/gateway/daily-summary", headers=AUTH).json()

    assert isinstance(body["sales_total"], str)
    assert isinstance(body["cash_collected"], str)
    assert body["sales_total"] == "1150.50"
