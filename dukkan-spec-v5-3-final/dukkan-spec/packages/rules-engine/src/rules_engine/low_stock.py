"""Low-stock detection and alert cadence (ENH-I-02, RULE-STOCK).

The owner watches several warehouses. Stock is compared **per warehouse**, never
as a total, and a warehouse is low when it holds less than the threshold. The
threshold is expressed in دستة (dozens) because that is how the owner thinks,
then converted into the item's own stock UOM: ERPNext keeps ``Bin.actual_qty``
in the item's stock UOM, which is قطعة for most items but may be دستة. Legacy
English names (Nos/Dozen) remain accepted as aliases for existing records.

Only warehouses the caller passes in are checked; the caller decides which ones
are sellable (DEC-49). An item whose stock UOM is neither قطعة nor دستة is
skipped rather than guessed, because comparing 10 دستة to kilograms is
meaningless.

The alert cadence is a rule too, not a scheduler detail: an item alerts when it
enters ``low``/``out``, then repeats at most once per ``ALERT_REPEAT_AFTER``
while it stays low, and never alerts while it is ``ok``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Literal

from rules_engine.units import (
    PCS_PER_DOZEN,
    UOM_DOZEN,
    UOM_PIECE,
    is_dozen_uom,
    is_piece_uom,
    pieces_to_dozen,
)

DEFAULT_THRESHOLD_DOZENS = 10
ALERT_REPEAT_AFTER = timedelta(hours=24)

StockState = Literal["ok", "low", "out"]

# The only stock UOMs this rule understands, mapped to their pieces-per-unit.
# Canonical Arabic names first; legacy English inputs are resolved in
# ``_pieces_per_unit`` so existing records keep working during the rename.
PiecesPerUnit: dict[str, int] = {UOM_PIECE: 1, UOM_DOZEN: PCS_PER_DOZEN}


def _pieces_per_unit(stock_uom: str) -> int | None:
    if is_dozen_uom(stock_uom):
        return PCS_PER_DOZEN
    if is_piece_uom(stock_uom):
        return 1
    return None


class StockUomError(ValueError):
    """The item's stock UOM cannot be compared with a Dozen threshold."""


def threshold_in_stock_uom(dozens: int, stock_uom: str) -> Decimal:
    """Convert a Dozen threshold into the item's stock UOM.

    ``10`` Dozens becomes ``120`` Nos or ``10`` Dozen. Any other UOM is refused:
    the caller skips that item instead of alerting on a wrong number.
    """
    per_unit = _pieces_per_unit(stock_uom)
    if per_unit is None:
        raise StockUomError(f"cannot compare a Dozen threshold to stock UOM {stock_uom!r}")
    if dozens < 0:
        raise StockUomError("the threshold cannot be negative")
    return Decimal(dozens * PCS_PER_DOZEN) / per_unit


def stock_state(qty: Decimal, threshold: Decimal) -> StockState:
    """Classify one warehouse's quantity: ``out``, ``low`` or ``ok``.

    "Under the threshold" is strict, so exactly 10 Dozens is not low.
    """
    if qty <= 0:
        return "out"
    if qty < threshold:
        return "low"
    return "ok"


@dataclass(frozen=True)
class StockRow:
    """One item in one sellable warehouse, in the item's stock UOM."""

    item_code: str
    item_name: str
    stock_uom: str
    warehouse: str
    qty: Decimal
    catalog_code: str = ""


@dataclass(frozen=True)
class LowStockItem:
    """One item that needs attention in one warehouse."""

    item_code: str
    item_name: str
    stock_uom: str
    warehouse: str
    qty: Decimal
    threshold: Decimal
    state: Literal["low", "out"]
    other_warehouses: tuple[tuple[str, Decimal], ...] = ()
    catalog_code: str = ""

    @property
    def qty_dozens(self) -> Decimal:
        """The quantity in دستة, for display (قطعة are divided by 12)."""
        if is_dozen_uom(self.stock_uom):
            return self.qty
        return pieces_to_dozen(self.qty)


def build_low_stock_report(
    rows: Iterable[StockRow],
    thresholds: Mapping[tuple[str, str], Decimal] | None = None,
    *,
    default_dozens: int = DEFAULT_THRESHOLD_DOZENS,
) -> list[LowStockItem]:
    """Return every item×warehouse that is low or out, with its siblings.

    ``thresholds`` holds per-item overrides keyed by ``(item_code, warehouse)``
    in the item's stock UOM (ERPNext ``Item Reorder.warehouse_reorder_level``).
    Without an override the default Dozen threshold is converted for that item.
    """
    overrides = thresholds or {}
    grouped: dict[str, list[StockRow]] = {}
    for row in rows:
        grouped.setdefault(row.item_code, []).append(row)

    report: list[LowStockItem] = []
    for item_code in sorted(grouped):
        siblings = sorted(grouped[item_code], key=lambda r: r.warehouse)
        for row in siblings:
            threshold = overrides.get((item_code, row.warehouse))
            if threshold is None:
                try:
                    threshold = threshold_in_stock_uom(default_dozens, row.stock_uom)
                except StockUomError:
                    continue
            state = stock_state(row.qty, threshold)
            if state == "ok":
                continue
            attention: Literal["low", "out"] = "out" if state == "out" else "low"
            others = tuple(
                (other.warehouse, other.qty)
                for other in siblings
                if other.warehouse != row.warehouse
            )
            report.append(
                LowStockItem(
                    item_code=item_code,
                    item_name=row.item_name,
                    stock_uom=row.stock_uom,
                    warehouse=row.warehouse,
                    qty=row.qty,
                    threshold=threshold,
                    state=attention,
                    other_warehouses=others,
                    catalog_code=row.catalog_code,
                )
            )
    return report


def should_alert(
    *,
    previous_state: str | None,
    state: StockState,
    last_alerted_at: datetime | None,
    now: datetime,
    repeat_after: timedelta = ALERT_REPEAT_AFTER,
) -> bool:
    """Whether this warehouse needs a fresh alert now.

    A recovery is silent: the owner asked to hear about problems, and the next
    low state re-alerts on its own. An unknown previous state (a first run)
    alerts only when the item is already low or out, so the first boot does not
    stay silent about real problems.
    """
    if state == "ok":
        return False
    if previous_state != state:
        return True
    if last_alerted_at is None:
        return True
    return now - last_alerted_at >= repeat_after


def warehouse_matches(warehouse_name: str, configured: str) -> bool:
    """Whether an ERPNext warehouse name belongs to a configured warehouse.

    ERPNext names a warehouse ``Main Inventory - DD`` (the company abbreviation
    is appended), so the comparison uses the part before ``" - "``. The match is
    case-insensitive and ignores surrounding spaces.
    """
    wanted = configured.strip().casefold()
    if not wanted:
        return False
    candidate = warehouse_name.split(" - ", 1)[0].strip().casefold()
    return candidate == wanted or warehouse_name.strip().casefold() == wanted


def select_warehouses(
    available: Iterable[str], configured: Iterable[str]
) -> tuple[list[str], list[str]]:
    """Split the configured names into ``(matched, missing)``.

    ``matched`` keeps the configured order and holds real ERPNext names, so the
    same list can be sent to the API. A missing name is reported, not silently
    dropped, because that usually means a renamed warehouse.
    """
    names = list(available)
    matched: list[str] = []
    missing: list[str] = []
    for want in configured:
        hits = [name for name in names if warehouse_matches(name, want)]
        if hits:
            matched.extend(hit for hit in hits if hit not in matched)
        else:
            missing.append(want)
    return matched, missing
