"""Owner/admin endpoints for large-document alerts (DEC-123)."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from cloud_api.alerts import alert_owner, owner_language
from cloud_api.config import get_settings
from cloud_api.db import get_db
from cloud_api.deps import require_admin
from cloud_api.documents import check_documents, list_documents
from cloud_api.gateway import GatewayClient, GatewayError, get_gateway_client
from cloud_api.models import User, utcnow
from cloud_api.schemas import DocumentAlertOut, LargeDocumentCheckOut
from cloud_api.telegram_client import (
    TelegramClient,
    TelegramError,
    build_telegram_client,
)

router = APIRouter(prefix="/admin/documents", tags=["documents"])


def _owner_sender(db: Session, client: TelegramClient) -> Callable[[str], bool]:
    """Bind an owner message sender that audits like every other alert."""

    def send(text: str) -> bool:
        return alert_owner(db, client, "large_document", text=text)

    return send


@router.get("", response_model=list[DocumentAlertOut])
def document_state(
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    limit: int = 100,
) -> list[DocumentAlertOut]:
    """Return the documents already reported to the owner, newest first."""
    return list_documents(db, limit=limit)


@router.post("/check", response_model=LargeDocumentCheckOut)
def run_check(
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    gateway: GatewayClient = Depends(get_gateway_client),
) -> LargeDocumentCheckOut:
    """Poll the store now and alert the owner for anything new above threshold."""
    telegram: TelegramClient | None = None
    try:
        try:
            telegram = build_telegram_client(get_settings())
        except TelegramError:
            # No bot token: still advance nothing we cannot report, just do not speak.
            telegram = None
        send = _owner_sender(db, telegram) if telegram is not None else None
        try:
            return check_documents(
                db,
                gateway,
                now=utcnow(),
                language=owner_language(db),
                send=send,
            )
        except GatewayError as exc:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
    finally:
        if telegram is not None:
            telegram.close()
