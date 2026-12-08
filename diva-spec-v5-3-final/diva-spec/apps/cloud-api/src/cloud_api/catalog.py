"""Catalog sync to the cloud cache (TASK-PUB-02).

The store gateway is the source of truth. A delta pull every watchdog tick keeps
the cache fresh (the target is under 60 seconds); a full reconcile removes items
deleted at the store and repairs any drift. Every write that matters is still
revalidated through the gateway, so this cache only serves browsing and AI.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import CursorResult, delete, func, select
from sqlalchemy.orm import Session

from cloud_api.config import get_settings
from cloud_api.gateway import GatewayClient
from cloud_api.link import LinkNotifier, check_link
from cloud_api.models import CatalogItem, CatalogState, LinkState, utcnow
from cloud_api.schemas import GatewayItem, SyncResultOut

MAX_PAGES = 500


def get_catalog_state(db: Session) -> CatalogState:
    """Return the singleton cursor row, creating it when missing."""
    row = db.get(CatalogState, 1)
    if row is None:
        row = CatalogState(id=1)
        db.add(row)
        db.commit()
    return row


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _refresh_item_count(db: Session, state: CatalogState) -> int:
    db.flush()
    count = int(db.scalar(select(func.count()).select_from(CatalogItem)) or 0)
    state.item_count = count
    return count


def _apply_item(db: Session, item: GatewayItem, *, now: datetime) -> str:
    """Upsert one item; return ``created`` or ``updated``."""
    row = db.scalar(select(CatalogItem).where(CatalogItem.item_code == item.item_code))
    if row is None:
        row = CatalogItem(item_code=item.item_code)
        db.add(row)
        result = "created"
    else:
        result = "updated"
    row.item_name = item.item_name
    row.item_group = item.item_group
    row.stock_uom = item.stock_uom
    row.is_stock_item = item.is_stock_item
    row.has_batch_no = item.has_batch_no
    row.has_serial_no = item.has_serial_no
    row.description = item.description
    row.image = item.image
    row.modified = item.modified
    row.synced_at = now
    return result


def _apply_page(
    db: Session,
    items: list[GatewayItem],
    *,
    now: datetime,
) -> tuple[int, int]:
    created = updated = 0
    for item in items:
        if _apply_item(db, item, now=now) == "created":
            created += 1
        else:
            updated += 1
    db.flush()
    return created, updated


def sync_catalog(
    db: Session,
    client: GatewayClient,
    *,
    limit: int = 200,
    now: datetime | None = None,
) -> SyncResultOut:
    """Pull every page changed after the stored cursor and upsert it."""
    moment = now or utcnow()
    state = get_catalog_state(db)
    cursor = state.cursor
    created = updated = pages = 0
    for _ in range(MAX_PAGES):
        page = client.changes(cursor=cursor, full=False, limit=limit)
        pages += 1
        page_created, page_updated = _apply_page(db, page.items, now=moment)
        created += page_created
        updated += page_updated
        if page.cursor and page.cursor != cursor:
            cursor = page.cursor
            state.cursor = cursor
        if not page.has_more:
            break
    state.last_delta_at = moment
    state.updated_at = moment
    _refresh_item_count(db, state)
    db.commit()
    return SyncResultOut(
        created=created,
        updated=updated,
        pages=pages,
        cursor=cursor,
        full=False,
    )


def reconcile_catalog(
    db: Session,
    client: GatewayClient,
    *,
    limit: int = 200,
    now: datetime | None = None,
) -> SyncResultOut:
    """Page every active item by name, then delete cache rows the store lacks."""
    moment = now or utcnow()
    state = get_catalog_state(db)
    offset = 0
    created = updated = pages = 0
    seen: set[str] = set()
    newest: str | None = state.cursor
    for _ in range(MAX_PAGES):
        page = client.changes(full=True, offset=offset, limit=limit)
        pages += 1
        page_created, page_updated = _apply_page(db, page.items, now=moment)
        created += page_created
        updated += page_updated
        seen.update(item.item_code for item in page.items)
        if page.cursor and (newest is None or page.cursor > newest):
            newest = page.cursor
        offset += len(page.items)
        if not page.has_more or not page.items:
            break

    # Every row this pass touched carries ``synced_at == moment``; anything older
    # is gone from the store. A timestamp marker beats an ``IN`` list of every
    # item code, which would blow the parameter limit on a large catalog.
    deleted = int(
        cast(
            CursorResult[Any],
            db.execute(delete(CatalogItem).where(CatalogItem.synced_at != moment)),
        ).rowcount
        or 0
    )

    if state.cursor is None:
        state.cursor = newest
    state.last_full_at = moment
    state.updated_at = moment
    item_count = _refresh_item_count(db, state)
    db.commit()
    # A full page scan is the drift check: item_count must equal seen.
    if item_count != len(seen):
        raise RuntimeError(
            f"catalog reconcile drift: cache has {item_count} items but the store sent {len(seen)}"
        )
    return SyncResultOut(
        created=created,
        updated=updated,
        pages=pages,
        cursor=state.cursor,
        full=True,
        deleted=deleted,
    )


def sync_tick(
    db: Session,
    client: GatewayClient,
    *,
    now: datetime | None = None,
    notify: LinkNotifier | None = None,
) -> tuple[LinkState, SyncResultOut | None, SyncResultOut | None]:
    """One watchdog iteration: check the link, then sync when it is online.

    The first successful tick seeds the cache with a full reconcile; after that a
    delta runs every tick and a full reconcile runs when the configured interval
    has elapsed (nightly by default). While the circuit is open no catalog work
    is attempted. ``notify`` is forwarded to the link check so an opening or
    closing transition can alert the owner.
    """
    moment = now or utcnow()
    link = check_link(db, client, now=moment, notify=notify)
    if link.state != "store_online":
        return link, None, None

    state = get_catalog_state(db)
    settings = get_settings()
    due = state.last_full_at is None or (
        moment - _as_utc(state.last_full_at)
        >= timedelta(hours=settings.catalog_full_reconcile_hours)
    )
    if due:
        reconcile = reconcile_catalog(db, client, now=moment)
        return link, None, reconcile
    delta = sync_catalog(db, client, now=moment)
    return link, delta, None
