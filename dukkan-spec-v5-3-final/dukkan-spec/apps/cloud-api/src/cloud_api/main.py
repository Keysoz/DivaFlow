"""Dukkan cloud API (TASK-PUB-01)."""

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from starlette.responses import Response

from cloud_api.alerts import alert_owner, notify_link_change, owner_language
from cloud_api.catalog import sync_tick
from cloud_api.config import get_settings
from cloud_api.daily_summary import check_daily_summary
from cloud_api.db import Base, SessionLocal, engine
from cloud_api.documents import check_documents
from cloud_api.gateway import GatewayClient
from cloud_api.license_alerts import check_license
from cloud_api.rate_limit import RateLimitMiddleware
from cloud_api.routers import (
    auth,
    catalog,
    daily_summary,
    documents,
    health,
    license,
    stock,
    telegram,
)
from cloud_api.stock import check_stock
from cloud_api.telegram_client import TelegramClient, TelegramError, build_telegram_client
from cloud_api.telegram_polling import build_poll_tick, run_telegram_polling
from cloud_api.worker import run_periodic_loop

settings = get_settings()
log = logging.getLogger("cloud_api.main")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
# httpx logs every request URL at INFO, and the Telegram Bot API puts the bot
# token in the path. Keep those libraries at WARNING so no secret reaches a log.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

if settings.sentry_dsn.get_secret_value():
    try:
        import sentry_sdk

        sentry_sdk.init(
            dsn=settings.sentry_dsn.get_secret_value(),
            environment=settings.environment,
            traces_sample_rate=0.1,
        )
    except Exception:
        log.warning("sentry init failed; continuing without error reporting")


def _telegram_client_or_none() -> TelegramClient | None:
    """A bot client when a token is configured; alerts are optional."""
    if not settings.telegram_bot_token.get_secret_value():
        return None
    try:
        return build_telegram_client(settings)
    except TelegramError:
        log.exception("telegram client could not be built; continuing without alerts")
        return None


def _store_sync_tick() -> None:
    client = _telegram_client_or_none()
    try:
        with SessionLocal() as db, _gateway_factory() as gateway:
            notify = (
                (lambda state: notify_link_change(db, client, state.state, state.detail))
                if client is not None
                else None
            )
            sync_tick(db, gateway, notify=notify)
    finally:
        if client is not None:
            client.close()


def _stock_tick() -> None:
    """Poll the store for low stock and alert the owner (ENH-I-02)."""
    client = _telegram_client_or_none()
    try:
        with SessionLocal() as db, _gateway_factory() as gateway:
            send = (
                (lambda text: alert_owner(db, client, "stock_low", text=text))
                if client is not None
                else None
            )
            check_stock(db, gateway, language=owner_language(db), send=send)
    finally:
        if client is not None:
            client.close()


def _documents_tick() -> None:
    """Poll the store for documents above threshold and alert the owner (DEC-123)."""
    client = _telegram_client_or_none()
    try:
        with SessionLocal() as db, _gateway_factory() as gateway:
            send = (
                (lambda text: alert_owner(db, client, "large_document", text=text))
                if client is not None
                else None
            )
            check_documents(db, gateway, language=owner_language(db), send=send)
    finally:
        if client is not None:
            client.close()


def _license_tick() -> None:
    """Read the store licence and warn the owner when expiry is due (DEC-124)."""
    client = _telegram_client_or_none()
    try:
        with SessionLocal() as db, _gateway_factory() as gateway:
            send = (
                (lambda text: alert_owner(db, client, "license_expiry", text=text))
                if client is not None
                else None
            )
            check_license(db, gateway, language=owner_language(db), send=send)
    finally:
        if client is not None:
            client.close()


def _daily_summary_tick() -> None:
    """Send the 21:00 Cairo summary once per trading day (DEC-126)."""
    client = _telegram_client_or_none()
    try:
        with SessionLocal() as db, _gateway_factory() as gateway:
            send = (
                (lambda text: alert_owner(db, client, "daily_summary", text=text))
                if client is not None
                else None
            )
            check_daily_summary(
                db,
                gateway,
                language=owner_language(db),
                hour=settings.daily_summary_hour,
                send=send,
            )
    finally:
        if client is not None:
            client.close()


