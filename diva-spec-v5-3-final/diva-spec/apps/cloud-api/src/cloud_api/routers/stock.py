"""Owner/admin endpoints for low-stock state and alerts (ENH-I-02)."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from cloud_api.alerts import alert_owner, owner_language
from cloud_api.config import get_settings
from cloud_api.db import get_db
from cloud_api.deps import require_admin
from cloud_api.gateway import GatewayClient, GatewayError, get_gateway_client
from cloud_api.models import User, utcnow
from cloud_api.schemas import StockAlertOut, StockCheckOut
from cloud_api.stock import check_stock, list_alerts
from cloud_api.telegram_client import (
    TelegramClient,
    TelegramError,
    build_telegram_client,
)

router = APIRouter(prefix="/admin/stock", tags=["stock"])


def _owner_sender(db: Session, client: TelegramClient) -> Callable[[str], bool]:
    """Bind an owner message sender that audits like every other alert."""

    def send(text: str) -> bool:
        return alert_owner(db, client, "stock_low", text=text)

    return send


@router.get("", response_model=list[StockAlertOut])
def stock_state(
    admin: User = Depends(require_admin), db: Session = Depends(get_db)
) -> list[StockAlertOut]:
    """Return the current low-stock state, out-of-stock first."""
    return list_alerts(db)


@router.post("/check", response_model=StockCheckOut)
def run_check(
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    gateway: GatewayClient = Depends(get_gateway_client),
) -> StockCheckOut:
    """Poll the store now and alert the owner for anything newly low."""
    telegram: TelegramClient | None = None
    try:
        try:
            telegram = build_telegram_client(get_settings())
        except TelegramError:
            # No bot token: still record the state, just do not speak.
            telegram = None
        send = _owner_sender(db, telegram) if telegram is not None else None
        try:
            return check_stock(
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
