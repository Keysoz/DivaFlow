"""Adapter contract for the large-document query (DEC-123)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from erpnext_adapter import ErpNextClient


def _client() -> ErpNextClient:
    # Constructing with an API token does not open a connection, so the
    # validation below runs without a store.
    return ErpNextClient("http://localhost:8080", api_key="key", api_secret="secret")


def test_an_unsupported_doctype_is_refused_before_any_request() -> None:
    with pytest.raises(ValueError, match="unsupported large-document doctype"):
        _client().get_large_documents("Item", since=None, threshold=Decimal("50000"))