def _gateway_factory() -> GatewayClient:
    """A gateway client per poll iteration (only built when the URL is set)."""
    return GatewayClient(
        settings.store_gateway_url,
        settings.store_gateway_token.get_secret_value(),
        timeout=settings.store_gateway_timeout_seconds,
    )


async def _run_poller() -> None:
    """Dev-only long polling (DEC-120); production stays webhook-only."""
    try:
        client = build_telegram_client(settings)
    except TelegramError:
        log.exception("TELEGRAM_BOT_TOKEN is missing; telegram polling is off")
        return
    try:
        tick = build_poll_tick(
            SessionLocal,
            client,
            _gateway_factory if settings.store_gateway_url else None,
            timeout=settings.telegram_poll_timeout_seconds,
        )
        await run_telegram_polling(
            client=client,
            tick=tick,
            stop=asyncio.Event(),
            poll_timeout=settings.telegram_poll_timeout_seconds,
        )
    finally:
        client.close()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings.validate_for_runtime()
    if settings.environment == "dev" and settings.database_url.startswith("sqlite"):
        Base.metadata.create_all(bind=engine)
    stop: asyncio.Event | None = None
    task: asyncio.Task[None] | None = None
    stock_task: asyncio.Task[None] | None = None
    document_task: asyncio.Task[None] | None = None
    license_task: asyncio.Task[None] | None = None
    summary_task: asyncio.Task[None] | None = None
    poller: asyncio.Task[None] | None = None
    if settings.link_watchdog_enabled and settings.store_gateway_url:
        stop = asyncio.Event()
        task = asyncio.create_task(
            run_periodic_loop(
                interval=settings.link_check_interval_seconds,
                tick=_store_sync_tick,
                stop=stop,
                name="store sync",
            )
        )
    if settings.stock_alerts_enabled and settings.store_gateway_url:
        stock_task = asyncio.create_task(
            run_periodic_loop(
                interval=settings.stock_alert_interval_minutes * 60,
                tick=_stock_tick,
                stop=asyncio.Event(),
                name="low stock",
            )
        )
    if settings.large_document_alerts_enabled and settings.store_gateway_url:
        document_task = asyncio.create_task(
            run_periodic_loop(
                interval=settings.large_document_alert_interval_minutes * 60,
                tick=_documents_tick,
                stop=asyncio.Event(),
                name="large documents",
            )
        )
    if settings.license_alerts_enabled and settings.store_gateway_url:
        license_task = asyncio.create_task(
            run_periodic_loop(
                interval=settings.license_alert_interval_hours * 3600,
                tick=_license_tick,
                stop=asyncio.Event(),
                name="license expiry",
            )
        )
    if settings.daily_summary_enabled and settings.store_gateway_url:
        summary_task = asyncio.create_task(
            run_periodic_loop(
                interval=settings.daily_summary_interval_minutes * 60,
                tick=_daily_summary_tick,
                stop=asyncio.Event(),
                name="daily summary",
            )
        )
    if settings.telegram_polling_enabled:
        poller = asyncio.create_task(_run_poller())
    yield
    if summary_task is not None:
        summary_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await summary_task
    if license_task is not None:
        license_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await license_task
    if document_task is not None:
        document_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await document_task
    if stock_task is not None:
        stock_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await stock_task
    if poller is not None:
        poller.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await poller
    if task is not None and stop is not None:
        stop.set()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


app = FastAPI(title="Dukkan Cloud API", version="0.1.0", lifespan=lifespan)

if settings.cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
    )

app.add_middleware(RateLimitMiddleware)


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
app.include_router(stock.router)
app.include_router(documents.router)
app.include_router(license.router)
app.include_router(daily_summary.router)
app.include_router(telegram.router)
app.include_router(telegram.admin_router)
