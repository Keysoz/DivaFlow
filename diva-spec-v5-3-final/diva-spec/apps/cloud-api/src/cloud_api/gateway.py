"""HTTP client for the store gateway over the Link (TASK-PUB-02).

The cloud never talks to ERPNext directly: every store read goes through
``local-api`` with the shared service token. Calls are deliberately one-shot;
the caller turns a failure into a link health signal, and the reconcile is the
correctness backstop for anything missed while the link was down.
"""

from __future__ import annotations

from collections.abc import Generator

import httpx
from fastapi import Depends

from cloud_api.config import Settings, get_settings
from cloud_api.schemas import (
    GatewayChangesPage,
    GatewayDailySummary,
    GatewayHealthResponse,
    GatewayLargeDocumentsPage,
    GatewayLicense,
    GatewayLowStockPage,
)


class GatewayError(RuntimeError):
    """A gateway call failed or the gateway is not configured."""


class GatewayClient:
    """Typed HTTP client for the local-api gateway endpoints."""

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        timeout: float = 10.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not base_url:
            raise GatewayError("STORE_GATEWAY_URL is not configured")
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        self._http = httpx.Client(
            base_url=base_url.rstrip("/"),
            timeout=timeout,
            headers=headers,
            transport=transport,
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> GatewayClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def health(self) -> GatewayHealthResponse:
        """Ask the store whether the link is up."""
        payload = self._get("/gateway/health")
        return GatewayHealthResponse.model_validate(payload)

    def changes(
        self,
        *,
        cursor: str | None = None,
        full: bool = False,
        offset: int = 0,
        limit: int = 200,
    ) -> GatewayChangesPage:
        """Fetch one page of the catalog change feed."""
        params: dict[str, str | int] = {"limit": max(1, min(limit, 500)), "offset": max(0, offset)}
        if cursor:
            params["cursor"] = cursor
        if full:
            params["full"] = "true"
        payload = self._get("/gateway/changes", params=params)
        return GatewayChangesPage.model_validate(payload)

    def low_stock(self) -> GatewayLowStockPage:
        """Ask the store which sellable warehouses are below threshold (ENH-I-02)."""
        payload = self._get("/gateway/low-stock")
        return GatewayLowStockPage.model_validate(payload)

    def daily_summary(self) -> GatewayDailySummary:
        """Read one trading day's numbers from the store (DEC-126)."""
        payload = self._get("/gateway/daily-summary")
        return GatewayDailySummary.model_validate(payload)

    def license(self) -> GatewayLicense:
        """Read the store's licence snapshot (DEC-124)."""
        payload = self._get("/gateway/license")
        return GatewayLicense.model_validate(payload)

    def large_documents(
        self,
        *,
        doctype: str | None = None,
        since: str | None = None,
        limit: int = 200,
    ) -> GatewayLargeDocumentsPage:
        """Fetch submitted documents above the store's threshold (DEC-123).

        ``doctype`` narrows the feed so each document type keeps its own cursor.
        ``since`` is that cursor; without it the store returns the newest rows so
        the caller can seed without alerting on history.
        """
        params: dict[str, str | int] = {"limit": max(1, min(limit, 500))}
        if doctype:
            params["doctype"] = doctype
        if since:
            params["since"] = since
        payload = self._get("/gateway/large-documents", params=params)
        return GatewayLargeDocumentsPage.model_validate(payload)

    def _get(self, path: str, params: dict[str, str | int] | None = None) -> object:
        try:
            response = self._http.get(path, params=params)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise GatewayError(f"gateway request failed: {exc}") from exc
        try:
            return response.json()
        except ValueError as exc:
            raise GatewayError("gateway returned invalid JSON") from exc


def get_gateway_client(settings: Settings = Depends(get_settings)) -> Generator[GatewayClient]:
    """Yield a client for one request, then close it."""
    client = GatewayClient(
        settings.store_gateway_url,
        settings.store_gateway_token.get_secret_value(),
        timeout=settings.store_gateway_timeout_seconds,
    )
    try:
        yield client
    finally:
        client.close()
