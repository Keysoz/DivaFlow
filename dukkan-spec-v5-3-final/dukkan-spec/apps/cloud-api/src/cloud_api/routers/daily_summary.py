"""Admin endpoints for the 21:00 daily summary (DEC-126)."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from cloud_api.alerts import alert_owner, owner_language
from cloud_api.config import get_settings
from cloud_api.daily_summary import check_daily_summary, current_daily_summary
from cloud_api.db import get_db
from cloud_api.deps import require_admin
from cloud_api.gateway import GatewayClient, GatewayError, get_gateway_client
from cloud_api.models import User, utcnow
from cloud_api.schemas import DailySummaryCheckOut, DailySummaryOut
from cloud_api.telegram_client import TelegramClient, TelegramError, build_telegram_client

router = APIRouter(prefix="/admin/daily-summary", tags=["daily-summary"])


def _owner_sender(db: Session, client: TelegramClient) -> Callable[[str], bool]:
    def send(text: str) -> bool:
        return alert_owner(db, client, "daily_summary", text=text)

    return send


@router.get("", response_model=DailySummaryOut)
def daily_summary_state(
    admin: User = Depends(require_admin), db: Session = Depends(get_db)
) -> DailySummaryOut:
    """Return the last daily summary that left."""
    return current_daily_summary(db)


@router.post("/check", response_model=DailySummaryCheckOut)
def run_check(
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    gateway: GatewayClient = Depends(get_gateway_client),
) -> DailySummaryCheckOut:
    """Send the summary now when it is due; otherwise report why it waited."""
    telegram: TelegramClient | None = None
    try:
        try:
            telegram = build_telegram_client(get_settings())
        except TelegramError:
            telegram = None
        send = _owner_sender(db, telegram) if telegram is not None else None
        try:
            return check_daily_summary(
                db,
                gateway,
                now=utcnow(),
                language=owner_language(db),
                hour=get_settings().daily_summary_hour,
                send=send,
            )
        except GatewayError as exc:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
    finally:
        if telegram is not None:
            telegram.close()
