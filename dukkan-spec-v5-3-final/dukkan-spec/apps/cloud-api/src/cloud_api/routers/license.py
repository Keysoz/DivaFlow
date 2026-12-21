"""Owner/admin endpoints for licence expiry warnings (DEC-124)."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from cloud_api.alerts import alert_owner, owner_language
from cloud_api.config import get_settings
from cloud_api.db import get_db
from cloud_api.deps import require_admin
from cloud_api.gateway import GatewayClient, GatewayError, get_gateway_client
from cloud_api.license_alerts import check_license, current_license
from cloud_api.models import User, utcnow
from cloud_api.schemas import LicenseAlertOut, LicenseCheckOut
from cloud_api.telegram_client import TelegramClient, TelegramError, build_telegram_client

router = APIRouter(prefix="/admin/license", tags=["license"])


def _owner_sender(db: Session, client: TelegramClient) -> Callable[[str], bool]:
    """Bind an owner message sender that audits like every other alert."""

    def send(text: str) -> bool:
        return alert_owner(db, client, "license_expiry", text=text)

    return send


@router.get("", response_model=LicenseAlertOut)
def license_state(
    admin: User = Depends(require_admin), db: Session = Depends(get_db)
) -> LicenseAlertOut:
    """Return the last licence snapshot the cloud saw."""
    return current_license(db)


@router.post("/check", response_model=LicenseCheckOut)
def run_check(
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    gateway: GatewayClient = Depends(get_gateway_client),
) -> LicenseCheckOut:
    """Read the store now and warn the owner if the expiry window is due."""
    telegram: TelegramClient | None = None
    try:
        try:
            telegram = build_telegram_client(get_settings())
        except TelegramError:
            # No bot token: still record the snapshot, just do not speak.
            telegram = None
        send = _owner_sender(db, telegram) if telegram is not None else None
        try:
            return check_license(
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
