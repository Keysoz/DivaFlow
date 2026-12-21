"""Telegram admin bot endpoints (TASK-PUB-03).

Incoming updates arrive by webhook only (one process owns them, DEC-119). The
secret header Telegram sends is checked in constant time before any parsing;
without a configured secret every update is refused, so a half-configured bot
fails closed.
"""

from __future__ import annotations

import secrets
from collections.abc import Iterator

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from cloud_api.alerts import alert_owner
from cloud_api.audit import record_audit
from cloud_api.config import Settings, get_settings
from cloud_api.db import get_db
from cloud_api.deps import require_admin, require_owner
from cloud_api.gateway import GatewayClient
from cloud_api.models import TelegramUpdateLog, TelegramUser, User, utcnow
from cloud_api.schemas import (
    TelegramAlertOut,
    TelegramLinkRequest,
    TelegramStateOut,
    TelegramUpdate,
    TelegramUserOut,
    TelegramWebhookOut,
)
from cloud_api.telegram import handle_update
from cloud_api.telegram_client import TelegramClient, TelegramError, build_telegram_client

router = APIRouter(prefix="/telegram", tags=["telegram"])
admin_router = APIRouter(prefix="/admin/telegram", tags=["telegram"])


def _telegram_user_out(link: TelegramUser, user: User) -> TelegramUserOut:
    return TelegramUserOut(
        telegram_user_id=link.telegram_user_id,
        username=link.username,
        email=user.email,
        role=user.role,
        language=link.language,
        is_active=link.is_active,
        created_at=link.created_at,
    )


def _get_telegram_client(settings: Settings = Depends(get_settings)) -> Iterator[TelegramClient]:
    """Client for one admin request; 503 when the bot is not configured."""
    try:
        client = build_telegram_client(settings)
    except TelegramError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    try:
        yield client
    finally:
        client.close()


def _gateway_or_none(settings: Settings) -> GatewayClient | None:
    """The store gateway when configured; a button press must not crash without it."""
    if not settings.store_gateway_url:
        return None
    return GatewayClient(
        settings.store_gateway_url,
        settings.store_gateway_token.get_secret_value(),
        timeout=settings.store_gateway_timeout_seconds,
    )


@router.post("/webhook", response_model=TelegramWebhookOut)
def webhook(
    update: TelegramUpdate,
    request: Request,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> TelegramWebhookOut:
    """Receive one Telegram update. The secret header is required."""
    expected = settings.telegram_webhook_secret.get_secret_value()
    provided = request.headers.get("x-telegram-bot-api-secret-token", "")
    if not expected or not secrets.compare_digest(provided, expected):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="invalid webhook secret")

    try:
        client = build_telegram_client(settings)
    except TelegramError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    gateway = _gateway_or_none(settings)
    try:
        result = handle_update(db, update, client=client, gateway=gateway)
    finally:
        client.close()
        if gateway is not None:
            gateway.close()
    return TelegramWebhookOut(ok=True, duplicate=result.duplicate)


@admin_router.get("", response_model=TelegramStateOut)
def telegram_state(
    admin: User = Depends(require_admin), db: Session = Depends(get_db)
) -> TelegramStateOut:
    """Report what is configured, without ever returning the token or secret."""
    settings = get_settings()
    linked = int(
        db.scalar(select(func.count()).select_from(TelegramUser).where(TelegramUser.is_active)) or 0
    )
    last_update = db.scalar(select(func.max(TelegramUpdateLog.received_at)))
    return TelegramStateOut(
        bot_token_set=bool(settings.telegram_bot_token.get_secret_value()),
        webhook_secret_set=bool(settings.telegram_webhook_secret.get_secret_value()),
        owner_chat_id_set=bool(settings.telegram_owner_chat_id),
        linked_users=linked,
        last_update_at=last_update,
    )


