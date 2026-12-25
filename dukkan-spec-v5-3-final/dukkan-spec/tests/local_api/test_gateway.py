"""Gateway change feed for the cloud link (TASK-PUB-02)."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient

from local_api.deps import get_client
from local_api.main import app

AUTH = {"Authorization": "Bearer test-token"}

ROWS = [
    {
        "name": "P001",
        "item_code": "P001",
        "item_name": "First",
        "item_group": "Accessories",
        "stock_uom": "Nos",
        "is_stock_item": 1,
        "has_batch_no": 0,
        "has_serial_no": 0,
        "description": "first item",
        "image": None,
        "modified": "2026-12-06 10:00:00.000000",
    },
    {
        "name": "P002",
        "item_code": "P002",
        "item_name": "Second",
        "item_group": "Accessories",
        "stock_uom": "Nos",
        "is_stock_item": 1,
        "has_batch_no": 0,
        "has_serial_no": 0,
        "description": "second item",
        "image": "/files/p002.png",
        "modified": "2026-12-06 11:00:00.000000",
    },
    {
        "name": "P003",
        "item_code": "P003",
        "item_name": "Third",
        "item_group": "Accessories",
        "stock_uom": "Nos",
        "is_stock_item": 1,
        "has_batch_no": 0,
        "has_serial_no": 0,
        "description": "third item",
        "image": None,
        "modified": "2026-12-06 12:00:00.000000",
    },
]


class FakeErp:
    def __init__(self) -> None:
        self.delta_calls: list[tuple[str | None, int]] = []
        self.page_calls: list[tuple[int, int]] = []

    def get_items_changed_since(
        self, since: str | None, limit: int = 200
    ) -> list[dict[str, object]]:
        self.delta_calls.append((since, limit))
        rows = [row for row in ROWS if since is None or str(row["modified"]) > since]
        return rows[:limit]

    def get_items_page(self, limit: int = 200, offset: int = 0) -> list[dict[str, object]]:
        self.page_calls.append((limit, offset))
        return ROWS[offset : offset + limit]


@dataclass
class Gateway:
    client: TestClient
    erp: FakeErp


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


def test_gateway_health_requires_the_service_token(gateway: Gateway) -> None:
    assert gateway.client.get("/gateway/health").status_code == 401
    response = gateway.client.get("/gateway/health", headers=AUTH)
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "dukkan-local-api"}


def test_delta_feed_uses_the_cursor_and_returns_the_newest_timestamp(gateway: Gateway) -> None:
    response = gateway.client.get(
        "/gateway/changes",
        params={"cursor": "2026-12-06 10:00:00.000000"},
        headers=AUTH,
    )
    assert response.status_code == 200
    body = response.json()
    assert [item["item_code"] for item in body["items"]] == ["P002", "P003"]
    assert body["cursor"] == "2026-12-06 12:00:00.000000"
    assert body["full"] is False
    assert body["has_more"] is False
    assert gateway.erp.delta_calls == [("2026-12-06 10:00:00.000000", 200)]


def test_delta_feed_maps_item_fields(gateway: Gateway) -> None:
    response = gateway.client.get("/gateway/changes", headers=AUTH)
    item = response.json()["items"][1]
    assert item == {
        "item_code": "P002",
        "item_name": "Second",
        "item_group": "Accessories",
        "stock_uom": "Nos",
        "is_stock_item": True,
        "has_batch_no": False,
        "has_serial_no": False,
        "description": "second item",
        "image": "/files/p002.png",
        "modified": "2026-12-06 11:00:00.000000",
    }


def test_full_reconcile_pages_by_offset(gateway: Gateway) -> None:
    response = gateway.client.get(
        "/gateway/changes", params={"full": "true", "offset": 1, "limit": 1}, headers=AUTH
    )
    body = response.json()
    assert [item["item_code"] for item in body["items"]] == ["P002"]
    assert body["full"] is True
    assert body["has_more"] is True
    assert gateway.erp.page_calls == [(1, 1)]


def test_full_reconcile_last_page_has_no_more(gateway: Gateway) -> None:
    response = gateway.client.get(
        "/gateway/changes", params={"full": "true", "offset": 2, "limit": 2}, headers=AUTH
    )
    body = response.json()
    assert [item["item_code"] for item in body["items"]] == ["P003"]
    assert body["has_more"] is False


def test_limit_is_clamped_to_five_hundred(gateway: Gateway) -> None:
    gateway.client.get("/gateway/changes", params={"limit": 1000}, headers=AUTH)
    assert gateway.erp.delta_calls[-1][1] == 500


def test_feed_rejects_a_missing_token(gateway: Gateway) -> None:
    assert gateway.client.get("/gateway/changes").status_code == 401
