"""Owner alerts over Telegram (TASK-PUB-03).

An alert is best effort: it never changes the operation it reports. A missing
owner chat or a Telegram failure is audited and returned as ``False`` so the
caller (the watchdog) keeps running.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from cloud_api.audit import record_audit
from cloud_api.config import get_settings
from cloud_api.i18n import DEFAULT_LANGUAGE, t
from cloud_api.models import TelegramUser, User
from cloud_api.telegram_client import TelegramClient, TelegramError

ALERT_KINDS = frozenset(
    {
        "link_closed",
        "link_opened",
        "test",
        "stock_low",
        "large_document",
        "license_expiry",
        "daily_summary",
    }
)


def owner_chat_id(db: Session) -> str | None:
    """Return the owner's chat: the configured one, else the linked owner."""
    settings = get_settings()
    if settings.telegram_owner_chat_id:
        return settings.telegram_owner_chat_id
    row = db.scalar(
        select(TelegramUser)
        .join(User, TelegramUser.user_id == User.id)
        .where(User.role == "owner", User.is_active.is_(True), TelegramUser.is_active.is_(True))
        .order_by(TelegramUser.id)
    )
    if row is None:
        return None
    return str(row.telegram_user_id)


def owner_language(db: Session) -> str:
    """The linked owner's language, else the Arabic default."""
    row = db.scalar(
        select(TelegramUser)
        .join(User, TelegramUser.user_id == User.id)
        .where(User.role == "owner", User.is_active.is_(True), TelegramUser.is_active.is_(True))
        .order_by(TelegramUser.id)
    )
    return row.language if row is not None else DEFAULT_LANGUAGE


def alert_owner(
    db: Session,
    client: TelegramClient,
    kind: str,
    *,
    detail: str | None = None,
    language: str | None = None,
    text: str | None = None,
) -> bool:
    """Send one alert to the owner; audit either way and never raise.

    ``text`` replaces the catalogue body when the caller already built a
    multi-line message (the low-stock digest, ENH-I-02).
    """
    if kind not in ALERT_KINDS:
        raise ValueError(f"unknown alert kind: {kind}")
    chat = owner_chat_id(db)
    if chat is None:
        record_audit(
            db,
            actor="system",
            action="telegram.alert_failed",
            target=kind,
            result="error",
            detail="no owner chat configured",
        )
        db.commit()
        return False

    lang = language or owner_language(db)
    body = text if text is not None else t(f"alert.{kind}", lang)
    if detail:
        body += t("alert.link_detail", lang, detail=detail[:300])
    try:
        client.send_message(chat, body)
    except TelegramError as exc:
        record_audit(
            db,
            actor="system",
            action="telegram.alert_failed",
            target=kind,
            result="error",
            detail=str(exc)[:500],
        )
        db.commit()
        return False
    record_audit(db, actor="system", action="telegram.alert_sent", target=kind)
    db.commit()
    return True


def notify_link_change(
    db: Session,
    client: TelegramClient | None,
    state: str,
    detail: str | None,
) -> None:
    """Alert on an opening or closing link transition; ignore other states."""
    if client is None:
        return
    kind = "link_opened" if state == "store_online" else "link_closed"
    alert_owner(db, client, kind, detail=detail)
