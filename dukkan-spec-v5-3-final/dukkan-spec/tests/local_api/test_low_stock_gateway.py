"""Low-stock gateway endpoint (ENH-I-02)."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from local_api.deps import get_client
from local_api.main import app

AUTH = {"Authorization": "Bearer test-token"}

AVAILABLE = [
    "Main Inventory - DD",
    "Shop - DD",
    "Gallery - DD",
    "Returns and Defects - DD",
]


class FakeErp:
    def __init__(self) -> None:
        self.bin_warehouses: list[list[str]] = []
        self.warehouses: list[dict[str, object]] = [{"name": name} for name in AVAILABLE]
        self.bins: list[dict[str, object]] = [
            {
                "item_code": "RD-123",
                "warehouse": "Main Inventory - DD",
                "actual_qty": 30,
                "stock_uom": "Nos",
            },
            {
                "item_code": "RD-123",
                "warehouse": "Shop - DD",
                "actual_qty": 400,
                "stock_uom": "Nos",
            },
            {
                "item_code": "RD-999",
                "warehouse": "Shop - DD",
                "actual_qty": 500,
                "stock_uom": "Nos",
            },
        ]
        self.meta: dict[str, dict[str, object]] = {
            "RD-123": {"name": "RD-123", "item_name": "ASD", "stock_uom": "Nos"},
            "RD-999": {"name": "RD-999", "item_name": "Healthy", "stock_uom": "Nos"},
        }
        self.reorder: list[dict[str, object]] = []
        self.reorder_calls: list[tuple[list[str], list[str]]] = []

    def get_warehouses(self) -> list[dict[str, object]]:
        return self.warehouses

    def get_bin_rows(self, warehouses: list[str]) -> list[dict[str, object]]:
        self.bin_warehouses.append(list(warehouses))
        return [row for row in self.bins if row["warehouse"] in warehouses]

    def get_item_stock_meta(self, item_codes: list[str]) -> dict[str, dict[str, object]]:
        return {code: self.meta[code] for code in item_codes if code in self.meta}

    def get_reorder_levels(
        self, item_codes: list[str], warehouses: list[str]
    ) -> dict[tuple[str, str], Decimal]:
        self.reorder_calls.append((list(item_codes), list(warehouses)))
        return {
            (str(row["parent"]), str(row["warehouse"])): Decimal(str(row["level"]))
            for row in self.reorder
        }


@dataclass
class Gateway:
    client: TestClient
    erp: FakeErp
    calls: list[str] = field(default_factory=list)


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> Iterator[Gateway]:
    monkeypatch.setenv("LOCAL_API_TOKEN", "test-token")
    erp = FakeErp()

    def override() -> Iterator[FakeErp]:
        yield erp

    app.dependency_overrides[get_client] = override
    with TestClient(app) as client:
        yield Gateway(client=client, erp=erp)
    app.dependency_overrides.clear()


def test_the_report_requires_the_service_token(gateway: Gateway) -> None:
    assert gateway.client.get("/gateway/low-stock").status_code == 401


def test_a_low_warehouse_lists_the_sibling_stock(gateway: Gateway) -> None:
    response = gateway.client.get(
        "/gateway/low-stock", params={"warehouses": "Main Inventory,Shop"}, headers=AUTH
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["warehouses"] == ["Main Inventory - DD", "Shop - DD"]
    assert body["missing_warehouses"] == []
    assert len(body["items"]) == 1
    item = body["items"][0]
    assert item["item_code"] == "RD-123"
    assert item["warehouse"] == "Main Inventory - DD"
    assert item["qty"] == "30"
    assert item["threshold"] == "120"
    assert item["state"] == "low"
    assert item["other_warehouses"] == [{"warehouse": "Shop - DD", "qty": "400"}]


def test_a_healthy_warehouse_is_not_reported(gateway: Gateway) -> None:
    response = gateway.client.get("/gateway/low-stock", params={"warehouses": "Shop"}, headers=AUTH)

    assert response.json()["items"] == []


def test_a_renamed_warehouse_is_reported_not_ignored(gateway: Gateway) -> None:
    response = gateway.client.get(
        "/gateway/low-stock", params={"warehouses": "Main Inventory,Branch 2"}, headers=AUTH
    )

    assert response.json()["missing_warehouses"] == ["Branch 2"]


def test_gallery_and_returns_are_never_queried(gateway: Gateway) -> None:
    gateway.client.get(
        "/gateway/low-stock", params={"warehouses": "Main Inventory,Shop"}, headers=AUTH
    )

    assert gateway.erp.bin_warehouses == [["Main Inventory - DD", "Shop - DD"]]


def test_an_unsupported_uom_is_skipped_and_counted(gateway: Gateway) -> None:
    gateway.erp.bins = [
        {"item_code": "C-1", "warehouse": "Shop - DD", "actual_qty": 1, "stock_uom": "Nos"}
    ]
    gateway.erp.meta = {"C-1": {"name": "C-1", "item_name": "Cream", "stock_uom": "kilogram"}}

    body = gateway.client.get(
        "/gateway/low-stock", params={"warehouses": "Shop"}, headers=AUTH
    ).json()

    assert body["items"] == []
    assert body["skipped_uom_items"] == 1


def test_an_item_override_replaces_the_default(gateway: Gateway) -> None:
    gateway.erp.reorder = [
        {"parent": "RD-999", "warehouse": "Shop - DD", "level": 600},
    ]

    body = gateway.client.get(
        "/gateway/low-stock", params={"warehouses": "Shop"}, headers=AUTH
    ).json()

    assert [item["item_code"] for item in body["items"]] == ["RD-999"]
    assert body["items"][0]["threshold"] == "600"


def test_a_dozen_item_is_compared_in_dozens(gateway: Gateway) -> None:
    gateway.erp.bins = [
        {"item_code": "D-1", "warehouse": "Shop - DD", "actual_qty": 4, "stock_uom": "Dozen"}
    ]
    gateway.erp.meta = {"D-1": {"name": "D-1", "item_name": "Boxes", "stock_uom": "Dozen"}}

    body = gateway.client.get(
        "/gateway/low-stock", params={"warehouses": "Shop"}, headers=AUTH
    ).json()

    assert body["items"][0]["qty"] == "4"
    assert body["items"][0]["threshold"] == "10"


def test_an_out_of_stock_warehouse_is_marked_out(gateway: Gateway) -> None:
    gateway.erp.bins = [
        {"item_code": "RD-123", "warehouse": "Shop - DD", "actual_qty": 0, "stock_uom": "Nos"}
    ]

    body = gateway.client.get(
        "/gateway/low-stock", params={"warehouses": "Shop"}, headers=AUTH
    ).json()

    assert body["items"][0]["state"] == "out"
