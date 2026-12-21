"""Warehouse-scoped low-stock data (DEC-138, amended by DEC-139).

One loader for the Dukkan Low Stock report and the Dukkan Overview alert, so
the banner count and the report rows can never disagree. The rule itself stays
in `rules_engine.low_stock`; this module only reads ERPNext and decides which
warehouses count as sellable.

DEC-139: stock is scoped **by warehouse**, not by company. The owner picks a
warehouse on the report page (or sees every configured store warehouse), and
each row is one item in one warehouse.
"""

from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal

import frappe

from rules_engine.low_stock import (
    LowStockItem,
    StockRow,
    build_low_stock_report,
    select_warehouses,
)

# Sellable = the owner's store warehouses, matched by name prefix (DEC-49).
# DEC-141: the dev/production store warehouse is named "Stores - DSC", so it
# is a sellable prefix too; without it the alert bar can only warn that no
# store warehouse matches. DEC-170 keeps the Arabic record names primary and
# the legacy English names as fallback for upgraded stores.
SELLABLE_PREFIXES = ("المخزن", "المحل", "Main Inventory", "Shop", "Stores - DSC")


@frappe.whitelist()
def available_warehouses() -> list[str]:
    """Every real (non-group, enabled) warehouse, for the report filter."""
    return [
        row.name
        for row in frappe.get_all(
            "Warehouse",
            filters={"is_group": 0, "disabled": 0},
            fields=["name"],
            limit_page_length=0,
        )
    ]


@frappe.whitelist()
def sellable_warehouses() -> list[str]:
    """The configured store warehouses that exist on this site."""
    matched, _missing = select_warehouses(available_warehouses(), SELLABLE_PREFIXES)
    return matched


def load_rows(warehouses: Iterable[str], threshold_dozen: int = 10) -> list[LowStockItem]:
    """Return every low/out item×warehouse for the given warehouses.

    An empty warehouse list returns an empty report: a missing warehouse name
    must never turn into false "out" alerts for warehouses nobody stocks.
    """
    selected = [name for name in warehouses if name]
    if not selected:
        return []

    bins = frappe.get_all(
        "Bin",
        filters={"warehouse": ["in", selected]},
        fields=["item_code", "warehouse", "actual_qty"],
        limit_page_length=0,
    )
    reorders = frappe.get_all(
        "Item Reorder",
        filters={"parenttype": "Item", "warehouse": ["in", selected]},
        fields=["parent", "warehouse", "warehouse_reorder_level"],
        limit_page_length=0,
    )
    thresholds = {
        (row.parent, row.warehouse): Decimal(str(row.warehouse_reorder_level or 0))
        for row in reorders
    }
    item_codes = sorted({row.item_code for row in bins} | {row.parent for row in reorders})
    item_fields = ["name", "item_name", "stock_uom"]
    if frappe.get_meta("Item").has_field("custom_catalog_code"):
        item_fields.append("custom_catalog_code")
    items = {
        row.name: row
        for row in frappe.get_all(
            "Item",
            filters={"name": ["in", item_codes], "disabled": 0, "is_stock_item": 1},
            fields=item_fields,
            limit_page_length=0,
        )
    }
    qty_by_key = {(row.item_code, row.warehouse): Decimal(str(row.actual_qty or 0)) for row in bins}
    rows = [
        StockRow(
            item_code=code,
            item_name=items[code].item_name or code,
            stock_uom=items[code].stock_uom or "",
            warehouse=warehouse,
            qty=qty_by_key.get((code, warehouse), Decimal(0)),
            catalog_code=str(items[code].get("custom_catalog_code") or ""),
        )
        for code in sorted(items)
        for warehouse in selected
    ]
    return build_low_stock_report(rows, thresholds, default_dozens=threshold_dozen)
