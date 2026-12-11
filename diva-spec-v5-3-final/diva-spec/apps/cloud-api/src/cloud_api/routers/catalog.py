"""Owner/admin endpoints for the store link and catalog cache (TASK-PUB-02)."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from cloud_api.catalog import get_catalog_state, reconcile_catalog, sync_catalog
from cloud_api.db import get_db
from cloud_api.deps import require_admin
from cloud_api.gateway import GatewayClient, get_gateway_client
from cloud_api.link import check_link, get_link_state
from cloud_api.models import CatalogItem, CatalogState, LinkState, User
from cloud_api.schemas import (
    CatalogItemOut,
    CatalogStateOut,
    LinkStateOut,
    SyncResultOut,
)

router = APIRouter(prefix="/admin", tags=["catalog"])


def _link_out(row: LinkState) -> LinkStateOut:
    return LinkStateOut(
        state=row.state,
        consecutive_failures=row.consecutive_failures,
        consecutive_successes=row.consecutive_successes,
        last_check_at=row.last_check_at,
        last_success_at=row.last_success_at,
        last_failure_at=row.last_failure_at,
        changed_at=row.changed_at,
        detail=row.detail,
    )


def _state_out(row: CatalogState) -> CatalogStateOut:
    return CatalogStateOut(
        cursor=row.cursor,
        item_count=row.item_count,
        last_delta_at=row.last_delta_at,
        last_full_at=row.last_full_at,
    )


def _item_out(row: CatalogItem) -> CatalogItemOut:
    return CatalogItemOut(
        item_code=row.item_code,
        item_name=row.item_name,
        item_group=row.item_group,
        stock_uom=row.stock_uom,
        is_stock_item=row.is_stock_item,
        has_batch_no=row.has_batch_no,
        has_serial_no=row.has_serial_no,
        description=row.description,
        image=row.image,
        modified=row.modified,
        synced_at=row.synced_at,
    )


@router.get("/link", response_model=LinkStateOut)
def link_state(admin: User = Depends(require_admin), db: Session = Depends(get_db)) -> LinkStateOut:
    """Return the current link state without probing the store."""
    return _link_out(get_link_state(db))


@router.post("/link/check", response_model=LinkStateOut)
def link_check(
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    gateway: GatewayClient = Depends(get_gateway_client),
) -> LinkStateOut:
    """Probe the store health endpoint and apply one signal."""
    return _link_out(check_link(db, gateway))


@router.get("/catalog/state", response_model=CatalogStateOut)
def catalog_state(
    admin: User = Depends(require_admin), db: Session = Depends(get_db)
) -> CatalogStateOut:
    return _state_out(get_catalog_state(db))


@router.get("/catalog/items", response_model=list[CatalogItemOut])
def catalog_items(
    search: str | None = None,
    offset: int = 0,
    limit: int = 50,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> list[CatalogItemOut]:
    """Browse the read-only cache (browsing only; orders revalidate)."""
    offset = max(0, offset)
    limit = max(1, min(limit, 200))
    query = select(CatalogItem).order_by(CatalogItem.item_code)
    if search:
        pattern = f"%{search}%"
        query = query.where(
            or_(CatalogItem.item_code.ilike(pattern), CatalogItem.item_name.ilike(pattern))
        )
    rows = db.scalars(query.offset(offset).limit(limit)).all()
    return [_item_out(row) for row in rows]


@router.post("/catalog/sync", response_model=SyncResultOut)
def catalog_sync(
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    gateway: GatewayClient = Depends(get_gateway_client),
) -> SyncResultOut:
    """Run one delta sync now (the watchdog also does this every tick)."""
    return sync_catalog(db, gateway)


@router.post("/catalog/reconcile", response_model=SyncResultOut)
def catalog_reconcile(
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    gateway: GatewayClient = Depends(get_gateway_client),
) -> SyncResultOut:
    """Run a full reconcile now; missing items are removed from the cache."""
    return reconcile_catalog(db, gateway)
