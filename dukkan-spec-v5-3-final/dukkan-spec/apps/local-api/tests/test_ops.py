"""Ops write endpoints (E-12/E-13): receive/transfer/count/collect/expense.

A fake adapter client captures the ERPNext documents the endpoints
build, so these tests pin the document shapes (Update Stock receipt,
Material Transfer, Bin-valued reconciliation, FIFO collect, marked
expense JE) without a live site. Live contract coverage for the typed
adapter wrappers runs against staging (tests/adapter, nightly).
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient

from local_api.deps import get_client
from local_api.main import app

AUTH = {"Authorization": "Bearer test-token"}


class FakeOpsClient:
    """Records created documents; serves the reads the endpoints need."""

    def __init__(self) -> None:
        self.created: dict[str, list[dict[str, Any]]] = {
            "Purchase Invoice": [],
            "Stock Entry": [],
            "Stock Reconciliation": [],
            "Payment Entry": [],
            "Journal Entry": [],
        }
        self.items = {
            "DIV-1": {
                "item_code": "DIV-1",
                "stock_uom": "Dozen",
                "uoms": [
                    {"uom": "Dozen", "conversion_factor": 1},
                    {"uom": "Nos", "conversion_factor": Decimal("0.083333")},
                ],
            }
        }

    def get_item(self, item_code: str) -> dict[str, Any]:
        return self.items[item_code]

    def get_warehouses(self) -> list[dict[str, Any]]:
        return [
            {"name": "Stores - DSC"},
            {"name": "Shop - DSC"},
            {"name": "Goods In Transit - DSC"},
        ]

    def get_bin_valuation(self, item_code: str, warehouse: str) -> Decimal:
        return Decimal("120")

    def get_party_outstanding_invoices(self, party_type: str, party: str) -> list[dict[str, Any]]:
        return [
            {"name": "INV-1", "posting_date": "2026-12-01", "outstanding_amount": "290"},
            {"name": "INV-2", "posting_date": "2026-12-05", "outstanding_amount": "100"},
        ]

    def _create(self, doctype: str, doc: dict[str, Any]) -> dict[str, Any]:
        self.created[doctype].append(doc)
        return {"name": f"{doctype}-{len(self.created[doctype])}"}

    def create_purchase_invoice(self, doc: dict[str, Any]) -> dict[str, Any]:
        return self._create("Purchase Invoice", doc)

    def create_stock_entry(self, doc: dict[str, Any]) -> dict[str, Any]:
        return self._create("Stock Entry", doc)

    def create_stock_reconciliation(self, doc: dict[str, Any]) -> dict[str, Any]:
        return self._create("Stock Reconciliation", doc)

    def create_payment_entry(self, doc: dict[str, Any]) -> dict[str, Any]:
        return self._create("Payment Entry", doc)

    def create_journal_entry(self, doc: dict[str, Any]) -> dict[str, Any]:
        return self._create("Journal Entry", doc)


@pytest.fixture
def ops_client(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, FakeOpsClient]]:
    monkeypatch.setenv("LOCAL_API_TOKEN", "test-token")
    fake = FakeOpsClient()

    def override() -> Iterator[FakeOpsClient]:
        yield fake

    app.dependency_overrides[get_client] = override
    try:
        with TestClient(app) as tc:
            yield tc, fake
    finally:
        app.dependency_overrides.clear()


def test_ops_endpoints_require_token(ops_client: tuple[TestClient, FakeOpsClient]) -> None:
    client, _ = ops_client
    response = client.post(
        "/api/ops/count",
        json={"warehouse": "Stores - DSC", "items": [{"item_code": "DIV-1", "qty": "1"}]},
    )
    assert response.status_code in (401, 403)


def test_receive_builds_update_stock_purchase_invoice(
    ops_client: tuple[TestClient, FakeOpsClient],
) -> None:
    client, fake = ops_client
    response = client.post(
        "/api/ops/receive",
        headers=AUTH,
        json={
            "supplier": "Hima",
            "warehouse": "Stores - DSC",
            "bill_no": "B-1",
            "items": [{"item_code": "DIV-1", "qty": "2", "rate": "120"}],
        },
    )
    assert response.status_code == 200, response.text
    doc = fake.created["Purchase Invoice"][0]
    assert doc["update_stock"] == 1
    assert doc["items"][0]["warehouse"] == "Stores - DSC"
    assert doc["items"][0]["qty"] == 2.0


def test_receive_rejects_fractional_dozen(
    ops_client: tuple[TestClient, FakeOpsClient],
) -> None:
    client, fake = ops_client
    response = client.post(
        "/api/ops/receive",
        headers=AUTH,
        json={
            "supplier": "Hima",
            "warehouse": "Stores - DSC",
            "items": [{"item_code": "DIV-1", "qty": "1.5", "rate": "120"}],
        },
    )
    assert response.status_code == 422
    assert fake.created["Purchase Invoice"] == []


def test_receive_payment_requires_explicit_accounts(
    ops_client: tuple[TestClient, FakeOpsClient],
) -> None:
    client, _ = ops_client
    response = client.post(
        "/api/ops/receive",
        headers=AUTH,
        json={
            "supplier": "Hima",
            "warehouse": "Stores - DSC",
            "items": [{"item_code": "DIV-1", "qty": "1", "rate": "120"}],
            "paid_amount": "50",
        },
    )
    assert response.status_code == 422


def test_transfer_via_in_transit_creates_two_entries(
    ops_client: tuple[TestClient, FakeOpsClient],
) -> None:
    client, fake = ops_client
    response = client.post(
        "/api/ops/transfer",
        headers=AUTH,
        json={
            "from_warehouse": "Stores - DSC",
            "to_warehouse": "Shop - DSC",
            "via_in_transit": True,
            "items": [{"item_code": "DIV-1", "qty": "3"}],
        },
    )
    assert response.status_code == 200, response.text
    entries = fake.created["Stock Entry"]
    assert len(entries) == 2
    assert entries[0]["to_warehouse"] == "Goods In Transit - DSC"
    assert entries[1]["from_warehouse"] == "Goods In Transit - DSC"
    assert entries[0]["stock_entry_type"] == "Material Transfer"


def test_transfer_same_warehouse_rejected(ops_client: tuple[TestClient, FakeOpsClient]) -> None:
    client, _ = ops_client
    response = client.post(
        "/api/ops/transfer",
        headers=AUTH,
        json={
            "from_warehouse": "Stores - DSC",
            "to_warehouse": "Stores - DSC",
            "items": [{"item_code": "DIV-1", "qty": "1"}],
        },
    )
    assert response.status_code == 422


def test_count_uses_bin_valuation(ops_client: tuple[TestClient, FakeOpsClient]) -> None:
    client, fake = ops_client
    response = client.post(
        "/api/ops/count",
        headers=AUTH,
        json={"warehouse": "Stores - DSC", "items": [{"item_code": "DIV-1", "qty": "7"}]},
    )
    assert response.status_code == 200, response.text
    doc = fake.created["Stock Reconciliation"][0]
    assert doc["items"][0]["valuation_rate"] == 120.0
    assert doc["items"][0]["warehouse"] == "Stores - DSC"


def test_collect_allocates_oldest_first(ops_client: tuple[TestClient, FakeOpsClient]) -> None:
    client, fake = ops_client
    response = client.post(
        "/api/ops/collect",
        headers=AUTH,
        json={
            "party_type": "Customer",
            "party": "Ahmed Ramadan",
            "amount": "300",
            "party_account": "Debtors - DSC",
            "cash_account": "Cash - DSC",
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["allocations"] == [
        {"invoice": "INV-1", "allocated": "290.00"},
        {"invoice": "INV-2", "allocated": "10.00"},
    ]
    doc = fake.created["Payment Entry"][0]
    assert doc["payment_type"] == "Receive"
    assert doc["paid_from"] == "Debtors - DSC"
    assert doc["paid_to"] == "Cash - DSC"


def test_collect_overpayment_rejected(ops_client: tuple[TestClient, FakeOpsClient]) -> None:
    client, fake = ops_client
    response = client.post(
        "/api/ops/collect",
        headers=AUTH,
        json={
            "party_type": "Customer",
            "party": "Ahmed Ramadan",
            "amount": "9999",
            "party_account": "Debtors - DSC",
            "cash_account": "Cash - DSC",
        },
    )
    assert response.status_code == 422
    assert fake.created["Payment Entry"] == []


def test_expense_builds_marked_journal_entry(
    ops_client: tuple[TestClient, FakeOpsClient],
) -> None:
    client, fake = ops_client
    response = client.post(
        "/api/ops/expense",
        headers=AUTH,
        json={
            "account": "Packaging - DSC",
            "paid_from": "Cash - DSC",
            "amount": "25.50",
            "category": "Packaging",
            "remark": "boxes",
        },
    )
    assert response.status_code == 200, response.text
    doc = fake.created["Journal Entry"][0]
    assert doc["user_remark"].startswith("DUKKAN-EXPENSE:Packaging")
    debit, credit = doc["accounts"]
    assert debit["debit_in_account_currency"] == 25.5
    assert credit["credit_in_account_currency"] == 25.5
