"""Large-document gateway endpoint (DEC-123)."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from local_api.deps import get_client
from local_api.main import app
from local_api.settings import get_settings

AUTH = {"Authorization": "Bearer test-token"}


class FakeErp:
    """Records the arguments the endpoint hands to the ERPNext adapter."""

    def __init__(self) -> None:
        self.documents: dict[str, list[dict[str, object]]] = {
            "Sales Invoice": [
                {
                    "doctype": "Sales Invoice",
                    "name": "ACC-SINV-2026-00001",
                    "total": "550.00",
                    "currency": "EGP",
                    "posting_date": "2026-12-05",
                    "posting_time": "10:15:00",
                    "modified": "2026-12-05 10:15:30.000000",
                    "party": "Hima",
                    "party_name": "Hima",
                },
                {
                    "doctype": "Sales Invoice",
                    "name": "ACC-SINV-2026-00002",
                    "total": "75000.00",
                    "currency": "EGP",
                    "posting_date": "2026-12-06",
                    "posting_time": "12:00:00",
                    "modified": "2026-12-06 12:00:05.000000",
                    "party": "CUST-1",
                    "party_name": "Big Buyer",
                },
            ],
            "Purchase Receipt": [
                {
                    "doctype": "Purchase Receipt",
                    "name": "MAT-PRE-2026-00001",
                    "total": "60000.00",
                    "currency": "EGP",
                    "posting_date": "2026-12-07",
                    "posting_time": "09:00:00",
                    "modified": "2026-12-07 09:00:10.000000",
                    "party": "SUP-1",
                    "party_name": "Supplier One",
                }
            ],
        }
        self.calls: list[dict[str, object]] = []

    def get_large_documents(
        self,
        doctype: str,
        *,
        since: str | None,
        threshold: Decimal,
        limit: int = 200,
        newest_first: bool = False,
    ) -> list[dict[str, object]]:
        self.calls.append(
            {
                "doctype": doctype,
                "since": since,
                "threshold": threshold,
                "limit": limit,
                "newest_first": newest_first,
            }
        )
        return [dict(row) for row in self.documents.get(doctype, [])]


@dataclass
class Gateway:
    client: TestClient
    erp: FakeErp
    calls: list[str] = field(default_factory=list)


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> Iterator[Gateway]:
    monkeypatch.setenv("LOCAL_API_TOKEN", "test-token")
    monkeypatch.delenv("LARGE_SALE_THRESHOLD", raising=False)
    monkeypatch.delenv("LARGE_PURCHASE_THRESHOLD", raising=False)
    get_settings.cache_clear()
    erp = FakeErp()

    def override() -> Iterator[FakeErp]:
        yield erp

    app.dependency_overrides[get_client] = override
    with TestClient(app) as client:
        yield Gateway(client=client, erp=erp)
    app.dependency_overrides.clear()
    get_settings.cache_clear()


def test_the_feed_requires_the_service_token(gateway: Gateway) -> None:
    assert gateway.client.get("/gateway/large-documents").status_code == 401


def test_only_the_sales_invoice_is_watched_by_default(gateway: Gateway) -> None:
    response = gateway.client.get("/gateway/large-documents", headers=AUTH)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["thresholds"] == {"Sales Invoice": "50000"}
    assert [doc["doctype"] for doc in body["documents"]] == ["Sales Invoice"] * 2
    assert [call["doctype"] for call in gateway.erp.calls] == ["Sales Invoice"]


def test_the_default_sale_threshold_is_sent_to_the_adapter(gateway: Gateway) -> None:
    gateway.client.get("/gateway/large-documents", headers=AUTH)

    assert gateway.erp.calls[0]["threshold"] == Decimal("50000")


def test_the_cursor_is_the_newest_modified_stamp(gateway: Gateway) -> None:
    body = gateway.client.get("/gateway/large-documents", headers=AUTH).json()

    assert body["cursor"] == "2026-12-06 12:00:05.000000"


def test_a_since_asks_for_the_oldest_rows_first(gateway: Gateway) -> None:
    gateway.client.get(
        "/gateway/large-documents",
        params={"since": "2026-12-05 10:15:30.000000"},
        headers=AUTH,
    )

    assert gateway.erp.calls[0]["since"] == "2026-12-05 10:15:30.000000"
    assert gateway.erp.calls[0]["newest_first"] is False


def test_without_since_the_newest_rows_are_seeded(gateway: Gateway) -> None:
    gateway.client.get("/gateway/large-documents", headers=AUTH)

    assert gateway.erp.calls[0]["since"] is None
    assert gateway.erp.calls[0]["newest_first"] is True


def test_the_purchase_threshold_can_be_switched_on(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LARGE_PURCHASE_THRESHOLD", "40000")
    get_settings.cache_clear()

    body = gateway.client.get("/gateway/large-documents", headers=AUTH).json()

    assert body["thresholds"] == {"Sales Invoice": "50000", "Purchase Receipt": "40000"}
    assert {doc["doctype"] for doc in body["documents"]} == {"Sales Invoice", "Purchase Receipt"}
    assert [call["doctype"] for call in gateway.erp.calls] == ["Sales Invoice", "Purchase Receipt"]


def test_a_blank_sale_threshold_turns_the_rule_off(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LARGE_SALE_THRESHOLD", "")
    get_settings.cache_clear()

    body = gateway.client.get("/gateway/large-documents", headers=AUTH).json()

    assert body["thresholds"] == {}
    assert body["documents"] == []
    assert gateway.erp.calls == []


def test_the_documents_are_sorted_by_modified(gateway: Gateway) -> None:
    body = gateway.client.get("/gateway/large-documents", headers=AUTH).json()

    stamps = [doc["modified"] for doc in body["documents"]]
    assert stamps == sorted(stamps)


def test_a_doctype_filter_returns_one_feed_and_keeps_the_switch_state(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LARGE_PURCHASE_THRESHOLD", "40000")
    get_settings.cache_clear()

    body = gateway.client.get(
        "/gateway/large-documents", params={"doctype": "Sales Invoice"}, headers=AUTH
    ).json()

    assert body["thresholds"] == {"Sales Invoice": "50000", "Purchase Receipt": "40000"}
    assert {doc["doctype"] for doc in body["documents"]} == {"Sales Invoice"}
    assert [call["doctype"] for call in gateway.erp.calls] == ["Sales Invoice"]


def test_a_filtered_purchase_feed_is_off_by_default(gateway: Gateway) -> None:
    body = gateway.client.get(
        "/gateway/large-documents", params={"doctype": "Purchase Receipt"}, headers=AUTH
    ).json()

    assert body["thresholds"] == {"Sales Invoice": "50000"}
    assert body["documents"] == []
    assert gateway.erp.calls == []


def test_a_doctype_filter_keeps_its_own_cursor(gateway: Gateway) -> None:
    gateway.client.get(
        "/gateway/large-documents",
        params={"doctype": "Sales Invoice", "since": "2026-12-05 00:00:00.000000"},
        headers=AUTH,
    )

    assert gateway.erp.calls == [
        {
            "doctype": "Sales Invoice",
            "since": "2026-12-05 00:00:00.000000",
            "threshold": Decimal("50000"),
            "limit": 200,
            "newest_first": False,
        }
    ]
