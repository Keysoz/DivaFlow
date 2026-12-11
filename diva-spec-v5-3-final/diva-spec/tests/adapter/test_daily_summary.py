"""Adapter contract for the daily summary queries (DEC-126)."""

from __future__ import annotations

import json

import httpx
import pytest

from erpnext_adapter import ErpNextClient, ErpNextError


def _client(handler: httpx.MockTransport) -> ErpNextClient:
    # The adapter owns its httpx client; swap it for a mock transport so the
    # query is asserted without a store (and without a live socket).
    client = ErpNextClient("http://store.test", api_key="key", api_secret="secret")
    client._http = httpx.Client(base_url="http://store.test", transport=handler)
    return client


def test_sales_are_asked_for_one_posting_date_with_base_amounts() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "data": [
                    {"name": "ACC-SINV-1", "base_grand_total": 550.0, "is_return": 0},
                    {"name": "ACC-SINV-2", "base_grand_total": 100.0, "is_return": 1},
                ]
            },
        )

    with _client(httpx.MockTransport(handler)) as client:
        rows = client.get_sales_invoices_for_date("2026-12-10")

    assert [row["name"] for row in rows] == ["ACC-SINV-1", "ACC-SINV-2"]
    assert rows[0]["base_grand_total"] == "550.0"
    assert rows[1]["is_return"] == 1
    params = seen[0].url.params
    assert seen[0].url.path == "/api/resource/Sales Invoice"
    assert json.loads(params["filters"]) == [
        ["docstatus", "=", 1],
        ["posting_date", "=", "2026-12-10"],
    ]
    assert "base_grand_total" in json.loads(params["fields"])


def test_customer_payments_are_filtered_to_customers() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "data": [
                    {"name": "ACC-PAY-1", "payment_type": "Receive", "base_paid_amount": 900.0},
                ]
            },
        )

    with _client(httpx.MockTransport(handler)) as client:
        rows = client.get_customer_payments_for_date("2026-12-10")

    assert rows == [{"name": "ACC-PAY-1", "payment_type": "Receive", "base_paid_amount": "900.0"}]
    filters = json.loads(seen[0].url.params["filters"])
    assert ["party_type", "=", "Customer"] in filters


def test_the_company_currency_is_read_not_assumed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"default_currency": "EGP"}]})

    with _client(httpx.MockTransport(handler)) as client:
        assert client.get_company_currency() == "EGP"


def test_a_company_without_a_currency_is_an_explicit_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"default_currency": ""}]})

    with (
        _client(httpx.MockTransport(handler)) as client,
        pytest.raises(ErpNextError, match="default_currency"),
    ):
        client.get_company_currency()