@admin_router.get("/users", response_model=list[TelegramUserOut])
def list_links(
    admin: User = Depends(require_admin), db: Session = Depends(get_db)
) -> list[TelegramUserOut]:
    """List every linked Telegram account and its cloud role."""
    rows = db.execute(
        select(TelegramUser, User)
        .join(User, TelegramUser.user_id == User.id)
        .order_by(TelegramUser.telegram_user_id)
    ).all()
    return [_telegram_user_out(link, user) for link, user in rows]


@admin_router.post("/link", response_model=TelegramUserOut, status_code=201)
def link_user(
    payload: TelegramLinkRequest,
    request: Request,
    owner: User = Depends(require_owner),
    db: Session = Depends(get_db),
) -> TelegramUserOut:
    """Link a Telegram id to an existing cloud user (owner only)."""
    user = db.scalar(select(User).where(User.email == payload.email))
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    link = db.scalar(
        select(TelegramUser).where(TelegramUser.telegram_user_id == payload.telegram_user_id)
    )
    if link is None:
        link = TelegramUser(telegram_user_id=payload.telegram_user_id, language=payload.language)
        db.add(link)
    link.user_id = user.id
    link.language = payload.language
    link.is_active = True
    link.updated_at = utcnow()
    record_audit(
        db,
        actor=owner.email,
        action="telegram.user_linked",
        target=str(payload.telegram_user_id),
        detail=f"linked to {user.email}",
        request=request,
    )
    db.commit()
    return _telegram_user_out(link, user)


@admin_router.delete("/link/{telegram_user_id}", response_model=TelegramUserOut)
def unlink_user(
    telegram_user_id: int,
    request: Request,
    owner: User = Depends(require_owner),
    db: Session = Depends(get_db),
) -> TelegramUserOut:
    """Deactivate a link; the row stays for the audit trail."""
    link = db.scalar(select(TelegramUser).where(TelegramUser.telegram_user_id == telegram_user_id))
    if link is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Link not found")
    user = db.get(User, link.user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    link.is_active = False
    link.updated_at = utcnow()
    record_audit(
        db,
        actor=owner.email,
        action="telegram.user_unlinked",
        target=str(telegram_user_id),
        request=request,
    )
    db.commit()
    return _telegram_user_out(link, user)


@admin_router.post("/alert-test", response_model=TelegramAlertOut)
def alert_test(
    request: Request,
    owner: User = Depends(require_owner),
    db: Session = Depends(get_db),
    client: TelegramClient = Depends(_get_telegram_client),
) -> TelegramAlertOut:
    """Send one test alert to the owner chat and report whether it left."""
    delivered = alert_owner(db, client, "test")
    record_audit(
        db,
        actor=owner.email,
        action="telegram.alert_test",
        target="test",
        result="ok" if delivered else "error",
        request=request,
    )
    db.commit()
    return TelegramAlertOut(delivered=delivered)


@admin_router.post("/webhook")
def register_webhook(
    request: Request,
    owner: User = Depends(require_owner),
    db: Session = Depends(get_db),
    client: TelegramClient = Depends(_get_telegram_client),
) -> dict[str, object]:
    """Point Telegram at ``TELEGRAM_WEBHOOK_URL`` with the configured secret."""
    settings = get_settings()
    url = settings.telegram_webhook_url
    secret = settings.telegram_webhook_secret.get_secret_value()
    if not url:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="TELEGRAM_WEBHOOK_URL is not configured",
        )
    if not secret:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="TELEGRAM_WEBHOOK_SECRET is required for the webhook",
        )
    client.set_webhook(url, secret)
    record_audit(
        db, actor=owner.email, action="telegram.webhook_registered", target=url, request=request
    )
    db.commit()
    return {"registered": True, "url": url}


@admin_router.delete("/webhook")
def unregister_webhook(
    request: Request,
    owner: User = Depends(require_owner),
    db: Session = Depends(get_db),
    client: TelegramClient = Depends(_get_telegram_client),
) -> dict[str, object]:
    """Stop Telegram from delivering updates."""
    client.delete_webhook()
    record_audit(db, actor=owner.email, action="telegram.webhook_removed", request=request)
    db.commit()
    return {"registered": False}
