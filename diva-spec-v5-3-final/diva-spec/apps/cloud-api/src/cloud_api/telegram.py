"""Telegram admin bot dispatch (TASK-PUB-03).

One process owns incoming updates (webhook mode, DEC-119). This module turns one
update into at most one reply, and refuses anything the shared command policy in
``rules_engine.telegram`` does not allow. Telegram accounts are never trusted on
their own: an update from an id that is not linked to a cloud user is audited
and gets no answer.

Nothing here marks a payment, changes a price or changes stock; the skeleton
only reads the link state.
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from cloud_api.audit import record_audit
from cloud_api.gateway import GatewayClient
from cloud_api.i18n import t
from cloud_api.link import check_link, get_link_state
from cloud_api.models import TelegramUpdateLog, TelegramUser, User
from cloud_api.schemas import TelegramCallbackQuery, TelegramMessage, TelegramUpdate
from cloud_api.stock import format_dozens, list_alerts
from cloud_api.telegram_client import TelegramClient, TelegramError
from rules_engine import COMMANDS, can_run, can_run_callback, parse_command, required_roles


@dataclass(frozen=True)
class HandleResult:
    """What happened to one update (used by the webhook response and tests)."""

    duplicate: bool = False
    handled: bool = False
    denied: bool = False


def _record_update(db: Session, update_id: int) -> TelegramUpdateLog | None:
    """Claim one update id; ``None`` means it was already processed."""
    existing = db.scalar(select(TelegramUpdateLog).where(TelegramUpdateLog.update_id == update_id))
    if existing is not None:
        return None
    row = TelegramUpdateLog(update_id=update_id)
    db.add(row)
    db.commit()
    return row


def _linked(db: Session, telegram_user_id: int) -> TelegramUser | None:
    return db.scalar(
        select(TelegramUser)
        .join(User, TelegramUser.user_id == User.id)
        .where(
            TelegramUser.telegram_user_id == telegram_user_id,
            TelegramUser.is_active.is_(True),
            User.is_active.is_(True),
        )
    )


def _finish(db: Session, row: TelegramUpdateLog, status: str, detail: str | None = None) -> None:
    row.status = status
    row.detail = detail[:500] if detail else None
    db.commit()


def _reply(
    db: Session,
    client: TelegramClient,
    chat_id: int,
    text: str,
    *,
    reply_markup: dict[str, object] | None = None,
) -> bool:
    try:
        client.send_message(chat_id, text, reply_markup=reply_markup)
    except TelegramError as exc:
        record_audit(
            db,
            actor="system",
            action="telegram.send_failed",
            target=str(chat_id),
            result="error",
            detail=str(exc)[:500],
        )
        db.commit()
        return False
    return True


def _link_text(db: Session, language: str) -> str:
    row = get_link_state(db)
    key = {
        "store_online": "bot.link.online",
        "store_offline": "bot.link.offline",
    }.get(row.state, "bot.link.unknown")
    text = t(key, language)
    if row.detail:
        text += "\n" + t("bot.link.detail", language, detail=row.detail[:200])
    return text


def _stock_text(db: Session, language: str) -> str:
    """Summarise the cached low-stock state; the store owns the numbers."""
    rows = list_alerts(db)
    if not rows:
        return t("bot.stock.empty", language)
    header = t("bot.stock.header", language, count=len(rows))
    lines = [
        f"• {row.item_name} ({row.item_code}) — {row.warehouse}: "
        f"{format_dozens(row.qty, row.stock_uom)} {t('unit.dozen', language)}"
        for row in rows[:10]
    ]
    return header + "\n\n" + "\n".join(lines)


def _link_keyboard(language: str) -> dict[str, object]:
    return {
        "inline_keyboard": [
            [{"text": t("bot.link.refresh", language), "callback_data": "link:check"}]
        ]
    }


def _handle_message(
    db: Session,
    row: TelegramUpdateLog,
    message: TelegramMessage,
    linked: TelegramUser,
    *,
    client: TelegramClient,
) -> HandleResult:
    user = linked.user
    language = linked.language
    text = (message.text or "").strip()
    parsed = parse_command(text)
    if parsed is None:
        _finish(db, row, "ignored")
        return HandleResult()

    chat_id = message.chat.id
    if required_roles(parsed.name) is None:
        _reply(db, client, chat_id, t("bot.unknown_command", language))
        record_audit(
            db,
            actor=user.email,
            action="telegram.unknown_command",
            target=parsed.name,
            result="ignored",
        )
        _finish(db, row, "unknown_command", parsed.name)
        return HandleResult()
    if not can_run(user.role, parsed.name):
        _reply(db, client, chat_id, t("bot.denied", language))
        record_audit(
            db,
            actor=user.email,
            action="telegram.command_denied",
            target=parsed.name,
            result="denied",
        )
        _finish(db, row, "denied", parsed.name)
        return HandleResult(handled=False, denied=True)

    if parsed.name == "/start":
        name = (message.from_user.first_name if message.from_user else None) or user.email
        body = t("bot.start", language, name=name)
    elif parsed.name == "/help":
        allowed = [command for command in COMMANDS if can_run(user.role, command)]
        body = t("bot.help", language, commands="\n".join(allowed))
    elif parsed.name == "/whoami":
        body = t(
            "bot.whoami",
            language,
            email=user.email,
            role=t(f"role.{user.role}", language),
        )
    elif parsed.name == "/link":
        body = _link_text(db, language)
    elif parsed.name == "/stock":
        body = _stock_text(db, language)
    else:  # a command registered in the policy without a handler is a code bug
        raise RuntimeError(f"command not implemented: {parsed.name}")

    markup = _link_keyboard(language) if parsed.name == "/link" else None
    if not _reply(db, client, chat_id, body, reply_markup=markup):
        _finish(db, row, "failed", parsed.name)
        return HandleResult(handled=True)
    record_audit(db, actor=user.email, action="telegram.command", target=parsed.name)
    _finish(db, row, "handled", parsed.name)
    return HandleResult(handled=True)


def _handle_callback(
    db: Session,
    row: TelegramUpdateLog,
    query: TelegramCallbackQuery,
    linked: TelegramUser,
    *,
    client: TelegramClient,
    gateway: GatewayClient | None,
) -> HandleResult:
    user = linked.user
    language = linked.language
    action = (query.data or "").strip()
    if not can_run_callback(user.role, action):
        with contextlib.suppress(TelegramError):
            client.answer_callback_query(query.id, t("bot.denied", language))
        record_audit(
            db,
            actor=user.email,
            action="telegram.callback_denied",
            target=action or "unknown",
            result="denied",
        )
        _finish(db, row, "denied", action or None)
        return HandleResult(denied=True)

    if gateway is None:
        notice = t("bot.link.failed", language, detail="gateway not configured")
    else:
        # ``check_link`` records its own failure into the link row and never raises.
        check_link(db, gateway)
        notice = t("bot.link.checked", language)

    try:
        client.answer_callback_query(query.id, notice)
    except TelegramError as exc:
        record_audit(
            db,
            actor=user.email,
            action="telegram.send_failed",
            target="callback",
            result="error",
            detail=str(exc)[:500],
        )
    chat = query.message.chat.id if query.message is not None else None
    if chat is not None:
        _reply(db, client, chat, _link_text(db, language), reply_markup=_link_keyboard(language))
    record_audit(db, actor=user.email, action="telegram.callback", target=action)
    _finish(db, row, "handled", action)
    return HandleResult(handled=True)


def handle_update(
    db: Session,
    update: TelegramUpdate,
    *,
    client: TelegramClient,
    gateway: GatewayClient | None = None,
) -> HandleResult:
    """Process one webhook update and send at most one reply."""
    row = _record_update(db, update.update_id)
    if row is None:
        return HandleResult(duplicate=True)

    source = update.message or update.callback_query
    sender = getattr(source, "from_user", None) if source is not None else None
    if sender is None or sender.id is None:
        _finish(db, row, "ignored")
        return HandleResult()

    linked = _linked(db, sender.id)
    if linked is None:
        record_audit(
            db,
            actor=f"telegram:{sender.id}",
            action="telegram.denied",
            target=str(sender.id),
            result="denied",
        )
        _finish(db, row, "denied", "unlinked telegram user")
        return HandleResult(denied=True)

    if sender.username and linked.username != sender.username:
        linked.username = sender.username
        db.commit()

    if update.message is not None:
        return _handle_message(db, row, update.message, linked, client=client)
    if update.callback_query is not None:
        return _handle_callback(
            db, row, update.callback_query, linked, client=client, gateway=gateway
        )
    _finish(db, row, "ignored")
    return HandleResult()
