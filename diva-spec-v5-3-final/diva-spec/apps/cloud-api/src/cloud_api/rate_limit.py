"""Per-IP fixed-window rate limiting for auth/admin paths (PUB-01).

Complements the per-account login failure limiting in the auth router:
this caps raw attempt volume per client IP (credential stuffing across
accounts, bootstrap probing) before any handler runs. Counts live in
process memory — correct for the single-instance deployment; a
multi-instance deployment must move this to the shared store.
"""

from __future__ import annotations

import time

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from cloud_api.audit import _client_ip
from cloud_api.config import get_settings

AUTH_PATH_PREFIXES = ("/auth/", "/admin/")
WINDOW_SECONDS = 60


class FixedWindowLimiter:
    """Counts hits per key per fixed minute window; resettable for tests."""

    def __init__(self) -> None:
        self._counts: dict[tuple[str, int], int] = {}

    def reset(self) -> None:
        self._counts.clear()

    def hit(self, key: str, limit: int, *, now: float | None = None) -> bool:
        """Record one hit; True when the caller is still within ``limit``."""
        bucket = int((time.time() if now is None else now) // WINDOW_SECONDS)
        stale = [k for k in self._counts if k[1] < bucket - 1]
        for stale_key in stale:
            del self._counts[stale_key]
        count = self._counts.get((key, bucket), 0) + 1
        self._counts[(key, bucket)] = count
        return count <= limit


limiter = FixedWindowLimiter()


class RateLimitMiddleware:
    """ASGI middleware: 429 beyond the per-minute limit on auth/admin paths."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        settings = get_settings()
        path = str(scope.get("path", ""))
        if (
            not settings.rate_limit_enabled
            or not path.startswith(AUTH_PATH_PREFIXES)
        ):
            await self.app(scope, receive, send)
            return
        request = Request(scope, receive=receive)
        key = _client_ip(request) or "unknown"
        if limiter.hit(key, settings.rate_limit_auth_per_minute):
            await self.app(scope, receive, send)
            return
        response = JSONResponse(
            status_code=429,
            content={"detail": "Too many requests; retry in a minute"},
            headers={"Retry-After": str(WINDOW_SECONDS)},
        )
        await response(scope, receive, send)
