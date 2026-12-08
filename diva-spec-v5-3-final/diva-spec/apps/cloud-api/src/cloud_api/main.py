"""Diva cloud API (TASK-PUB-01)."""

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from starlette.responses import Response

from cloud_api.alerts import notify_link_change
from cloud_api.catalog import sync_tick
from cloud_api.config import get_settings
from cloud_api.db import Base, SessionLocal, engine
from cloud_api.gateway import GatewayClient
from cloud_api.routers import auth, catalog, health, telegram
from cloud_api.telegram_client import TelegramClient, TelegramError, build_telegram_client
from cloud_api.worker import run_store_sync_loop

settings = get_settings()
log = logging.getLogger("cloud_api.main")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
# httpx logs every request URL at INFO, and the Telegram Bot API puts the bot
# token in the path. Keep those libraries at WARNING so no secret reaches a log.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


def _store_sync_tick() -> None:
    client: TelegramClient | None = None
    if settings.telegram_bot_token.get_secret_value():
        try:
            client = build_telegram_client(settings)
        except TelegramError:
            log.exception("telegram client could not be built; continuing without alerts")
    try:
        with (
            SessionLocal() as db,
            GatewayClient(
                settings.store_gateway_url,
                settings.store_gateway_token.get_secret_value(),
                timeout=settings.store_gateway_timeout_seconds,
            ) as gateway,
        ):
            notify = (
                (lambda state: notify_link_change(db, client, state.state, state.detail))
                if client is not None
                else None
            )
            sync_tick(db, gateway, notify=notify)
    finally:
        if client is not None:
            client.close()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings.validate_for_runtime()
    if settings.environment == "dev" and settings.database_url.startswith("sqlite"):
        Base.metadata.create_all(bind=engine)
    stop: asyncio.Event | None = None
    task: asyncio.Task[None] | None = None
    if settings.link_watchdog_enabled and settings.store_gateway_url:
        stop = asyncio.Event()
        task = asyncio.create_task(
            run_store_sync_loop(
                interval=settings.link_check_interval_seconds,
                tick=_store_sync_tick,
                stop=stop,
            )
        )
    yield
    if task is not None and stop is not None:
        stop.set()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


app = FastAPI(title="Diva Cloud API", version="0.1.0", lifespan=lifespan)

if settings.cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
    )


@app.middleware("http")
async def security_headers(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    if request.url.path.startswith(("/auth", "/admin", "/telegram")):
        response.headers.setdefault("Cache-Control", "no-store")
    if settings.environment == "production":
        response.headers.setdefault(
            "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
        )
    return response


app.include_router(health.router)
app.include_router(auth.router)
app.include_router(auth.admin_router)
app.include_router(catalog.router)
app.include_router(telegram.router)
app.include_router(telegram.admin_router)
