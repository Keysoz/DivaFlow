"""Transient-gateway retry in the config client (502 fix, DEC-145 follow-up).

A backend restart mid-run used to abort apply.py with an nginx 502 during
the property-setter fetch. The client now retries 502/503/504 and connection
errors with backoff, while real errors (403/404/417…) still fail immediately.
"""

from __future__ import annotations

import io
import json
import urllib.error

import pytest
from apply import ApiError, Client


class _Response:
    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def read(self) -> bytes:
        return b'{"data": []}'


class _FlakyOpener:
    """Raises the queued errors, then serves an empty JSON response."""

    def __init__(self, errors: list[Exception]) -> None:
        self.errors = list(errors)
        self.calls = 0

    def open(self, request: object, timeout: float | None = None) -> _Response:
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return _Response()


def _http_error(code: int) -> urllib.error.HTTPError:
    body = b"<html>502 Bad Gateway</html>" if code == 502 else b"error"
    return urllib.error.HTTPError(
        "http://erpnext pressure/api", code=code, msg="err", hdrs=None, fp=io.BytesIO(body)
    )


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    import apply

    monkeypatch.setattr(apply.time, "sleep", lambda seconds: None)


def _client(errors: list[Exception]) -> tuple[Client, _FlakyOpener]:
    client = Client(base="http://erpnext.local")
    opener = _FlakyOpener(errors)
    client.opener = opener  # type: ignore[assignment]
    return client, opener


def test_502s_are_retried_until_the_backend_is_back() -> None:
    client, opener = _client([_http_error(502), _http_error(502)])
    assert client.get("/api/resource/Property%20Setter") == {"data": []}
    assert opener.calls == 3


def test_connection_errors_are_retried() -> None:
    client, opener = _client([urllib.error.URLError("connection refused")])
    assert client.get("/api/resource/Item") == {"data": []}
    assert opener.calls == 2


def test_persistent_502_still_fails_after_backoff() -> None:
    client, opener = _client([_http_error(502)] * 10)
    with pytest.raises(ApiError) as excinfo:
        client.get("/api/resource/Item")
    assert excinfo.value.code == 502
    assert opener.calls == 6  # first try + five retries


def test_real_errors_fail_fast_without_retry() -> None:
    client, opener = _client([_http_error(403)])
    with pytest.raises(ApiError) as excinfo:
        client.get("/api/resource/Item")
    assert excinfo.value.code == 403
    assert opener.calls == 1


def test_retry_applies_to_writes_too() -> None:
    client, opener = _client([_http_error(503)])
    assert client.put("/api/resource/Item/X", {"value": "1"}) == {"data": []}
    assert opener.calls == 2
    assert json.loads(b"{}") == {}


def test_non_idempotent_post_can_opt_out_of_retry() -> None:
    client, opener = _client([_http_error(503)])
    with pytest.raises(ApiError) as excinfo:
        client.post("/api/resource/Stock%20Entry", {"items": []}, retry=False)
    assert excinfo.value.code == 503
    assert opener.calls == 1
