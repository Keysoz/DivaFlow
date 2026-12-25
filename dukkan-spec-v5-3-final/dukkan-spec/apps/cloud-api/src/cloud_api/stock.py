"""Low-stock polling, state and owner alerts (ENH-I-02).

The store computes *what* is low (it is the only component that reads ERPNext,
and the threshold rule is shared); the cloud only remembers the last state and
decides *whether to speak*. That split keeps the threshold rule in
``rules_engine`` and keeps the alert cadence testable without a store.

A recovery is silent: the row is deleted, so a later dip alerts again from
scratch. A failed poll changes nothing — the link watchdog owns connectivity.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from cloud_api.gateway import GatewayClient
from cloud_api.i18n import t
from cloud_api.models import StockAlert, utcnow
from cloud_api.schemas import GatewayStockItem, StockAlertOut, StockCheckOut
from rules_engine import should_alert
from rules_engine.units import is_dozen_uom, pieces_to_dozen

# Telegram caps a message at 4096 characters; a short list is also easier to act
# on. The rest is summarised rather than dropped silently.
MAX_ALERT_LINES = 10

OwnerSender = Callable[[str], bool]


def _as_utc(value: datetime) -> datetime:
    """Treat a timestamp read back from SQLite as UTC when it has no zone."""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _number(value: Decimal) -> str:
    """Format a quantity without trailing zeros (``12``, ``2.5``)."""
    if value == value.to_integral_value():
        return str(int(value))
    return format(value.normalize(), "f")


def _dozens(qty: str, stock_uom: str) -> str:
    """Show a quantity in دستة, whatever the item's stock UOM is."""
    return format_dozens(qty, stock_uom)


def format_dozens(qty: str, stock_uom: str) -> str:
    """Render a stored quantity as دستة text (``120`` قطعة becomes ``10``)."""
    value = Decimal(qty)
    if is_dozen_uom(stock_uom):
        return _number(value)
    return _number(pieces_to_dozen(value))


def _item_line(item: GatewayStockItem, language: str) -> str:
    others = "، ".join(
        f"{other.warehouse}: {_dozens(other.qty, item.stock_uom)} {t('unit.dozen', language)}"
        for other in item.other_warehouses
    )
    line = t(
        "alert.stock_line",
        language,
        item=item.item_name,
        code=item.item_code,
        warehouse=item.warehouse,
        qty=_dozens(item.qty, item.stock_uom),
        unit=t("unit.dozen", language),
        threshold=_dozens(item.threshold, item.stock_uom),
    )
    if others:
        line += "\n  " + t("alert.stock_other", language, others=others)
    return line


def build_alert_text(items: list[GatewayStockItem], *, total: int, language: str = "ar") -> str:
    """Build one owner message listing the items that just crossed a line."""
    header = t("alert.stock_low", language)
    lines = [_item_line(item, language) for item in items[:MAX_ALERT_LINES]]
    if total > len(lines):
        lines.append(t("alert.stock_more", language, count=total - len(lines)))
    return header + "\n\n" + "\n\n".join(lines)


def check_stock(
    db: Session,
    client: GatewayClient,
    *,
    now: datetime | None = None,
    language: str = "ar",
    send: OwnerSender | None = None,
) -> StockCheckOut:
    """Poll the store, update the alert state, and speak only when a rule says so.

    ``send`` receives one already-translated message; it returns whether the
    message left. A failed send keeps the state but leaves ``last_alerted_at``
    unset, so the next run tries again.
    """
    moment = now or utcnow()
    report = client.low_stock()

    current = {(item.item_code, item.warehouse): item for item in report.items}
    existing = {(row.item_code, row.warehouse): row for row in db.scalars(select(StockAlert))}

    due: list[GatewayStockItem] = []
    for key in sorted(current):
        item = current[key]
        row = existing.get(key)
        previous_state = row.state if row is not None else None
        last_alerted = _as_utc(row.last_alerted_at) if row and row.last_alerted_at else None
        if row is None:
            row = StockAlert(item_code=item.item_code, warehouse=item.warehouse)
            db.add(row)
        row.item_name = item.item_name
        row.stock_uom = item.stock_uom
        row.state = item.state
        row.qty = item.qty
        row.threshold = item.threshold
        row.updated_at = moment
        if should_alert(
            previous_state=previous_state,
            state=item.state,
            last_alerted_at=last_alerted,
            now=moment,
        ):
            due.append(item)

    # Anything no longer low has recovered (or left the sellable set): forget it.
    for key, row in existing.items():
        if key not in current:
            db.delete(row)
    db.commit()

    alerted = 0
    if due and send is not None:
        text = build_alert_text(due, total=len(due), language=language)
        if send(text):
            alerted = len(due)
            for item in due:
                row = db.scalar(
                    select(StockAlert).where(
                        StockAlert.item_code == item.item_code,
                        StockAlert.warehouse == item.warehouse,
                    )
                )
                if row is not None:
                    row.last_alerted_at = moment
            db.commit()

    return StockCheckOut(
        checked_at=moment,
        warehouses=report.warehouses,
        missing_warehouses=report.missing_warehouses,
        low=len(current),
        alerted=alerted,
    )


def list_alerts(db: Session) -> list[StockAlertOut]:
    """Return the current low-stock state, worst first, for the admin screen."""
    order = {"out": 0, "low": 1}
    rows = db.scalars(select(StockAlert)).all()
    rows = sorted(rows, key=lambda r: (order.get(r.state, 2), r.item_code, r.warehouse))
    return [
        StockAlertOut(
            item_code=row.item_code,
            item_name=row.item_name,
            warehouse=row.warehouse,
            stock_uom=row.stock_uom,
            state=row.state,
            qty=row.qty,
            threshold=row.threshold,
            updated_at=row.updated_at,
            last_alerted_at=row.last_alerted_at,
        )
        for row in rows
    ]
