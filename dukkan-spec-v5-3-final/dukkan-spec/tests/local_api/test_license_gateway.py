"""Licence snapshot gateway endpoint (DEC-124)."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient

from local_api.deps import get_client
from local_api.main import app

AUTH = {"Authorization": "Bearer test-token"}


class FakeErp:
    def __init__(self) -> None:
        self.status: dict[str, object] | None = {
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

    def get_license_status(self) -> dict[str, object] | None:
        return self.status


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


def test_the_snapshot_requires_the_service_token(gateway: Gateway) -> None:
    assert gateway.client.get("/gateway/license").status_code == 401


def test_the_snapshot_forwards_the_store_state(gateway: Gateway) -> None:
    response = gateway.client.get("/gateway/license", headers=AUTH)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["available"] is True
    assert body["state"] == "active"
    assert body["days_left"] == 22
    assert body["subscription_ends_on"] == "2026-12-31"
    assert body["customer"] == "Dukkan Customer"
    assert body["edition"] == "pro"
    assert body["checked_at"]


def test_a_lifetime_key_has_no_expiry(gateway: Gateway) -> None:
    gateway.erp.status = {
        "state": "active",
        "reason": "active",
        "lifetime": True,
        "days_left": None,
    }

    body = gateway.client.get("/gateway/license", headers=AUTH).json()

    assert body["lifetime"] is True
    assert body["days_left"] is None
    assert body["subscription_ends_on"] is None


def test_a_store_without_dukkan_guard_is_reported_not_failed(gateway: Gateway) -> None:
    gateway.erp.status = None

    response = gateway.client.get("/gateway/license", headers=AUTH)

    assert response.status_code == 200
    assert response.json()["available"] is False
    assert response.json()["state"] == ""
