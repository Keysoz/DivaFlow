"""Dev-only long polling for the Telegram bot (TASK-PUB-03).

Production is webhook-only (DEC-119): one process owns updates and Telegram
retries a failed delivery. A laptop has no public HTTPS URL, so development may
run ``getUpdates`` instead. The two modes are mutually exclusive — Telegram
answers ``409 Conflict`` if a webhook is still registered — so the loop deletes
the webhook once at start, and ``Settings.validate_for_runtime`` refuses polling
outside ``dev``.

The loop never trusts Telegram's retry behaviour here: ``handle_update`` already
stores every ``update_id``, so a duplicate delivery is ignored, not re-run.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable

from sqlalchemy.orm import Session

from cloud_api.gateway import GatewayClient
from cloud_api.schemas import TelegramUpdate
from cloud_api.telegram import handle_update
from cloud_api.telegram_client import TelegramClient, TelegramError

logger = logging.getLogger("cloud_api.telegram_polling")


def poll_once(
    db: Session,
    client: TelegramClient,
    *,
    offset: int | None,
    gateway: GatewayClient | None = None,
    timeout: int = 20,
) -> int | None:
    """Fetch one batch, handle each update, and return the next offset.

    ``None`` means Telegram returned nothing new, so the caller keeps its
    current offset.
    """
    updates = client.get_updates(offset=offset, timeout=timeout)
    if not updates:
        return None
    highest: int | None = None
    for raw in updates:
        if not isinstance(raw, dict):
            continue
        update_id = raw.get("update_id")
        if not isinstance(update_id, int):
            continue
        highest = update_id if highest is None else max(highest, update_id)
        try:
            update = TelegramUpdate.model_validate(raw)
        except ValueError:
            logger.warning("discarding an unparsable telegram update %s", update_id)
            continue
        try:
            handle_update(db, update, client=client, gateway=gateway)
        except Exception:  # noqa: BLE001 - one bad update must not stop the loop
            logger.exception("telegram update %s failed", update_id)
            db.rollback()
    return (highest + 1) if highest is not None else None


async def run_telegram_polling(
    *,
    client: TelegramClient,
    tick: Callable[[int | None], int | None],
    stop: asyncio.Event,
    poll_timeout: int = 20,
) -> None:
    """Long-poll Telegram until ``stop`` is set.

    ``tick`` receives the current offset and returns the next one. Telegram
    holds the request open when idle, so the loop waits ``poll_timeout`` plus a
    small margin before retrying after an error instead of spinning.
    """
    try:
        await asyncio.to_thread(client.delete_webhook)
    except TelegramError:
        # A webhook can only be deleted with a valid token; say so once and stop.
        logger.exception("telegram polling could not clear the webhook; not polling")
        return

    offset: int | None = None
    while not stop.is_set():
        try:
            next_offset = await asyncio.to_thread(tick, offset)
        except Exception:  # noqa: BLE001 - network blips are expected, keep going
            logger.exception("telegram polling iteration failed")
            next_offset = None
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=5)
            continue
        if next_offset is not None:
            offset = next_offset
        if stop.is_set():
            break
        # ``getUpdates`` already long-polled; yield briefly so cancellation wins.
        await asyncio.sleep(0)


def build_poll_tick(
    session_factory: Callable[[], Session],
    client: TelegramClient,
    gateway_factory: Callable[[], GatewayClient] | None,
    *,
    timeout: int,
) -> Callable[[int | None], int | None]:
    """Bind one database session and gateway to each poll iteration."""

    def tick(offset: int | None) -> int | None:
        gateway = gateway_factory() if gateway_factory is not None else None
        try:
            with session_factory() as db:
                return poll_once(db, client, offset=offset, gateway=gateway, timeout=timeout)
        finally:
            if gateway is not None:
                gateway.close()

    return tick
